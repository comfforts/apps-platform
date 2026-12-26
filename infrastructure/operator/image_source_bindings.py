"""Plan write-once source bindings from verified immutable staging image tags."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import re

from infrastructure.operator._interfaces import FilesystemAdapter
from infrastructure.operator.artifact_registry import ArtifactRegistryInventory


_SOURCE_TAG = re.compile(r"source-([0-9a-f]{40})")
_IMAGE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_BLOCKER = re.compile(r"(?:IMAGE_BINDING|RETENTION)_[A-Z0-9_]{1,96}")


@dataclass(frozen=True, slots=True)
class ImageSourceBindingPlan:
    """A private, content-addressed staging baseline or a public readback blocker."""

    package: str
    binding_count: int = 0
    digest: str | None = None
    path: str | None = None
    blocker: str | None = None


def _source_bindings(package: str, inventory: ArtifactRegistryInventory) -> dict[str, str]:
    """Extract exact source revisions and digests from one immutable package snapshot."""

    if inventory.package != package:
        raise ValueError("IMAGE_BINDING_PACKAGE_MISMATCH")
    if not inventory.immutable_tags:
        raise ValueError("IMAGE_BINDING_IMMUTABLE_TAGS_REQUIRED")
    bindings: dict[str, str] = {}
    for image in inventory.images:
        if image.package != package:
            raise ValueError("IMAGE_BINDING_PACKAGE_MISMATCH")
        for tag in image.tags:
            if not tag.startswith("source-"):
                continue
            match = _SOURCE_TAG.fullmatch(tag)
            if match is None or not image.deployable or not _IMAGE_DIGEST.fullmatch(image.digest):
                raise ValueError("IMAGE_BINDING_SOURCE_TAG_INVALID")
            if bindings.setdefault(match[1], image.digest) != image.digest:
                raise ValueError("IMAGE_BINDING_SOURCE_TAG_CONFLICT")
    return bindings


def plan_image_source_bindings(
    filesystem: FilesystemAdapter,
    package: str,
    read_inventory: Callable[[], ArtifactRegistryInventory],
) -> ImageSourceBindingPlan:
    """Recheck the source-tag inventory and save an immutable local staging plan.

    Both observations must agree while the repository enforces immutable tags.
    Only source SHAs and image digests enter the plan. The operation neither
    publishes bindings to Cloud Storage nor changes tags, images, or repositories.
    """

    try:
        bindings = _source_bindings(package, read_inventory())
        if _source_bindings(package, read_inventory()) != bindings:
            raise ValueError("IMAGE_BINDING_PLAN_READBACK_CHANGED")
    except (OSError, RuntimeError, ValueError) as error:
        code = str(error)
        blocker = code if _BLOCKER.fullmatch(code) else "IMAGE_BINDING_PLAN_READBACK_FAILED"
        return ImageSourceBindingPlan(package, blocker=blocker)

    document = {
        "binding_plan_version": 1,
        "environment": "staging",
        "package": package,
        "bindings": [
            {"source_revision": revision, "image_digest": digest}
            for revision, digest in sorted(bindings.items())
        ],
    }
    payload = json.dumps(document, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    digest = hashlib.sha256(payload).hexdigest()
    path = f"environments/staging/image-binding-plans/{digest}.v1.json"
    try:
        filesystem.write_state(path, payload, replace=False)
    except (OSError, ValueError):
        return ImageSourceBindingPlan(package, blocker="IMAGE_BINDING_PLAN_WRITE_FAILED")
    return ImageSourceBindingPlan(package, len(bindings), f"sha256:{digest}", path)
