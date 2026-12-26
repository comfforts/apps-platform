"""Bounded Artifact Registry REST reads for the deployment retention preview."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import json
import re
import time
from typing import Any
from urllib.parse import unquote

import httpx

from infrastructure.operator.artifact_retention import RegistryImage


_API = "https://artifactregistry.googleapis.com/v1"
_PAGE_SIZE = 100
_MAX_PAGES = 100
_MAX_PAGE_BYTES = 2 * 1024 * 1024
_PACKAGE = re.compile(
    r"(?P<location>[a-z0-9-]+)-docker\.pkg\.dev/"
    r"(?P<project>[a-z][a-z0-9-]+)/(?P<repository>[a-z0-9][a-z0-9_-]*)/"
    r"(?P<image>[a-z0-9][a-z0-9._-]*)"
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_TIMESTAMP = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})",
    re.ASCII,
)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_IMAGE_TYPES = {
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
}
_INDEX_TYPES = {
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.index.v1+json",
}


class ArtifactRegistryReadbackError(RuntimeError):
    """Carry a stable readback blocker without credentials or provider payloads."""


class ArtifactRegistryMutationUncertain(ArtifactRegistryReadbackError):
    """A submitted registry mutation may still change provider state."""


@dataclass(frozen=True, slots=True)
class ArtifactRegistryInventory:
    """One verified package inventory with explicit Docker tag immutability."""

    package: str
    images: tuple[RegistryImage, ...]
    immutable_tags: bool


def _unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous JSON before interpreting any provider fields."""

    data = dict(items)
    if len(data) != len(items):
        raise ValueError("duplicate field")
    return data


def _json_response(response: httpx.Response) -> dict[str, Any]:
    """Decode one bounded JSON object with unique keys."""

    data = bytearray()
    for chunk in response.iter_bytes(chunk_size=65536):
        if len(data) + len(chunk) > _MAX_PAGE_BYTES:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_PAGE_TOO_LARGE")
        data.extend(chunk)
    payload = json.loads(data, object_pairs_hook=_unique_object)
    if not isinstance(payload, dict):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_RESPONSE_INVALID")
    return payload


def _get(
    client: httpx.Client, path: str, params: Mapping[str, str], *, absent_ok: bool = False,
) -> dict[str, Any] | None:
    """Read a bounded JSON object from the fixed HTTPS API without redirects."""

    try:
        with client.stream("GET", f"{_API}/{path}", params=params, follow_redirects=False) as response:
            if absent_ok and response.status_code == 404:
                return None
            if response.status_code != 200:
                raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_READBACK_FAILED")
            return _json_response(response)
    except httpx.HTTPError:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_READBACK_FAILED") from None
    except (ValueError, RecursionError):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_RESPONSE_INVALID") from None


def _rows(client: httpx.Client, path: str, field: str) -> Iterator[dict[str, Any]]:
    """Yield all rows from a list endpoint, rejecting incomplete or cyclic pagination."""

    params = {"pageSize": str(_PAGE_SIZE)}
    seen_tokens: set[str] = set()
    for _ in range(_MAX_PAGES):
        page = _get(client, path, params)
        assert page is not None
        items = page.get(field, [])
        if not isinstance(items, list) or not all(isinstance(row, dict) for row in items):
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_RESPONSE_INVALID")
        yield from items
        token = page.get("nextPageToken", "")
        if not isinstance(token, str) or len(token) > 4096 or token in seen_tokens:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_PAGINATION_INVALID")
        if not token:
            return
        seen_tokens.add(token)
        params["pageToken"] = token
    raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_PAGINATION_LIMIT")


def _suffix(value: object, prefixes: tuple[str, ...]) -> str:
    """Return the resource-local suffix after validating its exact parent."""

    if isinstance(value, str):
        for prefix in prefixes:
            if value.startswith(prefix):
                return unquote(value[len(prefix):])
    raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_SCOPE_MISMATCH")


def _upload_time(value: object) -> int:
    """Convert an RFC 3339 timestamp to epoch nanoseconds without rounding."""

    match = _TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_UPLOAD_TIME_INVALID")
    seconds, fraction, offset = match.groups()
    try:
        elapsed = datetime.fromisoformat(seconds + offset) - _EPOCH
    except (ValueError, OverflowError):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_UPLOAD_TIME_INVALID") from None
    whole_seconds = elapsed.days * 86400 + elapsed.seconds
    return whole_seconds * 1_000_000_000 + int((fraction or "").ljust(9, "0"))


def _image(package: str, digest: str, row: dict[str, Any]) -> RegistryImage:
    """Normalize a selected Docker image and validate its manifest relationships."""

    media_type = row.get("mediaType")
    artifact_type = row.get("artifactType", "")
    if not isinstance(media_type, str) or not media_type or not isinstance(artifact_type, str):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_MEDIA_TYPE_INVALID")
    index = media_type in _INDEX_TYPES
    if not (index or media_type in _IMAGE_TYPES or artifact_type):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_MEDIA_TYPE_INVALID")
    manifests = row.get("imageManifests", [])
    if not isinstance(manifests, list) or bool(manifests) != index:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_MANIFEST_INVALID")
    children: set[str] = set()
    for manifest in manifests:
        child = manifest.get("digest") if isinstance(manifest, dict) else None
        if not isinstance(child, str) or _DIGEST.fullmatch(child) is None:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_MANIFEST_INVALID")
        children.add(child)
    return RegistryImage(
        package=package,
        digest=digest,
        uploaded_at_ns=_upload_time(row.get("uploadTime")),
        deployable=not artifact_type,
        manifests=tuple(sorted(children)),
    )


def _repository(
    client: httpx.Client,
    resources: tuple[str, ...],
    labels: Mapping[str, str],
    require_cleanup_dry_run: bool,
    *,
    require_immutable: bool = True,
) -> tuple[str, bool]:
    """Validate staging repository ownership and return its update marker and tag setting."""

    repository = _get(client, resources[0], {})
    assert repository is not None
    if repository.get("name") not in resources or repository.get("format") != "DOCKER":
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_SCOPE_MISMATCH")
    observed_labels = repository.get("labels")
    if not isinstance(observed_labels, dict) or any(
        observed_labels.get(key) != value for key, value in labels.items()
    ):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_OWNER_MISMATCH")
    config = repository.get("dockerConfig", {})
    immutable = config.get("immutableTags", False) if isinstance(config, dict) else None
    cleanup_policies = repository.get("cleanupPolicies", {})
    if (
        repository.get("mode") != "STANDARD_REPOSITORY"
        or type(immutable) is not bool
        or (require_immutable and not immutable)
        or not isinstance(cleanup_policies, dict)
        or ((require_cleanup_dry_run or cleanup_policies) and repository.get("cleanupPolicyDryRun") is not True)
    ):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_POLICY_MISMATCH")
    marker = repository.get("updateTime")
    if not isinstance(marker, str) or _TIMESTAMP.fullmatch(marker) is None:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_RESPONSE_INVALID")
    return marker, immutable


def _repository_resources(
    package: str, project_number: str,
) -> tuple[re.Match[str], tuple[str, str]]:
    """Derive the two valid names for the same scoped repository."""

    match = _PACKAGE.fullmatch(package)
    if match is None or re.fullmatch(r"[1-9][0-9]*", project_number) is None:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_SCOPE_MISMATCH")
    location, project, repository, _ = match.groups()
    base = f"locations/{location}/repositories/{repository}"
    return match, (f"projects/{project}/{base}", f"projects/{project_number}/{base}")


def read_registry_tag_immutability(
    client: httpx.Client, package: str, project_number: str, labels: Mapping[str, str],
    *, require_cleanup_dry_run: bool,
) -> bool:
    """Read the tag setting by exact repository identity even if it is currently mutable."""

    _, resources = _repository_resources(package, project_number)
    _, immutable = _repository(client, resources, labels, require_cleanup_dry_run, require_immutable=False)
    return immutable


def restore_registry_tag_immutability(
    client: httpx.Client, package: str, project_number: str, labels: Mapping[str, str],
    *, require_cleanup_dry_run: bool,
) -> None:
    """Set only immutableTags to true for the verified staging repository."""

    write_registry_tag_immutability(
        client, package, project_number, labels,
        require_cleanup_dry_run=require_cleanup_dry_run, enabled=True,
    )


def write_registry_tag_immutability(
    client: httpx.Client, package: str, project_number: str, labels: Mapping[str, str],
    *, require_cleanup_dry_run: bool, enabled: bool,
) -> None:
    """Change only the tag setting of the verified repository."""

    _, resources = _repository_resources(package, project_number)
    _repository(client, resources, labels, require_cleanup_dry_run, require_immutable=False)
    try:
        with client.stream(
            "PATCH", f"{_API}/{resources[0]}",
            params={"updateMask": "dockerConfig.immutableTags"},
            json={"name": resources[0], "dockerConfig": {"immutableTags": enabled}},
            follow_redirects=False,
        ) as response:
            if response.status_code >= 500 or response.status_code == 408:
                raise ArtifactRegistryMutationUncertain("RETENTION_REGISTRY_SETTINGS_UNCERTAIN")
            if response.status_code != 200:
                raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_SETTINGS_WRITE_FAILED")
    except httpx.HTTPError as error:
        raise ArtifactRegistryMutationUncertain("RETENTION_REGISTRY_SETTINGS_UNCERTAIN") from error


def read_artifact_registry_inventory(
    client: httpx.Client,
    *,
    package: str,
    project_number: str,
    labels: Mapping[str, str],
    require_cleanup_dry_run: bool,
    allow_empty: bool = False,
    require_immutable: bool = True,
) -> ArtifactRegistryInventory:
    """Read complete inventory and tag bindings for one verified Docker package.

    The client carries the existing operator session. Requests use the fixed
    Artifact Registry HTTPS API. The repository owner supplies the package and
    its verified project number. Verify repository policy before and after listing,
    match image resources by exact package, and take tags from the full package tag
    listing. Any inconsistent or incomplete response raises a least-data blocker.
    """

    match, resources = _repository_resources(package, project_number)
    location, project, repository, image_name = match.groups()
    projects = (project, project_number)
    uri_prefixes = tuple(f"{location}-docker.pkg.dev/{ref}/{repository}/" for ref in projects)
    image_prefixes = tuple(f"{ref}/dockerImages/" for ref in resources)
    package_paths = tuple(f"{ref}/packages/{image_name}" for ref in resources)
    def repository_marker() -> tuple[str, bool]:
        """Read the active repository posture around inventory pagination."""

        return _repository(client, resources, labels, require_cleanup_dry_run, require_immutable=require_immutable)

    marker = repository_marker()

    images: dict[str, RegistryImage] = {}
    for row in _rows(client, f"{resources[0]}/dockerImages", "dockerImages"):
        local_uri = _suffix(row.get("uri"), uri_prefixes)
        path, _, digest = local_uri.rpartition("@")
        if (
            not path
            or _DIGEST.fullmatch(digest) is None
            or _suffix(row.get("name"), image_prefixes) != local_uri
        ):
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_IMAGE_INVALID")
        if path == image_name:
            normalized = _image(package, digest, row)
            if images.setdefault(digest, normalized) != normalized:
                raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_IMAGE_CONFLICT")
    if not images:
        if not allow_empty:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_PACKAGE_MISSING")
        if repository_marker() != marker:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_POLICY_CHANGED")
        return ArtifactRegistryInventory(package, (), immutable_tags=marker[1])
    if {child for image in images.values() for child in image.manifests} - images.keys():
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_MANIFEST_MISSING")

    tags: dict[str, str] = {}
    tag_prefixes = tuple(f"{path}/tags/" for path in package_paths)
    version_prefixes = tuple(f"{path}/versions/" for path in package_paths)
    for row in _rows(client, f"{package_paths[0]}/tags", "tags"):
        tag = _suffix(row.get("name"), tag_prefixes)
        version = _suffix(row.get("version"), version_prefixes)
        if _TAG.fullmatch(tag) is None or version not in images:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_TAG_INVALID")
        if tags.setdefault(tag, version) != version:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_TAG_CONFLICT")

    if repository_marker() != marker:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_POLICY_CHANGED")
    tags_by_digest: dict[str, list[str]] = defaultdict(list)
    for tag, digest in sorted(tags.items()):
        tags_by_digest[digest].append(tag)
    return ArtifactRegistryInventory(
        package,
        tuple(replace(images[digest], tags=tuple(tags_by_digest[digest])) for digest in sorted(images)),
        immutable_tags=marker[1],
    )


def _version_paths(package: str, project_number: str, digest: str) -> tuple[str, str]:
    """Derive the two canonical resource names for one exact Docker version."""

    match, resources = _repository_resources(package, project_number)
    if _DIGEST.fullmatch(digest) is None:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_DIGEST_INVALID")
    image = match["image"]
    suffix = f"packages/{image}/versions/{digest}"
    return f"{resources[0]}/{suffix}", f"{resources[1]}/{suffix}"


def registry_version_exists(
    client: httpx.Client, package: str, project_number: str, digest: str, tags: tuple[str, ...] = (),
) -> bool:
    """Accept only an exact version readback or authoritative HTTP 404 for that version."""

    paths = _version_paths(package, project_number, digest)
    value = _get(client, paths[0], {}, absent_ok=True)
    if value is None:
        package_path = paths[0].rsplit("/versions/", 1)[0]
        for tag in tags:
            if _TAG.fullmatch(tag) is None or _get(client, f"{package_path}/tags/{tag}", {}, absent_ok=True) is not None:
                raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_DELETE_TAG_REMAINS")
        return False
    if value.get("name") not in paths:
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_VERSION_SCOPE_MISMATCH")
    return True


def delete_registry_version(
    client: httpx.Client, package: str, project_number: str, digest: str, tags: tuple[str, ...],
) -> None:
    """Delete one exact version with its revalidated tags and wait for a terminal operation."""

    paths = _version_paths(package, project_number, digest)
    package_paths = tuple(path.rsplit("/versions/", 1)[0] for path in paths)
    tag_prefixes = tuple(f"{path}/tags/" for path in package_paths)
    version_prefixes = tuple(f"{path}/versions/" for path in package_paths)
    observed = set()
    for row in _rows(client, f"{package_paths[0]}/tags", "tags"):
        tag = _suffix(row.get("name"), tag_prefixes)
        target_digest = _suffix(row.get("version"), version_prefixes)
        if _TAG.fullmatch(tag) is None or _DIGEST.fullmatch(target_digest) is None:
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_TAG_INVALID")
        if target_digest == digest:
            observed.add(tag)
    if observed != set(tags):
        raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_DELETE_TAGS_CHANGED")
    try:
        with client.stream(
            "DELETE", f"{_API}/{paths[0]}", params={"force": "true"} if tags else {},
            follow_redirects=False,
        ) as response:
            if response.status_code >= 500 or response.status_code in {408, 429}:
                raise ArtifactRegistryMutationUncertain("RETENTION_REGISTRY_DELETE_UNCERTAIN")
            if response.status_code != 200:
                raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_DELETE_REJECTED")
            operation = _json_response(response)
    except (httpx.HTTPError, ValueError, RecursionError) as error:
        raise ArtifactRegistryMutationUncertain("RETENTION_REGISTRY_DELETE_UNCERTAIN") from error
    except ArtifactRegistryReadbackError as error:
        if str(error) == "RETENTION_REGISTRY_DELETE_REJECTED":
            raise
        raise ArtifactRegistryMutationUncertain("RETENTION_REGISTRY_DELETE_UNCERTAIN") from error
    _wait_for_registry_delete(client, operation, paths)


def _wait_for_registry_delete(client: httpx.Client, operation: dict[str, Any], paths: tuple[str, str]) -> None:
    """Poll only the scoped project and location returned by the delete request."""

    name = operation.get("name")
    expected = tuple(path.split("/repositories/", 1)[0] + "/operations/" for path in paths)
    try:
        suffix = _suffix(name, expected)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,255}", suffix):
            raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_OPERATION_SCOPE_MISMATCH")
        for _ in range(30):
            if operation.get("name") != name:
                raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_OPERATION_SCOPE_MISMATCH")
            if operation.get("done") is True:
                if "error" in operation:
                    raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_DELETE_FAILED")
                return
            time.sleep(1)
            next_operation = _get(client, name, {})
            assert next_operation is not None
            operation = next_operation
    except ArtifactRegistryReadbackError as error:
        if str(error) == "RETENTION_REGISTRY_DELETE_FAILED":
            raise
        raise ArtifactRegistryMutationUncertain("RETENTION_REGISTRY_DELETE_UNCERTAIN") from error
    raise ArtifactRegistryMutationUncertain("RETENTION_REGISTRY_DELETE_UNCERTAIN")
