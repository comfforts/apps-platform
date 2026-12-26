"""Validate and retain the one-time staging fixture publication backfill."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import re
from typing import Any

from infrastructure.operator._interfaces import FilesystemAdapter
from infrastructure.operator.artifact_registry import ArtifactRegistryInventory
from infrastructure.operator.artifact_retention import retention_image_digest
from infrastructure.operator.fixture_lifecycle import fixture_runtime_targets
from infrastructure.operator.registry_coordination import RegistryLease


_DIRECTORY = "environments/staging/retention-previews/fixture/publications"
_PREPARATION = re.compile(
    r"environments/staging/fixtures/([a-z-]+)/preparations/([0-9a-f]{64})/preparation\.v1\.json",
)
_APPLICATIONS = frozenset(target.application_id for target in fixture_runtime_targets())
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_BUILD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_INVALID = "RETENTION_FIXTURE_BACKFILL_INVALID"


def _canonical(value: object) -> bytes:
    """Encode private evidence deterministically for content-addressed storage."""

    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _preparation_binding(filesystem: FilesystemAdapter, package: str, path: str) -> tuple[str, str]:
    """Verify a legacy preparation's canonical payload, directory hash, and exact fixture binding."""

    match = _PREPARATION.fullmatch(path)
    if match is None or match[1] not in _APPLICATIONS:
        raise ValueError(_INVALID)
    payload = filesystem.read_state(path)
    document = json.loads(payload or b"null")
    if not isinstance(document, dict) or payload != _canonical(document) + b"\n":
        raise ValueError(_INVALID)
    digest = document.pop("preparation_digest", None)
    source = document.get("fixture_source_revision")
    image = document.get("image_reference")
    if (
        digest != f"sha256:{match[2]}"
        or hashlib.sha256(_canonical(document)).hexdigest() != match[2]
        or document.get("format_version") != 1
        or document.get("environment") != "staging"
        or document.get("application_id") != match[1]
        or document.get("source_authority") not in {"accepted", "candidate"}
        or not isinstance(source, str)
        or not _SHA.fullmatch(source)
        or not isinstance(image, str)
    ):
        raise ValueError(_INVALID)
    return source, retention_image_digest(package, image)


def _bindings(
    filesystem: FilesystemAdapter, package: str, document: object,
) -> tuple[tuple[str, str], ...]:
    """Resolve reviewed preparation references and publication-only bindings."""

    if (
        not isinstance(document, dict)
        or set(document) != {"format_version", "environment", "package", "bindings"}
        or document["format_version"] != 1
        or document["environment"] != "staging"
        or document["package"] != package
        or not isinstance(document["bindings"], list)
        or not document["bindings"]
    ):
        raise ValueError(_INVALID)
    bindings = []
    build_ids = set()
    for row in document["bindings"]:
        if not isinstance(row, dict) or not isinstance(build_id := row.get("build_id"), str):
            raise ValueError(_INVALID)
        if not _BUILD_ID.fullmatch(build_id) or build_id in build_ids:
            raise ValueError(_INVALID)
        build_ids.add(build_id)
        if set(row) == {"build_id", "preparation"} and isinstance(row["preparation"], str):
            bindings.append(_preparation_binding(filesystem, package, row["preparation"]))
            continue
        if (
            set(row) != {"build_id", "source_revision", "image_digest"}
            or not isinstance(source := row["source_revision"], str)
            or not _SHA.fullmatch(source)
            or not isinstance(digest := row["image_digest"], str)
            or not _DIGEST.fullmatch(digest)
        ):
            raise ValueError(_INVALID)
        bindings.append((source, digest))
    if len({source for source, _ in bindings}) != len(bindings):
        raise ValueError(_INVALID)
    return tuple(bindings)


def read_fixture_backfill(filesystem: FilesystemAdapter, package: str) -> tuple[tuple[str, str], ...]:
    """Read approved immutable evidence without depending on live builds or undeleted images."""

    bindings = []
    try:
        for path in filesystem.list_state(_DIRECTORY, suffix=".v1.json"):
            payload = filesystem.read_state(path)
            if payload is None or path != f"{_DIRECTORY}/{hashlib.sha256(payload).hexdigest()}.v1.json":
                raise ValueError(_INVALID)
            document = json.loads(payload)
            if payload != _canonical(document) + b"\n":
                raise ValueError(_INVALID)
            bindings.extend(_bindings(filesystem, package, document))
    except (TypeError, ValueError) as error:
        raise ValueError(_INVALID) from error
    return tuple(bindings)


def record_fixture_backfill(
    filesystem: FilesystemAdapter, inventory: ArtifactRegistryInventory, build_project: str,
    rows: list[dict[str, str]], builds: list[dict[str, Any]],
    verify_publication: Callable[[str, str], None], lease: RegistryLease,
) -> str:
    """Check an approved one-time batch against fresh build, registry, and local history.

    Use the existing staging lease and write one immutable record only after
    every selected source agrees. No registry or deployment mutation is exposed.
    """

    package = inventory.package
    expected_root = f"projects/{build_project}/locations/us-west1/repositories/app-platform-images/packages/fixture"
    if package != f"us-west1-docker.pkg.dev/{build_project}/app-platform-images/fixture":
        raise ValueError(_INVALID)
    if lease.package != package or inventory.immutable_tags is not True:
        raise ValueError(_INVALID)
    lease.require_owner()
    document = {"environment": "staging", "format_version": 1, "package": package, "bindings": rows}
    bindings = _bindings(filesystem, package, document)
    build_ids = {row["build_id"] for row in rows}
    approved_builds = {build["id"]: build for build in builds if build.get("id") in build_ids}
    if sum(build.get("id") in build_ids for build in builds) != len(rows):
        raise ValueError(_INVALID)
    tagged = {tag: image for image in inventory.images for tag in image.tags}
    if len(tagged) != sum(len(image.tags) for image in inventory.images):
        raise ValueError(_INVALID)
    builds_by_image = {}
    for build in builds:
        substitutions = build.get("substitutions", {})
        source = substitutions.get("_SOURCE_REVISION")
        name = f"{package}:source-{source}"
        if build.get("status") == "SUCCESS" and substitutions.get("_IMAGE") == name:
            for output in build.get("results", {}).get("images", []):
                if output.get("name") == name:
                    builds_by_image.setdefault(name, set()).add(output.get("digest"))
    for row, (source, digest) in zip(rows, bindings, strict=True):
        build = approved_builds.get(row["build_id"], {})
        tag = f"source-{source}"
        image = tagged.get(tag)
        substitutions = build.get("substitutions", {})
        outputs = build.get("results", {}).get("images", [])
        output_tag = f"{package}:{tag}"
        if (
            image is None
            or not image.deployable
            or image.package != package
            or image.digest != digest
            or {name for name in image.tags if name.startswith("source-")} != {tag}
            or build.get("status") != "SUCCESS"
            or substitutions.get("_SOURCE_REVISION") != source
            or substitutions.get("_IMAGE") != output_tag
            or len(outputs) != 1
            or outputs[0].get("name") != output_tag
            or outputs[0].get("digest") != digest
            or outputs[0].get("artifactRegistryPackage") != f"{expected_root}/versions/{digest}"
            or builds_by_image.get(output_tag) != {digest}
        ):
            raise ValueError(_INVALID)
        verify_publication(source, f"{package}@{digest}")
    payload = _canonical(document) + b"\n"
    path = f"{_DIRECTORY}/{hashlib.sha256(payload).hexdigest()}.v1.json"
    lease.require_owner()
    filesystem.write_state(path, payload, replace=False)
    if filesystem.read_state(path) != payload:
        raise ValueError(_INVALID)
    return path
