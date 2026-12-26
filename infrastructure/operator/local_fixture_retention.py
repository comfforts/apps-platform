"""Review and clean up images for the dedicated staging fixture project."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Any

from contracts.lifecycle import load_lifecycle_document
from infrastructure.operator._interfaces import FilesystemAdapter, OperatorTerminal
from infrastructure.operator.artifact_registry import ArtifactRegistryInventory
from infrastructure.operator.artifact_retention import (
    ImageProtection,
    ProtectionReason,
    RetentionPreview,
    RetentionRequest,
    calculate_retention_preview,
    matches_image_manifest,
    retention_image_digest,
)
from infrastructure.operator.deployment_provider import FixtureRuntimeReadback, GcloudDeploymentProvider
from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings, record_fixture_image_binding
from infrastructure.operator.fixture_lifecycle import FixtureApplicationDeployRequest, FixtureCommandError, fixture_runtime_targets
from infrastructure.operator.fixture_qualification import FixtureQualificationTarget
from infrastructure.operator.integration import ApplicationProjectConnection, ApplicationProjectConnectionReader
from infrastructure.operator.local_application_handoff import LocalApplicationHandoffStore
from infrastructure.operator.local_artifact_retention import LocalRetentionReview, RetentionReviewItem, blocked_retention_preview
from infrastructure.operator.local_fixture_qualification import LocalFixtureQualificationEvidence
from infrastructure.operator.local_generation import (
    GenerationProvider,
    LocalRegistrationGenerationControl,
    RetentionGenerationBindings,
)
from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
from infrastructure.operator.qualification import FixtureRevision, read_current_retention_qualification
from infrastructure.operator.retention_cleanup import StagingImageRetentionCleanup


_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_REVISION = re.compile(r"[0-9a-f]{40}")
_TARGETS = fixture_runtime_targets()
_APPLICATIONS = tuple(dict.fromkeys(target.application_id for target in _TARGETS))
_MULTI_ATTACHMENT = "fixture-multi-attachment"


@dataclass(frozen=True, order=True, slots=True)
class _FixtureSource:
    """A retained source tag requirement for an exact fixture lifecycle reason."""

    application_id: str
    revision: str
    reason: ProtectionReason


@dataclass(frozen=True, slots=True)
class _FixtureProtectionSnapshot:
    """All facts that must remain stable across the fixture registry inventory read."""

    runtime: tuple[FixtureRuntimeReadback, ...]
    generations: RetentionGenerationBindings
    sources: tuple[_FixtureSource, ...]
    qualification_digests: tuple[str, ...]


class LocalFixtureArtifactRetention:
    """Protect all fixture runtimes and retained source tags before showing proposals."""

    def __init__(
        self,
        project_id: str,
        provider: GcloudDeploymentProvider,
        connections: ApplicationProjectConnectionReader,
        generations: LocalRegistrationGenerationControl,
        generation_provider: GenerationProvider,
        handoffs: LocalApplicationHandoffs,
        handoff_store: LocalApplicationHandoffStore,
        filesystem: FilesystemAdapter,
        terminal: OperatorTerminal,
        *,
        read_image_bindings: Callable[[], DeploymentImageBindings] | None = None,
        registry: Callable[[ApplicationProjectConnection], ArtifactRegistryInventory] | None = None,
        cleanup: Callable[[Callable[[], RetentionPreview]], StagingImageRetentionCleanup] | None = None,
    ) -> None:
        """Bind the fixture project, retained records, and optional review output."""

        self._project_id = project_id
        self._provider = provider
        self._connections = connections
        self._generations = generations
        self._generation_provider = generation_provider
        self._handoffs = handoffs
        self._handoff_store = handoff_store
        self._filesystem = filesystem
        self._fixture_evidence = LocalFixtureQualificationEvidence(filesystem)
        self._reviewer = LocalRetentionReview(filesystem, terminal)
        self._read_image_bindings = read_image_bindings
        self._registry = registry or provider.read_fixture_registry
        self._cleanup = cleanup

    def _connection(self, environment: str, bundle: dict[str, Any] | None) -> ApplicationProjectConnection:
        """Read the dedicated project connection and verify the bundle when deploying."""

        connection = self._connections.read_connection(environment, self._project_id)
        if connection.environment != environment or connection.project_id != self._project_id:
            raise ValueError("RETENTION_FIXTURE_CONNECTION_MISMATCH")
        if bundle is None:
            return connection
        if bundle.get("application_project") != {
            "project_id": connection.project_id, "project_number": connection.project_number,
        } or bundle.get("network") != {
            "host_project_id": connection.host_project_id,
            "host_project_number": connection.host_project_number,
            "region": connection.region,
            "network_reference": connection.network_reference,
            "subnetwork_reference": connection.subnetwork_reference,
            "egress_mode": connection.egress_mode,
        }:
            raise ValueError("RETENTION_FIXTURE_CONNECTION_MISMATCH")
        return connection

    @staticmethod
    def _targets(application: str, connection: ApplicationProjectConnection) -> dict[str, str]:
        """Derive exact fixture target references from the verified project and closed roster."""

        prefix = f"urn:comfforts:app-platform:gcp:cloud-run:{connection.project_number}:{connection.region}:"
        return {
            target.attachment_id: prefix + target.service_name
            for target in _TARGETS if target.application_id == application
        }

    def _request_source(
        self, document: dict[str, Any], application: str, connection: ApplicationProjectConnection
    ) -> _FixtureSource:
        """Verify the complete retained handoff target set before using its source tag."""

        targets = (document["root_attachment"], *document.get("additional_attachments", ()))
        references = {target["attachment_id"]: target["resource_reference"] for target in targets}
        if len(references) != len(targets) or references != self._targets(application, connection):
            raise ValueError("RETENTION_FIXTURE_HANDOFF_TARGET_MISMATCH")
        return _FixtureSource(application, document["application_source_revision"], ProtectionReason.RETAINED_FIXTURE_SOURCE)

    def _retained_sources(self, connection: ApplicationProjectConnection) -> tuple[_FixtureSource, ...]:
        """Protect the latest private deployment and current compiled handoff for each fixture."""

        sources = set()
        for application in _APPLICATIONS:
            deployment = self._handoff_store.latest_deployment_request(connection.environment, application)
            compiled = self._handoff_store.read_current(connection.environment, application)
            if deployment is not None:
                sources.add(self._request_source(deployment, application, connection))
            if compiled is not None:
                sources.add(self._request_source(compiled.request, application, connection))
        return tuple(sorted(sources))

    def _registration_sources(
        self,
        connection: ApplicationProjectConnection,
        generations: RetentionGenerationBindings,
        retained: tuple[_FixtureSource, ...],
    ) -> tuple[dict[str, str], tuple[_FixtureSource, ...]]:
        """Use exact reviewed generations and the same source lookup as fixture destruction."""

        statuses: dict[str, str] = {}
        pins: set[_FixtureSource] = set()
        reread = (
            *zip(generations.reviewed, (ProtectionReason.RECOVERY, ProtectionReason.REVIEWED_ROLLBACK)),
            *((binding, ProtectionReason.IN_FLIGHT_DEPLOYMENT) for binding in generations.pending),
        )
        for binding, reason in reread:
            proposal = self._generations.read_proposal(connection.environment, binding.generation_digest)
            if proposal is None or proposal.registration_set.get("generation") != binding.generation:
                raise ValueError("RETENTION_FIXTURE_GENERATION_MISMATCH")
            rows = proposal.registration_set.get("registrations")
            if not isinstance(rows, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("application_id"), str) for row in rows
            ):
                raise ValueError("RETENTION_FIXTURE_GENERATION_MISMATCH")
            seen = set()
            for row in rows:
                application = row.get("application_id")
                if application not in _APPLICATIONS:
                    continue
                lifecycle = row.get("lifecycle")
                if application in seen or lifecycle not in ("active", "suspended", "retired"):
                    raise ValueError("RETENTION_FIXTURE_GENERATION_MISMATCH")
                seen.add(application)
                if reason == ProtectionReason.RECOVERY:
                    statuses[application] = lifecycle
                if lifecycle == "retired":
                    continue
                targets = row.get("attachments")
                expected = self._targets(application, connection)
                if (
                    not isinstance(targets, list) or len(targets) != len(expected)
                    or any(not isinstance(item, dict) or not isinstance(item.get("attachment_id"), str)
                           for item in targets)
                    or {item["attachment_id"]: item.get("resource_reference") for item in targets} != expected
                ):
                    raise ValueError("RETENTION_FIXTURE_REGISTRATION_TARGET_MISMATCH")
                handoff = self._handoffs.latest_for_application(connection.environment, application, binding.generation)
                if reason == ProtectionReason.IN_FLIGHT_DEPLOYMENT:
                    candidates = tuple(item for item in retained if item.application_id == application)
                    pins.update(_FixtureSource(application, item.revision, reason) for item in candidates)
                    if handoff is None and candidates:
                        continue
                if handoff is None or (
                    handoff.registration_generation == binding.generation
                    and handoff.registration_generation_digest != binding.generation_digest
                ):
                    raise ValueError("RETENTION_FIXTURE_RECOVERY_HANDOFF_MISSING")
                pins.add(_FixtureSource(application, handoff.application_source_revision, reason))
        return statuses, tuple(sorted(pins))

    def _qualification_generation(self, environment: str, digest: object) -> int:
        """Bind a qualification result to its retained local Registration Generation."""

        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("RETENTION_FIXTURE_QUALIFICATION_INVALID")
        proposal = self._generations.read_proposal(environment, digest)
        generation = proposal.registration_set.get("generation") if proposal is not None else None
        if type(generation) is not int or generation < 1:
            raise ValueError("RETENTION_FIXTURE_QUALIFICATION_GENERATION_MISSING")
        return generation

    def _qualified_source(
        self, environment: str, revision: FixtureRevision, generation: int, authority: str
    ) -> _FixtureSource:
        """Corroborate the exact qualification fixture revision with a retained handoff."""

        if not self._handoffs.contains_fixture_revision(environment, revision, generation):
            raise ValueError("RETENTION_FIXTURE_QUALIFICATION_HANDOFF_MISSING")
        reason = ProtectionReason.CANDIDATE if authority == "candidate" else ProtectionReason.RECOVERY
        return _FixtureSource(revision.application_id, revision.application_source_revision, reason)

    def _multi_qualification_source(
        self, connection: ApplicationProjectConnection, result: dict[str, Any], authority: str
    ) -> _FixtureSource:
        """Verify the multi-attachment result against its exact targets and accepted platform evidence."""

        environment = connection.environment
        platform = result.get("platform_qualification_digest")
        if not isinstance(platform, str) or not _DIGEST.fullmatch(platform):
            raise ValueError("RETENTION_FIXTURE_QUALIFICATION_INVALID")
        evidence_path = self._filesystem.state_path(f"environments/{environment}/qualification/evidence/{platform[7:]}.v1.json")
        evidence = load_lifecycle_document(evidence_path, "qualification-evidence")
        if (
            evidence.value is None or evidence.violations or evidence.digest != platform
            or evidence.value["environment"] != environment or evidence.value["source_authority"] != "accepted"
            or evidence.value["verdict"] != "qualified"
        ):
            raise ValueError("RETENTION_FIXTURE_PLATFORM_QUALIFICATION_MISMATCH")
        generation = self._qualification_generation(environment, result.get("registration_generation_digest"))
        if result.get("registration_generation") != generation:
            raise ValueError("RETENTION_FIXTURE_QUALIFICATION_INVALID")
        expected_targets = []
        for attachment, reference in self._targets(_MULTI_ATTACHMENT, connection).items():
            target = FixtureQualificationTarget(attachment, "/" if attachment == "web" else "/api", reference, "")
            expected_targets.append({
                "attachment_id": target.attachment_id,
                "mount_path": target.mount_path,
                "target_reference_digest": target.resource_reference_digest,
            })
        expected_targets.sort(key=lambda item: item["attachment_id"])
        if result.get("targets") != expected_targets:
            raise ValueError("RETENTION_FIXTURE_QUALIFICATION_TARGET_MISMATCH")
        revision = FixtureRevision(
            _MULTI_ATTACHMENT, result.get("fixture_source_revision"),
            result.get("integration_bundle_digest"), result.get("attachment_bundle_digest"),
        )
        return self._qualified_source(environment, revision, generation, authority)

    def _qualification_sources(self, connection: ApplicationProjectConnection) -> tuple[tuple[str, ...], tuple[_FixtureSource, ...]]:
        """Keep Accepted and Candidate fixture evidence independent across both qualification paths."""

        environment = connection.environment
        digests = []
        sources = []
        for authority in ("accepted", "candidate"):
            digest, platform = read_current_retention_qualification(self._filesystem, environment, authority)
            digests.append(digest)
            if platform is not None:
                generation = self._qualification_generation(environment, platform["registration_generation_digest"])
                for fixture in platform["fixture_revisions"]:
                    if fixture["application_id"] in _APPLICATIONS:
                        sources.append(self._qualified_source(environment, FixtureRevision(**fixture), generation, authority))
            digest, result = self._fixture_evidence.read_retention_result(environment, authority)
            digests.append(digest)
            if result is not None:
                sources.append(self._multi_qualification_source(connection, result, authority))
        return tuple(digests), tuple(sources)

    def _snapshot(
        self, connection: ApplicationProjectConnection, bundle: dict[str, Any] | None
    ) -> _FixtureProtectionSnapshot:
        """Collect complete fixture runtime, generation, and retained source coverage."""

        runtime = self._provider.read_fixture_runtime(connection)
        if tuple(item.target for item in runtime) != _TARGETS:
            raise ValueError("RETENTION_FIXTURE_RUNTIME_COVERAGE_INCOMPLETE")
        generations = self._generations.retention_generation_bindings(connection.environment)
        active = self._generation_provider.read_active_binding(connection.environment)
        if not generations.reviewed or active != generations.reviewed[0]:
            raise ValueError("RETENTION_FIXTURE_ACTIVE_GENERATION_MISMATCH")
        if bundle is not None and (
            active.generation != bundle.get("generation")
            or active.platform_source_revision != bundle.get("platform_source_revision")
        ):
            raise ValueError("RETENTION_FIXTURE_ACTIVE_GENERATION_MISMATCH")
        retained = self._retained_sources(connection)
        statuses, recovery = self._registration_sources(connection, generations, retained)
        digests, qualified = self._qualification_sources(connection)
        sources = tuple(sorted(set((*retained, *recovery, *qualified))))
        for application in _APPLICATIONS:
            targets = [item for item in runtime if item.target.application_id == application]
            present = sum(item.service is not None for item in targets)
            lifecycle = statuses.get(application)
            has_source = any(source.application_id == application for source in sources)
            if (present and present != len(targets)) or (not present and lifecycle == "active"):
                raise ValueError("RETENTION_FIXTURE_RUNTIME_COVERAGE_INCOMPLETE")
            if not present and lifecycle not in {"suspended", "retired"} and has_source:
                raise ValueError("RETENTION_FIXTURE_RUNTIME_ABSENCE_UNCORROBORATED")
            if present and not has_source:
                raise ValueError("RETENTION_FIXTURE_RUNTIME_SOURCE_UNAVAILABLE")
        return _FixtureProtectionSnapshot(runtime, generations, sources, digests)

    @staticmethod
    def _protections(snapshot: _FixtureProtectionSnapshot, inventory: ArtifactRegistryInventory) -> tuple[ImageProtection, ...]:
        """Resolve source tags and all observed runtime digests in the exact fixture package."""

        package = inventory.package
        images = {image.digest: image for image in inventory.images}
        tags = {tag: image.digest for image in inventory.images for tag in image.tags}
        pins = []
        for source in snapshot.sources:
            digest = tags.get(f"source-{source.revision}") if _REVISION.fullmatch(source.revision) else None
            if digest is None:
                raise ValueError("RETENTION_FIXTURE_SOURCE_TAG_MISSING")
            pins.append(ImageProtection(package, digest, source.reason))
        for item in snapshot.runtime:
            service = item.service
            if service is None:
                continue
            reasons: dict[str, set[ProtectionReason]] = {}
            for route in service.traffic:
                if route.percent:
                    reasons.setdefault(route.revision, set()).add(ProtectionReason.ACTIVE_TRAFFIC)
                if route.tag:
                    reasons.setdefault(route.revision, set()).add(ProtectionReason.TAGGED_REVISION)
            for name in (service.latest_ready, service.latest_created):
                reasons.setdefault(name, {ProtectionReason.IN_FLIGHT_DEPLOYMENT})
            if tuple(sorted(reasons)) != tuple(revision.name for revision in item.revisions):
                raise ValueError("RETENTION_FIXTURE_RUNTIME_COVERAGE_INCOMPLETE")
            for revision in item.revisions:
                digests = {revision.resolved_digest}
                if revision.configured_digest is not None:
                    if not matches_image_manifest(revision.configured_digest, revision.resolved_digest, images):
                        raise ValueError("RETENTION_FIXTURE_RUNTIME_DIGEST_MISMATCH")
                    digests.add(revision.configured_digest)
                for digest in sorted(digests):
                    pins.extend(ImageProtection(package, digest, reason) for reason in sorted(reasons[revision.name]))
        return tuple(pins)

    def preview(self, request: FixtureApplicationDeployRequest) -> RetentionPreview:
        """Preview the fixture package and bind the deployed digest to its source tag."""

        if request.application_id not in _APPLICATIONS or request.image.source_revision != request.source_revision:
            return RetentionPreview(self._provider.fixture_image_package, blocker="RETENTION_REQUEST_INVALID")
        review = RetentionRequest(
            request.environment, request.source_authority, request.source_revision,
            image_reference=request.image.reference,
        )
        return self._preview(review, request.integration_bundle)

    def _preview(self, review: RetentionRequest, bundle: dict[str, Any] | None) -> RetentionPreview:
        """Use the same complete fixture coverage and consistency checks for either entry point."""

        package = self._provider.fixture_image_package
        try:
            if review.environment != "staging":
                raise ValueError("RETENTION_REQUEST_INVALID")
            digest = None
            if review.image_reference is not None:
                if (
                    review.source_authority not in {"accepted", "candidate"}
                    or not review.source_revision or not _REVISION.fullmatch(review.source_revision)
                ):
                    raise ValueError("RETENTION_REQUEST_INVALID")
                digest = retention_image_digest(package, review.image_reference)
            connection = self._connection(review.environment, bundle)
            inventory = self._registry(connection)
            bindings = self._read_image_bindings() if self._read_image_bindings else None
            covered = self._snapshot(connection, bundle)
            if inventory.package != package:
                raise ValueError("RETENTION_REGISTRY_SCOPE_MISMATCH")
            if (
                self._connection(review.environment, bundle) != connection
                or self._registry(connection) != inventory
                or self._snapshot(connection, bundle) != covered
                or (self._read_image_bindings is not None and self._read_image_bindings() != bindings)
            ):
                raise ValueError("RETENTION_READBACK_CHANGED")
            if digest is not None and not any(
                image.digest == digest and f"source-{review.source_revision}" in image.tags for image in inventory.images
            ):
                raise ValueError("RETENTION_SOURCE_TAG_MISMATCH")
            return calculate_retention_preview(
                package, digest, inventory.images, self._protections(covered, inventory),
                immutable_tags=inventory.immutable_tags,
                removal_binding_blocker=bindings.removal_blocker if bindings is not None else None,
            )
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
            return blocked_retention_preview(package, error)

    def review(self, request: FixtureApplicationDeployRequest, specification_digest: str) -> None:
        """Record verified image readback, then review and optionally clean up before Terraform."""

        package = self._provider.fixture_image_package
        namespace = f"fixture/{request.application_id}"
        try:
            record_fixture_image_binding(self._filesystem, package, request, specification_digest)
        except ValueError as error:
            raise FixtureCommandError(str(error)) from error
        review = RetentionRequest(
            request.environment, request.source_authority, request.source_revision,
            specification_digest, request.image.reference, request.application_id,
        )
        def read_preview() -> RetentionPreview:
            return self.preview(request)

        preview = self._reviewer.review(
            review, read_preview, subject="Fixture suite", acknowledge=self._cleanup is None,
            namespace=f"{namespace}/reviews",
        )
        if preview.blocker in {
            "RETENTION_REQUEST_INVALID", "RETENTION_SOURCE_TAG_MISMATCH", "RETENTION_REGISTRY_SCOPE_MISMATCH",
        }:
            raise FixtureCommandError("RETENTION_FIXTURE_IMAGE_EVIDENCE_INVALID")
        if self._cleanup is not None and not preview.blocker and preview.proposed_removals:
            result = self._reviewer.execute_cleanup(
                review, RetentionReviewItem(preview, "Fixture suite", namespace),
                self._cleanup(read_preview), package,
            ).cleanup
            if result is not None and result.recovery_required:
                raise FixtureCommandError(result.blocker or "RETENTION_CLEANUP_RESTORATION_PENDING")

    def preview_package(self, environment: str) -> RetentionPreview:
        """Read the whole fixture package without an application deployment request."""

        return self._preview(RetentionRequest(environment), None)
