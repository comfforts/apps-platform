"""Normalize exact Cloud Run service and revision facts for image retention."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Any

import httpx

from contracts import load_json_bytes


_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_LABEL = re.compile(r"[a-z][a-z0-9-]{0,62}")
_IMAGE_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_PLATFORM_SERVICE_LABELS = {"state_owner": "platform"}


class RetentionRuntimeError(RuntimeError):
    """An invalid Cloud Run binding with a least-data blocker code."""


@dataclass(frozen=True, order=True, slots=True)
class RetentionTraffic:
    """One observed Cloud Run route, including zero-percent tagged routes."""

    revision: str
    percent: int
    tag: str = ""


@dataclass(frozen=True, slots=True)
class RetentionService:
    """The observed service generation, traffic, and most recent runtime revisions."""

    identity: str
    generation: str
    traffic: tuple[RetentionTraffic, ...]
    latest_ready: str
    latest_created: str
    environment_label: str = ""


@dataclass(frozen=True, slots=True)
class RetentionRevision:
    """The configured package digest, if pinned, and Cloud Run's resolved digest."""

    name: str
    identity: str
    resolved_digest: str
    configured_digest: str | None


def _read_cloud_run_object(
    client: httpx.Client, url: str, *, invalid_code: str, failure_code: str
) -> dict[str, Any] | None:
    """Read a bounded object at a closed Cloud Run URL. Only HTTP 404 means absent."""

    try:
        with client.stream("GET", url, follow_redirects=False) as response:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                raise RetentionRuntimeError(failure_code)
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                    raise RetentionRuntimeError(invalid_code)
                body.extend(chunk)
        loaded = load_json_bytes(bytes(body), max_bytes=_MAX_RESPONSE_BYTES)
    except httpx.HTTPError:
        raise RetentionRuntimeError(failure_code) from None
    except (ValueError, RecursionError):
        raise RetentionRuntimeError(invalid_code) from None
    if loaded.violations or not isinstance(loaded.value, dict):
        raise RetentionRuntimeError(invalid_code)
    return loaded.value


def read_cloud_run_retention_service(
    client: httpx.Client,
    *,
    project: str,
    project_number: str,
    region: str,
    service: str,
    required_labels: Mapping[str, str] = _PLATFORM_SERVICE_LABELS,
    allowed_environments: tuple[str, ...] = ("staging",),
) -> RetentionService | None:
    """Read one exact Cloud Run service and verify its expected ownership labels."""

    if any(_LABEL.fullmatch(part) is None for part in (project, region, service)):
        raise RetentionRuntimeError("RETENTION_RUNTIME_SERVICE_INVALID")
    resource = f"namespaces/{project}/services/{service}"
    value = _read_cloud_run_object(
        client,
        f"https://{region}-run.googleapis.com/apis/serving.knative.dev/v1/{resource}",
        invalid_code="RETENTION_RUNTIME_SERVICE_INVALID",
        failure_code="RETENTION_RUNTIME_SERVICE_READBACK_FAILED",
    )
    if value is None:
        return None
    return retention_service(
        value, service, (project, project_number),
        required_labels=required_labels, allowed_environments=allowed_environments,
    )


def read_cloud_run_retention_revision(
    client: httpx.Client,
    *,
    project: str,
    project_number: str,
    region: str,
    service: str,
    name: str,
    package: str,
) -> RetentionRevision:
    """Read the resolved image from one closed revision in the selected regional project."""

    if any(_LABEL.fullmatch(part) is None for part in (project, region, service)):
        raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
    retention_revision_name(name, service)
    resource = f"namespaces/{project}/revisions/{name}"
    value = _read_cloud_run_object(
        client,
        f"https://{region}-run.googleapis.com/apis/serving.knative.dev/v1/{resource}",
        invalid_code="RETENTION_RUNTIME_REVISION_INVALID",
        failure_code="RETENTION_RUNTIME_REVISION_READBACK_FAILED",
    )
    if value is None:
        raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_MISSING")
    return retention_revision(value, name, service, (project, project_number), package)


def retention_revision_name(value: object, service: str) -> str:
    """Validate the name of a revision of the selected service before any provider call."""

    if not isinstance(value, str) or not value.startswith(f"{service}-") or not _LABEL.fullmatch(value):
        raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
    return value


def retention_service(
    value: dict[str, Any],
    service: str,
    namespaces: tuple[str, ...],
    *,
    required_labels: Mapping[str, str] = _PLATFORM_SERVICE_LABELS,
    allowed_environments: tuple[str, ...] = ("staging",),
) -> RetentionService:
    """Verify the selected service and normalize its reconciled traffic and latest revisions."""

    metadata = value.get("metadata")
    status = value.get("status")
    if not isinstance(metadata, dict) or not isinstance(status, dict):
        raise RetentionRuntimeError("RETENTION_RUNTIME_SERVICE_INVALID")
    labels = metadata.get("labels")
    environment = labels.get("environment") if isinstance(labels, dict) else None
    identity = metadata.get("uid")
    generation = str(metadata.get("generation"))
    if (
        metadata.get("name") != service
        or metadata.get("namespace") not in namespaces
        or not isinstance(labels, dict)
        or environment not in allowed_environments
        or any(labels.get(key) != expected for key, expected in required_labels.items())
        or not isinstance(identity, str)
        or not identity
        or not re.fullmatch(r"[1-9][0-9]*", generation)
    ):
        raise RetentionRuntimeError("RETENTION_RUNTIME_SERVICE_INVALID")
    if generation != str(status.get("observedGeneration")):
        raise RetentionRuntimeError("RETENTION_RUNTIME_RECONCILING")

    traffic = status.get("traffic")
    if not isinstance(traffic, list):
        raise RetentionRuntimeError("RETENTION_RUNTIME_TRAFFIC_INVALID")
    routes: list[RetentionTraffic] = []
    tags: set[str] = set()
    for item in traffic:
        if not isinstance(item, dict):
            raise RetentionRuntimeError("RETENTION_RUNTIME_TRAFFIC_INVALID")
        percent = item.get("percent", 0)
        tag = item.get("tag", "")
        if (
            type(percent) is not int or not 0 <= percent <= 100
            or not isinstance(tag, str) or (tag and (not _LABEL.fullmatch(tag) or tag in tags))
        ):
            raise RetentionRuntimeError("RETENTION_RUNTIME_TRAFFIC_INVALID")
        if tag:
            tags.add(tag)
        if percent or tag:
            routes.append(RetentionTraffic(retention_revision_name(item.get("revisionName"), service), percent, tag))
    if sum(route.percent for route in routes) != 100:
        raise RetentionRuntimeError("RETENTION_RUNTIME_TRAFFIC_INVALID")
    return RetentionService(
        identity,
        generation,
        tuple(sorted(routes)),
        retention_revision_name(status.get("latestReadyRevisionName"), service),
        retention_revision_name(status.get("latestCreatedRevisionName"), service),
        environment,
    )


def _resolved_image(status: dict[str, Any], container: dict[str, Any], package: str) -> str:
    """Reconcile the resolved digest in legacy and container-specific Cloud Run status."""

    values = [status.get("imageDigest", "")]
    statuses = status.get("containerStatuses", [])
    if not isinstance(statuses, list):
        raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
    if statuses:
        if len(statuses) != 1 or not isinstance(statuses[0], dict):
            raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
        name = container.get("name", "")
        if not isinstance(name, str) or (name and statuses[0].get("name") not in (name, None, "")):
            raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
        values.append(statuses[0].get("imageDigest", ""))
    digests: set[str] = set()
    for value in values:
        if value == "":
            continue
        if not isinstance(value, str):
            raise RetentionRuntimeError("RETENTION_RUNTIME_DIGEST_INVALID")
        if "@" in value and not value.startswith(f"{package}@"):
            raise RetentionRuntimeError("RETENTION_RUNTIME_PACKAGE_MISMATCH")
        digest = value.removeprefix(f"{package}@")
        if not _DIGEST.fullmatch(digest):
            raise RetentionRuntimeError("RETENTION_RUNTIME_DIGEST_INVALID")
        digests.add(digest)
    if not digests:
        raise RetentionRuntimeError("RETENTION_RUNTIME_DIGEST_MISSING")
    if len(digests) != 1:
        raise RetentionRuntimeError("RETENTION_RUNTIME_DIGEST_MISMATCH")
    return next(iter(digests))


def retention_revision(
    value: dict[str, Any], name: str, service: str, namespaces: tuple[str, ...], package: str
) -> RetentionRevision:
    """Verify the selected service revision and use the controller-resolved image digest."""

    retention_revision_name(name, service)
    metadata, spec, status = (value.get(field) for field in ("metadata", "spec", "status"))
    if not isinstance(metadata, dict) or not isinstance(spec, dict) or not isinstance(status, dict):
        raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
    labels = metadata.get("labels")
    identity = metadata.get("uid")
    if (
        metadata.get("name") != name
        or metadata.get("namespace") not in namespaces
        or not isinstance(labels, dict)
        or labels.get("serving.knative.dev/service") != service
        or not isinstance(identity, str)
        or not identity
    ):
        raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
    containers = spec.get("containers")
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
        raise RetentionRuntimeError("RETENTION_RUNTIME_REVISION_INVALID")
    configured = containers[0].get("image")
    if not isinstance(configured, str):
        raise RetentionRuntimeError("RETENTION_RUNTIME_DIGEST_MISSING")
    pinned = configured.removeprefix(f"{package}@") if configured.startswith(f"{package}@") else None
    if pinned is not None:
        if not _DIGEST.fullmatch(pinned):
            raise RetentionRuntimeError("RETENTION_RUNTIME_DIGEST_INVALID")
    elif not configured.startswith(f"{package}:") or not _IMAGE_TAG.fullmatch(configured[len(package) + 1:]):
        raise RetentionRuntimeError("RETENTION_RUNTIME_PACKAGE_MISMATCH")
    resolved = _resolved_image(status, containers[0], package)
    return RetentionRevision(name, identity, resolved, pinned)
