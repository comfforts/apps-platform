"""Calculate a read-only retention preview from verified, package-scoped facts."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
import re
from typing import Protocol


_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_VERSION_TARGET = 5
RETENTION_BATCH_SIZE = 10
RETENTION_PACKAGES = ("shared-edge", "fixture")


class ProtectionReason(StrEnum):
    """Stable reasons for keeping an image or a required manifest."""

    CURRENT_IMAGE = "current-image"
    IN_FLIGHT_DEPLOYMENT = "in-flight-deployment"
    ACTIVE_TRAFFIC = "active-traffic"
    TAGGED_REVISION = "tagged-revision"
    REVIEWED_ROLLBACK = "reviewed-rollback"
    RECOVERY = "recovery"
    QUALIFIED_RELEASE = "qualified-release"
    CANDIDATE = "candidate"
    RETAINED_FIXTURE_SOURCE = "retained-fixture-source"
    REQUIRED_MANIFEST = "required-manifest"


@dataclass(frozen=True)
class RegistryImage:
    """An exact digest in a fully qualified registry package.

    Upload time is expressed in epoch nanoseconds to preserve registry precision.
    Tags are package-local names. Manifests are direct child digests in the same package.
    Inventory-only artifacts such as attestations are classified separately from deployable images.
    """

    package: str
    digest: str
    uploaded_at_ns: int
    deployable: bool
    tags: tuple[str, ...] = ()
    manifests: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImageProtection:
    """A verified reason to keep an exact package and digest."""

    package: str
    digest: str
    reason: ProtectionReason


@dataclass(frozen=True, slots=True)
class RetentionRequest:
    """Identify the review environment and, during deployment, the source and closed image."""

    environment: str
    source_authority: str | None = None
    source_revision: str | None = None
    specification_digest: str | None = None
    image_reference: str | None = None
    application_id: str | None = None


def retention_image_digest(package: str, reference: str) -> str:
    """Return the digest only when the immutable reference names the exact package."""

    prefix = f"{package}@"
    if not reference.startswith(prefix) or not _DIGEST.fullmatch(reference[len(prefix):]):
        raise ValueError("RETENTION_IMAGE_REFERENCE_INVALID")
    return reference[len(prefix):]


def matches_image_manifest(parent: str, child: str, images: dict[str, RegistryImage]) -> bool:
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


@dataclass(frozen=True, order=True, slots=True)
class RetainedDeploymentImage:
    """An image from validated, source-bound private deployment history."""

    source_authority: str
    source_revision: str
    image_reference: str


@dataclass(frozen=True, slots=True)
class RetentionDeploymentHistory:
    """Accepted recovery, qualified releases, in-flight image, and prior runtime presence."""

    recovery_image: RetainedDeploymentImage | None
    runtime_expected: bool
    progress_digest: str | None = None
    in_flight_image: RetainedDeploymentImage | None = None
    qualified_release_images: tuple[RetainedDeploymentImage, ...] = ()


class ArtifactRetentionCheckpoint(Protocol):
    """Present a post-publication preview without granting provider mutation authority."""

    def review(
        self,
        request: RetentionRequest,
        read_history: Callable[[], RetentionDeploymentHistory],
    ) -> RetentionPreview | None:
        """Review a closed image stage and report any cleanup the operator approved."""


@dataclass(frozen=True)
class ProtectedImage:
    """One inventory row and the reasons requiring its retention."""

    image: RegistryImage
    reasons: tuple[ProtectionReason, ...]


@dataclass(frozen=True)
class RemovalProposal:
    """An excess deployable version and its eligibility under tag immutability."""

    image: RegistryImage
    blocked_by_immutable_tags: bool


@dataclass(frozen=True)
class BindingRetainedImage:
    """An otherwise excess image kept because its source binding cannot be verified."""

    image: RegistryImage
    reason: str


@dataclass(frozen=True)
class ImageCleanupResult:
    """An execution outcome with verified deletions and final repository readback."""

    outcome: str
    blocker: str | None = None
    deleted_digests: tuple[str, ...] = ()
    final_immutable_tags: bool | None = None

    @property
    def recovery_required(self) -> bool:
        """Indicate that no other protected work may start until recovery."""

        return self.outcome in {"restoration-pending", "recovery-required"}


@dataclass(frozen=True)
class RetentionPreview:
    """A package preview and any separate execution outcome for that batch."""

    package: str
    protected_versions: tuple[ProtectedImage, ...] = ()
    protected_manifests: tuple[ProtectedImage, ...] = ()
    retained_recent: tuple[RegistryImage, ...] = ()
    proposed_removals: tuple[RemovalProposal, ...] = ()
    protected_overflow: int = 0
    blocker: str | None = None
    retained_for_later: tuple[RegistryImage, ...] = ()
    latest_version_count: int = 0
    latest_retained_count: int = 0
    older_protected_count: int = 0
    immutable_tags: bool | None = None
    cleanup: ImageCleanupResult | None = None
    retained_by_source_binding: tuple[BindingRetainedImage, ...] = ()


class _InvalidInventory(ValueError):
    """An inventory validation failure carrying a stable, least-data code."""


def _index_inventory(package: str, inventory: Iterable[RegistryImage]) -> dict[str, RegistryImage]:
    """Deduplicate normalized rows or raise a stable code for inconsistent inventory."""

    images: dict[str, RegistryImage] = {}
    tag_targets: dict[str, str] = {}
    for image in inventory:
        if image.package != package:
            raise _InvalidInventory("RETENTION_PACKAGE_MISMATCH")
        if (
            _DIGEST.fullmatch(image.digest) is None
            or type(image.uploaded_at_ns) is not int
            or type(image.deployable) is not bool
        ):
            raise _InvalidInventory("RETENTION_INVENTORY_INVALID")
        normalized = replace(
            image,
            tags=tuple(sorted(set(image.tags))),
            manifests=tuple(sorted(set(image.manifests))),
        )
        if images.setdefault(image.digest, normalized) != normalized:
            raise _InvalidInventory("RETENTION_INVENTORY_CONFLICT")
        for tag in normalized.tags:
            if tag_targets.setdefault(tag, image.digest) != image.digest:
                raise _InvalidInventory("RETENTION_TAG_CONFLICT")
    return images


def calculate_retention_preview(
    package: str,
    current_digest: str | None,
    inventory: Iterable[RegistryImage],
    protections: Iterable[ImageProtection],
    *,
    immutable_tags: bool,
    removal_binding_blocker: Callable[[RegistryImage], str | None] | None = None,
) -> RetentionPreview:
    """Classify one package using complete, normalized inventory and protection facts.

    Count distinct deployable digests toward five, including protected versions first.
    Fill the remaining slots with the newest versions by upload time. Propose the
    ten oldest binding-eligible excess versions. Keep excess versions with
    unverified bindings and defer the rest until a later run. Break timestamp
    ties by ascending digest and keep child manifests of all retained versions outside
    the deployable count. Conflicting inventory, cross-package references, missing
    protected images, or an unresolved manifest graph block all proposals. The caller
    verifies provider coverage and freshness before invoking this calculation. This
    function performs no I/O and conveys no deletion authority. Standalone reviews
    supply no current publication and rely on the verified protection facts.
    """

    if not package or type(immutable_tags) is not bool:
        return RetentionPreview(package, blocker="RETENTION_INVENTORY_INVALID")
    try:
        images = _index_inventory(package, inventory)
    except _InvalidInventory as error:
        return RetentionPreview(package, blocker=str(error))

    reasons: dict[str, set[ProtectionReason]] = {}
    if current_digest is not None:
        reasons[current_digest] = {ProtectionReason.CURRENT_IMAGE}
    for protection in protections:
        if protection.package != package:
            return RetentionPreview(package, blocker="RETENTION_PACKAGE_MISMATCH")
        reasons.setdefault(protection.digest, set()).add(protection.reason)
    if reasons.keys() - images.keys():
        return RetentionPreview(package, blocker="RETENTION_PROTECTED_IMAGE_MISSING")

    dependencies = {digest: image.manifests for digest, image in images.items()}
    child_digests = {child for children in dependencies.values() for child in children}
    if child_digests - images.keys():
        return RetentionPreview(package, blocker="RETENTION_MANIFEST_MISSING")
    try:
        dependency_order = tuple(TopologicalSorter(dependencies).static_order())
    except CycleError:
        return RetentionPreview(package, blocker="RETENTION_MANIFEST_CYCLE")

    ranked = sorted(images.values(), key=lambda image: (-image.uploaded_at_ns, image.digest))
    versions = [image for image in ranked if image.deployable and image.digest not in child_digests]
    version_digests = {image.digest for image in versions}
    protected_count = sum(image.digest in reasons for image in versions)
    recent_slots = max(0, _VERSION_TARGET - protected_count)
    unprotected = [image for image in versions if image.digest not in reasons]
    retained_recent = tuple(unprotected[:recent_slots])
    latest = versions[:_VERSION_TARGET]
    recent_digests = {image.digest for image in retained_recent}
    latest_retained_count = sum(image.digest in reasons or image.digest in recent_digests for image in latest)
    older_protected_count = protected_count - sum(image.digest in reasons for image in latest)
    excess = sorted(unprotected[recent_slots:], key=lambda image: (image.uploaded_at_ns, image.digest))
    eligible: list[RegistryImage] = []
    retained_by_source_binding: list[BindingRetainedImage] = []
    for image in excess:
        reason = removal_binding_blocker(image) if removal_binding_blocker is not None else None
        if reason:
            retained_by_source_binding.append(BindingRetainedImage(image, reason))
        else:
            eligible.append(image)
    removal_batch = eligible[:RETENTION_BATCH_SIZE]
    retained_for_later = tuple(eligible[RETENTION_BATCH_SIZE:])

    retained_digests = recent_digests | {image.digest for image in retained_for_later}
    retained_digests.update(item.image.digest for item in retained_by_source_binding)
    for digest in reversed(dependency_order):
        if digest in reasons or digest in retained_digests:
            for child in dependencies[digest]:
                reasons.setdefault(child, set()).add(ProtectionReason.REQUIRED_MANIFEST)

    return RetentionPreview(
        package=package,
        protected_versions=tuple(
            ProtectedImage(image, tuple(sorted(reasons[image.digest])))
            for image in versions
            if image.digest in reasons
        ),
        protected_manifests=tuple(
            ProtectedImage(image, tuple(sorted(reasons[image.digest])))
            for image in ranked
            if image.digest not in version_digests and image.digest in reasons
        ),
        retained_recent=retained_recent,
        retained_for_later=retained_for_later,
        proposed_removals=tuple(
            RemovalProposal(image, immutable_tags and bool(image.tags))
            for image in removal_batch
        ),
        protected_overflow=max(0, protected_count - _VERSION_TARGET),
        latest_version_count=len(latest),
        latest_retained_count=latest_retained_count,
        older_protected_count=older_protected_count,
        immutable_tags=immutable_tags,
        retained_by_source_binding=tuple(retained_by_source_binding),
    )
