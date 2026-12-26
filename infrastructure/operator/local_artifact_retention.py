"""Review Shared Edge retention and record staging cleanup decisions."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
import hashlib
import json
import re
from typing import Protocol

from infrastructure.operator._interfaces import FilesystemAdapter, OperatorInterrupted, OperatorTerminal
from infrastructure.operator.artifact_registry import ArtifactRegistryInventory
from infrastructure.operator.artifact_retention import (
    ImageProtection,
    ProtectionReason,
    RegistryImage,
    RetentionDeploymentHistory,
    RetentionPreview,
    RetentionRequest,
    RetainedDeploymentImage,
    calculate_retention_preview,
    matches_image_manifest,
    retention_image_digest,
)
from infrastructure.operator.cloud_run_retention import RetentionRevision, RetentionService
from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings
from infrastructure.operator.local_generation import ProviderGenerationBinding, RetentionGenerationBindings
from infrastructure.operator.qualification import read_current_retention_qualification
from infrastructure.operator.retention_cleanup import StagingImageRetentionCleanup


_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_SOURCE = re.compile(r"[0-9a-f]{40}")
_BLOCKER = re.compile(r"RETENTION_[A-Z0-9_]{1,96}")


class _RuntimeReader(Protocol):
    """Read Cloud Run and reviewed runtime bindings without changing traffic."""

    def read_retention_revision(self, environment: str, name: str, package: str) -> RetentionRevision: ...

    def read_active_binding(self, environment: str) -> ProviderGenerationBinding: ...


@dataclass(frozen=True, slots=True)
class _ProtectionSnapshot:
    """The coverage that must agree on both sides of a registry inventory read."""

    service: RetentionService | None
    revisions: tuple[RetentionRevision, ...]
    reviewed: tuple[ProviderGenerationBinding, ...]
    pending: tuple[ProviderGenerationBinding, ...]
    history: RetentionDeploymentHistory
    qualification: tuple[tuple[str, RetainedDeploymentImage | None], ...]


class LocalArtifactRetention:
    """Tie staging inventory and operator-approved cleanup to the closed deployment."""

    def __init__(
        self,
        package: str,
        registry: Callable[[], ArtifactRegistryInventory],
        service: Callable[[str], RetentionService | None],
        runtime: _RuntimeReader,
        generation_bindings: Callable[[str], RetentionGenerationBindings],
        filesystem: FilesystemAdapter,
        terminal: OperatorTerminal,
        *,
        read_image_bindings: Callable[[], DeploymentImageBindings] | None = None,
        cleanup: Callable[[Callable[[], RetentionPreview]], StagingImageRetentionCleanup] | None = None,
    ) -> None:
        """Bind the preview to its exact package and injected readback boundaries."""

        self._package = package
        self._registry = registry
        self._service = service
        self._runtime = runtime
        self._generation_bindings = generation_bindings
        self._filesystem = filesystem
        self._reviewer = LocalRetentionReview(filesystem, terminal)
        self._read_image_bindings = read_image_bindings
        self._cleanup = cleanup

    def _qualification_pin(
        self, environment: str, authority: str
    ) -> tuple[str, RetainedDeploymentImage | None]:
        """Return the exact source and image of the current passing platform result."""

        digest, value = read_current_retention_qualification(self._filesystem, environment, authority)
        if value is None:
            return digest, None
        components = [item["digest"] for item in value["component_revisions"] if item["name"] == "shared-edge-image"]
        if len(components) != 1:
            raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
        return digest, RetainedDeploymentImage(authority, value["source_revision"], f"{self._package}@{components[0]}")

    def _snapshot(
        self, environment: str, read_history: Callable[[], RetentionDeploymentHistory]
    ) -> _ProtectionSnapshot:
        """Resolve observed traffic, pending runtime, rollback and source-scoped evidence."""

        history = read_history()
        qualification = tuple(self._qualification_pin(environment, authority) for authority in ("accepted", "candidate"))
        service = self._service(environment)
        bindings = self._generation_bindings(environment)
        reviewed, pending = bindings.reviewed, bindings.pending
        if service is None:
            if history.runtime_expected or reviewed or pending or any(pin is not None for _, pin in qualification):
                raise ValueError("RETENTION_RUNTIME_ABSENCE_UNCORROBORATED")
            return _ProtectionSnapshot(None, (), (), (), history, qualification)

        if not reviewed:
            # Initial deployment can precede creation of the first private generation pointer.
            initial = self._runtime.read_active_binding(environment)
            if initial.generation != 1:
                raise ValueError("RETENTION_REVIEWED_RUNTIME_UNAVAILABLE")
            reviewed = (initial,)
        if any(binding.environment != environment for binding in (*reviewed, *pending)):
            raise ValueError("RETENTION_REVIEWED_RUNTIME_UNAVAILABLE")
        active_names = {route.revision for route in service.traffic if route.percent}
        if reviewed[0].revision_name not in active_names:
            raise ValueError("RETENTION_ACTIVE_GENERATION_MISMATCH")
        names = {route.revision for route in service.traffic} | {
            service.latest_created, service.latest_ready, *(binding.revision_name for binding in (*reviewed, *pending))
        }
        revisions = tuple(self._runtime.read_retention_revision(environment, name, self._package) for name in sorted(names))
        if tuple(revision.name for revision in revisions) != tuple(sorted(names)):
            raise ValueError("RETENTION_RUNTIME_REVISION_INVALID")
        return _ProtectionSnapshot(service, revisions, reviewed, pending, history, qualification)

    def _source_pin(
        self, binding: RetainedDeploymentImage, tags: dict[str, str], reason: ProtectionReason
    ) -> ImageProtection:
        """Require a retained source reference to agree with its authoritative registry tag."""

        digest = retention_image_digest(self._package, binding.image_reference)
        if not _SOURCE.fullmatch(binding.source_revision) or tags.get(f"source-{binding.source_revision}") != digest:
            raise ValueError("RETENTION_SOURCE_TAG_MISMATCH")
        return ImageProtection(self._package, digest, reason)

    def _protections(
        self, snapshot: _ProtectionSnapshot, inventory: ArtifactRegistryInventory
    ) -> tuple[ImageProtection, ...]:
        """Convert correlated provider and source references into exact protected digests."""

        images = {image.digest: image for image in inventory.images}
        tags = {tag: image.digest for image in inventory.images for tag in image.tags}
        pins = []
        for _, binding in snapshot.qualification:
            if binding is not None:
                reason = ProtectionReason.CANDIDATE if binding.source_authority == "candidate" else ProtectionReason.RECOVERY
                pins.append(self._source_pin(binding, tags, reason))
        if snapshot.history.recovery_image is not None:
            pins.append(self._source_pin(snapshot.history.recovery_image, tags, ProtectionReason.RECOVERY))
        for release in snapshot.history.qualified_release_images:
            pins.append(self._source_pin(release, tags, ProtectionReason.QUALIFIED_RELEASE))
        if snapshot.history.in_flight_image is not None:
            pins.append(self._source_pin(snapshot.history.in_flight_image, tags, ProtectionReason.IN_FLIGHT_DEPLOYMENT))
        if snapshot.service is None:
            return tuple(pins)

        reasons: dict[str, set[ProtectionReason]] = {}
        for route in snapshot.service.traffic:
            if route.percent:
                reasons.setdefault(route.revision, set()).add(ProtectionReason.ACTIVE_TRAFFIC)
            if route.tag:
                reasons.setdefault(route.revision, set()).add(ProtectionReason.TAGGED_REVISION)
        for name in (snapshot.service.latest_created, snapshot.service.latest_ready):
            if name not in reasons:
                reasons[name] = {ProtectionReason.IN_FLIGHT_DEPLOYMENT}
        revisions = {item.name: item for item in snapshot.revisions}
        reviewed_reasons = (ProtectionReason.RECOVERY, ProtectionReason.REVIEWED_ROLLBACK)
        bindings_with_reasons = (
            *zip(snapshot.reviewed, reviewed_reasons),
            *((binding, ProtectionReason.IN_FLIGHT_DEPLOYMENT) for binding in snapshot.pending),
        )
        for binding, reason in bindings_with_reasons:
            revision = revisions[binding.revision_name]
            digest = retention_image_digest(self._package, binding.image_reference)
            if digest not in {revision.configured_digest, revision.resolved_digest}:
                raise ValueError("RETENTION_REVIEWED_DIGEST_MISMATCH")
            reasons.setdefault(binding.revision_name, set()).add(reason)
        for revision in snapshot.revisions:
            digests = {revision.resolved_digest}
            if revision.configured_digest is not None:
                if not matches_image_manifest(revision.configured_digest, revision.resolved_digest, images):
                    raise ValueError("RETENTION_RUNTIME_DIGEST_MISMATCH")
                digests.add(revision.configured_digest)
            for digest in sorted(digests):
                pins.extend(ImageProtection(self._package, digest, reason) for reason in sorted(reasons[revision.name]))
        return tuple(pins)

    def preview(
        self, request: RetentionRequest, read_history: Callable[[], RetentionDeploymentHistory]
    ) -> RetentionPreview:
        """Calculate a preview only when consecutive registry and protection observations agree."""

        try:
            if (
                request.environment != "staging"
                or (request.image_reference is None) != (request.specification_digest is None)
                or (request.specification_digest is not None and not _DIGEST.fullmatch(request.specification_digest))
            ):
                raise ValueError("RETENTION_REQUEST_INVALID")
            current = None
            deployed_image = None
            if request.image_reference is not None:
                authority, revision = request.source_authority, request.source_revision
                if (
                    authority is None or authority not in {"accepted", "candidate"}
                    or not revision or not _SOURCE.fullmatch(revision)
                ):
                    raise ValueError("RETENTION_REQUEST_INVALID")
                current = retention_image_digest(self._package, request.image_reference)
                deployed_image = RetainedDeploymentImage(authority, revision, request.image_reference)
            inventory = self._registry()
            bindings = self._read_image_bindings() if self._read_image_bindings else None
            coverage = self._snapshot(request.environment, read_history)
            if inventory.package != self._package:
                raise ValueError("RETENTION_REGISTRY_SCOPE_MISMATCH")
            if (
                self._registry() != inventory
                or self._snapshot(request.environment, read_history) != coverage
                or (self._read_image_bindings is not None and self._read_image_bindings() != bindings)
            ):
                raise ValueError("RETENTION_READBACK_CHANGED")
            if deployed_image is not None:
                tags = {tag: image.digest for image in inventory.images for tag in image.tags}
                self._source_pin(deployed_image, tags, ProtectionReason.CURRENT_IMAGE)
            return calculate_retention_preview(
                self._package, current, inventory.images, self._protections(coverage, inventory),
                immutable_tags=inventory.immutable_tags,
                removal_binding_blocker=bindings.removal_blocker if bindings is not None else None,
            )
        except (OSError, ValueError, RuntimeError) as error:
            return blocked_retention_preview(self._package, error)

    def review(self, request: RetentionRequest, read_history: Callable[[], RetentionDeploymentHistory]) -> RetentionPreview:
        """Review Shared Edge after publication and run an individually approved cleanup."""

        def read_preview() -> RetentionPreview:
            return self.preview(request, read_history)

        preview = self._reviewer.review(
            request, read_preview, acknowledge=self._cleanup is None,
            subject="Shared Edge", namespace="shared-edge",
        )
        if self._cleanup is not None and not preview.blocker and preview.proposed_removals:
            return self._reviewer.execute_cleanup(
                request, RetentionReviewItem(preview, "Shared Edge", "shared-edge"),
                self._cleanup(read_preview), self._package,
            )
        return preview


def blocked_retention_preview(package: str, error: Exception) -> RetentionPreview:
    """Expose a stable blocker without provider payloads or private record details."""

    code = str(error)
    blocker = code if _BLOCKER.fullmatch(code) else "RETENTION_PROTECTION_READBACK_FAILED"
    return RetentionPreview(package, blocker=blocker)


@dataclass(frozen=True, slots=True)
class RetentionReviewItem:
    """One package preview with its terminal heading and private evidence namespace."""

    preview: RetentionPreview
    subject: str
    namespace: str


class LocalRetentionReview:
    """Present the common preview and store least-data acknowledgement separately."""

    def __init__(self, filesystem: FilesystemAdapter, terminal: OperatorTerminal) -> None:
        """Bind private evidence storage and the existing operator terminal."""

        self._filesystem = filesystem
        self._terminal = terminal

    @staticmethod
    def _image_row(image: RegistryImage) -> str:
        """Format a scoped package label, exact UTC upload time, and tag list."""

        label = image.package.rsplit("/", 1)[-1]
        seconds, nanoseconds = divmod(image.uploaded_at_ns, 1_000_000_000)
        timestamp = datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S")
        tags = ", ".join(image.tags) or "(no tags)"
        return f"{label}@{image.digest} · {timestamp}.{nanoseconds:09d}Z · {tags}"

    @staticmethod
    def _retention_summary(preview: RetentionPreview) -> str:
        """Describe the recent versions kept by policy and how many older versions need protection."""

        latest = preview.latest_version_count
        kept = preview.latest_retained_count
        if not latest:
            return "No versions available."
        if kept < latest:
            kept_summary = f"{kept} of the latest {latest} versions kept."
        elif latest == 1:
            kept_summary = "Latest version kept."
        else:
            kept_summary = f"Latest {latest} versions kept."

        older = preview.older_protected_count
        if not older:
            return f"{kept_summary} No other older versions need protection."
        other = "other " if kept == latest else ""
        versions = "version needs" if older == 1 else "versions need"
        return f"{kept_summary} {older} {other}older {versions} protection."

    def review(
        self,
        request: RetentionRequest,
        preview: Callable[[], RetentionPreview],
        *,
        subject: str,
        namespace: str,
        require_image_evidence: bool = False,
        acknowledge: bool = True,
    ) -> RetentionPreview:
        """Review one deployment checkpoint and return its package preview."""

        try:
            result = preview()
        except KeyboardInterrupt:
            raise OperatorInterrupted from None
        self.review_batch(
            request, (RetentionReviewItem(result, subject, namespace),), require_image_evidence=require_image_evidence,
            acknowledge=acknowledge or not result.proposed_removals,
        )
        return result

    def execute_cleanup(
        self, request: RetentionRequest, item: RetentionReviewItem, executor: StagingImageRetentionCleanup,
        expected_package: str,
    ) -> RetentionPreview:
        """Use typed approvals, then retain the verified result alongside preview evidence."""

        preview = item.preview
        result = executor.execute(request, preview, expected_package, self._terminal)
        record = {
            "request": asdict(request),
            "package": preview.package,
            "starting_immutable_tags": preview.immutable_tags,
            "proposed": [{"digest": row.image.digest, "tags": row.image.tags} for row in preview.proposed_removals],
            "cleanup": asdict(result),
        }
        payload = json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        digest = hashlib.sha256(payload).hexdigest()
        path = f"environments/{request.environment}/retention-cleanup/{item.namespace}/{digest}.v1.json"
        try:
            self._filesystem.write_state(path, payload, replace=False)
            if self._filesystem.read_state(path) != payload:
                raise ValueError("cleanup evidence readback mismatch")
        except (OSError, ValueError):
            self._terminal.write("RETENTION_CLEANUP_EVIDENCE_WRITE_FAILED")
            if not result.blocker:
                result = replace(result, outcome="blocked", blocker="RETENTION_CLEANUP_EVIDENCE_WRITE_FAILED")
        self._terminal.write(f"Image cleanup for {preview.package} · {result.blocker or result.outcome}")
        return replace(preview, cleanup=result)

    def review_batch(
        self, request: RetentionRequest, items: Sequence[RetentionReviewItem], *, acknowledge: bool = True,
        require_image_evidence: bool = False,
    ) -> None:
        """Display all results and record the preview, with optional shared acknowledgement.

        An execution caller requests its own exact approvals after this read-only
        review. Preview evidence never grants deletion authority.
        """

        try:
            for item in items:
                self._display(item.preview, item.subject, cleanup_enabled=not acknowledge)
            decision = "skipped"
            if acknowledge and any(not item.preview.blocker for item in items):
                self._terminal.write("Acknowledge the read-only retention preview? [y/N]")
                try:
                    if self._terminal.confirm(""):
                        decision = "acknowledged"
                except EOFError:
                    pass
            for item in items:
                package_decision = "blocked" if item.preview.blocker else decision
                self._record(
                    request, item.preview, package_decision, item.namespace,
                    require_image_evidence=require_image_evidence,
                )
        except KeyboardInterrupt:
            raise OperatorInterrupted from None

    def _display(self, result: RetentionPreview, subject: str, *, cleanup_enabled: bool) -> None:
        """Print one package's protection groups or its stable blocker."""

        lines = [f"{subject} image retention preview · {result.package}"]
        if result.blocker:
            lines.append(f"Retention preview blocked ({result.blocker}).")
        else:
            lines.append(self._retention_summary(result))
            groups: dict[str, list[RegistryImage]] = {}
            for item in (*result.protected_versions, *result.protected_manifests):
                groups.setdefault(f"Keep ({', '.join(item.reasons)})", []).append(item.image)
            if result.retained_recent:
                groups["Keep (recent versions)"] = list(result.retained_recent)
            if result.retained_for_later:
                groups["Retained (later removal batch)"] = list(result.retained_for_later)
            for retained in result.retained_by_source_binding:
                groups.setdefault(f"Retained ({retained.reason})", []).append(retained.image)
            for proposal in result.proposed_removals:
                if cleanup_enabled:
                    restriction = (
                        "requires temporary immutability approval"
                        if proposal.blocked_by_immutable_tags else "requires deletion approval"
                    )
                else:
                    restriction = "blocked by immutable tags" if proposal.blocked_by_immutable_tags else "preview only"
                groups.setdefault(f"Proposed removal ({restriction})", []).append(proposal.image)
            for heading, images in groups.items():
                lines.extend(("", heading))
                newest_first = sorted(images, key=lambda image: (-image.uploaded_at_ns, image.digest))
                lines.extend(self._image_row(image) for image in newest_first)
            if not result.proposed_removals:
                lines.extend(("", "No versions proposed for removal."))
        self._terminal.write("\n".join(lines))

    def _record(
        self, request: RetentionRequest, preview: RetentionPreview, decision: str, namespace: str,
        *, require_image_evidence: bool,
    ) -> None:
        """Save content-addressed preview evidence and verify required fixture image results."""

        if preview.blocker == "RETENTION_REQUEST_INVALID":
            if require_image_evidence:
                raise ValueError("RETENTION_FIXTURE_IMAGE_EVIDENCE_INVALID")
            return
        current_digest = None
        if request.image_reference is not None:
            try:
                current_digest = retention_image_digest(preview.package, request.image_reference)
            except ValueError:
                pass
        if require_image_evidence and (
            current_digest is None
            or request.source_authority not in {"accepted", "candidate"}
            or not _SOURCE.fullmatch(request.source_revision or "")
            or not _DIGEST.fullmatch(request.specification_digest or "")
            or not request.application_id
            or preview.blocker in {"RETENTION_SOURCE_TAG_MISMATCH", "RETENTION_REGISTRY_SCOPE_MISMATCH"}
        ):
            raise ValueError("RETENTION_FIXTURE_IMAGE_EVIDENCE_INVALID")
        evidence = {
            "environment": request.environment,
            "source_authority": request.source_authority,
            "source_revision": request.source_revision,
            "specification_digest": request.specification_digest,
            "package": preview.package,
            "image_digest": current_digest,
            "blocker": preview.blocker,
            "decision": decision,
            "protected": [
                {"digest": item.image.digest, "reasons": item.reasons}
                for item in (*preview.protected_versions, *preview.protected_manifests)
            ],
            "retained_recent": [image.digest for image in preview.retained_recent],
            "retained_for_later": [image.digest for image in preview.retained_for_later],
            "retained_by_source_binding": [
                {"digest": item.image.digest, "reason": item.reason} for item in preview.retained_by_source_binding
            ],
            "proposed": [
                {"digest": item.image.digest, "blocked_by_immutable_tags": item.blocked_by_immutable_tags}
                for item in preview.proposed_removals
            ],
            "protected_overflow": preview.protected_overflow,
        }
        if request.application_id is not None:
            evidence["application_id"] = request.application_id
        payload = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        digest = hashlib.sha256(payload).hexdigest()
        path = f"environments/{request.environment}/retention-previews/{namespace}/{digest}.v1.json"
        try:
            self._filesystem.write_state(path, payload, replace=False)
            if require_image_evidence and self._filesystem.read_state(path) != payload:
                raise ValueError("fixture image evidence readback mismatch")
        except (OSError, ValueError) as error:
            if require_image_evidence:
                raise ValueError("RETENTION_FIXTURE_IMAGE_EVIDENCE_WRITE_FAILED") from error
            self._terminal.write("Retention preview evidence could not be recorded.")
