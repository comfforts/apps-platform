"""Read, display, and privately record the staging Shared Edge retention preview."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import re
from typing import Protocol

from contracts.lifecycle import load_lifecycle_document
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
)
from infrastructure.operator.cloud_run_retention import RetentionRevision, RetentionService
from infrastructure.operator.local_generation import ProviderGenerationBinding, RetentionGenerationBindings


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
    """Tie read-only staging inventory to the closed deployment and operator review."""

    def __init__(
        self,
        package: str,
        registry: Callable[[], ArtifactRegistryInventory],
        service: Callable[[str], RetentionService | None],
        runtime: _RuntimeReader,
        generation_bindings: Callable[[str], RetentionGenerationBindings],
        filesystem: FilesystemAdapter,
        terminal: OperatorTerminal,
    ) -> None:
        """Bind the preview to its exact package and injected readback boundaries."""

        self._package = package
        self._registry = registry
        self._service = service
        self._runtime = runtime
        self._generation_bindings = generation_bindings
        self._filesystem = filesystem
        self._terminal = terminal

    def _digest(self, image: str) -> str:
        """Extract a canonical digest only from the exact preview package."""

        prefix = f"{self._package}@"
        if not image.startswith(prefix) or not _DIGEST.fullmatch(image[len(prefix):]):
            raise ValueError("RETENTION_IMAGE_REFERENCE_INVALID")
        return image[len(prefix):]

    def _qualification_pin(
        self, environment: str, authority: str
    ) -> tuple[str, RetainedDeploymentImage | None]:
        """Read the current source-scoped evidence and corroborate its private digest."""

        root = f"environments/{environment}/qualification"
        if authority == "candidate":
            root += "/candidates"
        payload = self._filesystem.read_state(f"{root}/current-evidence.v1.json")
        if payload is None:
            return "", None
        try:
            pointer = json.loads(payload)
            digest = pointer.get("evidence_digest") if isinstance(pointer, dict) else None
            if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
                raise ValueError
            evidence = load_lifecycle_document(
                self._filesystem.state_path(f"{root}/evidence/{digest[7:]}.v1.json"),
                "qualification-evidence",
            )
        except (OSError, ValueError, RecursionError):
            raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID") from None
        value = evidence.value
        if (
            value is None or evidence.violations or evidence.digest != digest
            or value["environment"] != environment or value["source_authority"] != authority
        ):
            raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
        if value["verdict"] == "failed" and pointer.get("outcome") == "failed":
            return digest, None
        expected = "candidate-qualified" if authority == "candidate" else "qualified"
        components = [item["digest"] for item in value["component_revisions"] if item["name"] == "shared-edge-image"]
        if value["verdict"] != "qualified" or pointer.get("outcome") != expected or len(components) != 1:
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

        digest = self._digest(binding.image_reference)
        if not _SOURCE.fullmatch(binding.source_revision) or tags.get(f"source-{binding.source_revision}") != digest:
            raise ValueError("RETENTION_SOURCE_TAG_MISMATCH")
        return ImageProtection(self._package, digest, reason)

    @staticmethod
    def _matches_manifest(parent: str, child: str, images: dict[str, RegistryImage]) -> bool:
        """Recognize an exact digest or a transitive child of a registry image index."""

        pending = [parent]
        visited: set[str] = set()
        while pending:
            digest = pending.pop()
            if digest == child:
                return True
            if digest not in visited and digest in images:
                visited.add(digest)
                pending.extend(images[digest].manifests)
        return False

    def _protections(
        self, snapshot: _ProtectionSnapshot, inventory: ArtifactRegistryInventory
    ) -> tuple[ImageProtection, ...]:
        """Convert correlated provider and source references into exact protected digests."""

        images = {image.digest: image for image in inventory.images}
        tags = {tag: image.digest for image in inventory.images for tag in image.tags}
        qualified = tuple(pin for _, pin in snapshot.qualification if pin is not None)
        pins = []
        for binding in (*snapshot.history.images, *qualified):
            reason = ProtectionReason.CANDIDATE if binding.source_authority == "candidate" else ProtectionReason.RECOVERY
            pins.append(self._source_pin(binding, tags, reason))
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
            digest = self._digest(binding.image_reference)
            if digest not in {revision.configured_digest, revision.resolved_digest}:
                raise ValueError("RETENTION_REVIEWED_DIGEST_MISMATCH")
            reasons.setdefault(binding.revision_name, set()).add(reason)
        for revision in snapshot.revisions:
            digests = {revision.resolved_digest}
            if revision.configured_digest is not None:
                if not self._matches_manifest(revision.configured_digest, revision.resolved_digest, images):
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
                request.environment != "staging" or request.source_authority not in {"accepted", "candidate"}
                or not _SOURCE.fullmatch(request.source_revision) or not _DIGEST.fullmatch(request.specification_digest)
            ):
                raise ValueError("RETENTION_REQUEST_INVALID")
            current = self._digest(request.image_reference)
            inventory = self._registry()
            coverage = self._snapshot(request.environment, read_history)
            if inventory.package != self._package:
                raise ValueError("RETENTION_REGISTRY_SCOPE_MISMATCH")
            if self._registry() != inventory or self._snapshot(request.environment, read_history) != coverage:
                raise ValueError("RETENTION_READBACK_CHANGED")
            tags = {tag: image.digest for image in inventory.images for tag in image.tags}
            self._source_pin(
                RetainedDeploymentImage(request.source_authority, request.source_revision, request.image_reference),
                tags, ProtectionReason.CURRENT_IMAGE,
            )
            return calculate_retention_preview(
                self._package, current, inventory.images, self._protections(coverage, inventory),
                immutable_tags=inventory.immutable_tags,
            )
        except (OSError, ValueError, RuntimeError) as error:
            code = str(error)
            blocker = code if _BLOCKER.fullmatch(code) else "RETENTION_PROTECTION_READBACK_FAILED"
            return RetentionPreview(self._package, blocker=blocker)

    def review(self, request: RetentionRequest, read_history: Callable[[], RetentionDeploymentHistory]) -> None:
        """Show a read-only preview and store the review decision outside deployment progress."""

        try:
            result = self.preview(request, read_history)
            decision = "blocked" if result.blocker else "skipped"
            lines = [f"Shared Edge image retention preview · {self._package}"]
            if result.blocker:
                lines.append(f"Retention preview blocked ({result.blocker}).")
            else:
                lines.append(f"Five-version target. Protected overflow: {result.protected_overflow}.")
                for item in (*result.protected_versions, *result.protected_manifests):
                    lines.append(f"Keep {item.image.digest} ({', '.join(item.reasons)})")
                for image in result.retained_recent:
                    lines.append(f"Keep {image.digest} (recent version)")
                if not result.proposed_removals:
                    lines.append("No versions proposed for removal.")
                for proposal in result.proposed_removals:
                    image = proposal.image
                    seconds, nanoseconds = divmod(image.uploaded_at_ns, 1_000_000_000)
                    timestamp = datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S")
                    restriction = "blocked by immutable tags" if proposal.blocked_by_immutable_tags else "preview only"
                    lines.append(
                        f"Proposed {image.package}@{image.digest} · uploaded {timestamp}.{nanoseconds:09d}Z"
                        f" · tags {', '.join(image.tags) or '(none)'} · {restriction}"
                    )
            self._terminal.write("\n".join(lines))
            if not result.blocker:
                self._terminal.write("Acknowledge the read-only retention preview? [y/N]")
                try:
                    if self._terminal.confirm(""):
                        decision = "acknowledged"
                except EOFError:
                    pass
            self._record(request, result, decision)
        except KeyboardInterrupt:
            raise OperatorInterrupted from None

    def _record(self, request: RetentionRequest, preview: RetentionPreview, decision: str) -> None:
        """Record least-data, content-addressed preview evidence without moving any pointer."""

        if preview.blocker == "RETENTION_REQUEST_INVALID":
            return
        try:
            current_digest = self._digest(request.image_reference)
        except ValueError:
            current_digest = None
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
            "proposed": [
                {"digest": item.image.digest, "blocked_by_immutable_tags": item.blocked_by_immutable_tags}
                for item in preview.proposed_removals
            ],
            "protected_overflow": preview.protected_overflow,
        }
        payload = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        digest = hashlib.sha256(payload).hexdigest()
        try:
            self._filesystem.write_state(
                f"environments/{request.environment}/retention-previews/shared-edge/{digest}.v1.json",
                payload, replace=False,
            )
        except (OSError, ValueError):
            self._terminal.write("Retention preview evidence could not be recorded.")
