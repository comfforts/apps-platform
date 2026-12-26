"""Store the staging registry lock in one generation-checked backend object."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict
import json
import re
from urllib.parse import quote

import httpx

from infrastructure.operator.registry_coordination import LockSnapshot, RegistryCoordinationError, RegistryLock


_STORAGE = "https://storage.googleapis.com"
_OBJECT = "operator/registry-retention/coordination.v1.json"
_MAX_RESPONSE_BYTES = 16384


class GcsRegistryLockStore:
    """Use a reserved object in the verified staging Platform State bucket."""

    def __init__(
        self,
        client: Callable[[], AbstractContextManager[httpx.Client]],
        bucket: str,
        project_number: str,
        region: str,
    ) -> None:
        """Bind the existing operator session and closed staging backend identity."""

        self._client = client
        self._bucket = bucket
        self._project_number = project_number
        self._region = region.upper()
        bucket_path = quote(bucket, safe="")
        self._bucket_url = f"{_STORAGE}/storage/v1/b/{bucket_path}"
        self._object_url = f"{self._bucket_url}/o/{quote(_OBJECT, safe='')}"
        self._upload_url = f"{_STORAGE}/upload/storage/v1/b/{bucket_path}/o"

    @staticmethod
    def _request(
        client: httpx.Client, method: str, url: str, *, absent_ok: bool = False, **kwargs,
    ) -> dict | None:
        """Read a bounded JSON response and distinguish CAS races from authoritative absence."""

        try:
            with client.stream(method, url, follow_redirects=False, **kwargs) as response:
                if response.status_code == 404 and absent_ok:
                    return None
                if response.status_code == 412:
                    raise RegistryCoordinationError("RETENTION_LOCK_CHANGED")
                if response.status_code != 200:
                    raise RegistryCoordinationError("RETENTION_LOCK_STORAGE_UNAVAILABLE")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
                    raw.extend(chunk)
            value = json.loads(raw, object_pairs_hook=_unique_keys)
        except httpx.HTTPError as error:
            raise RegistryCoordinationError("RETENTION_LOCK_STORAGE_UNAVAILABLE") from error
        except (ValueError, RecursionError) as error:
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID") from error
        if not isinstance(value, dict):
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        return value

    def _verify_bucket(self, client: httpx.Client) -> None:
        """Check ownership, privacy, and compatibility with conditional replacement."""

        value = self._request(client, "GET", self._bucket_url)
        assert value is not None
        iam, labels = value.get("iamConfiguration"), value.get("labels")
        uniform = iam.get("uniformBucketLevelAccess") if isinstance(iam, dict) else None
        if (
            value.get("name") != self._bucket
            or value.get("projectNumber") != self._project_number
            or value.get("location") != self._region
            or not isinstance(iam, dict)
            or iam.get("publicAccessPrevention") != "enforced"
            or not isinstance(uniform, dict)
            or uniform.get("enabled") is not True
            or not isinstance(labels, dict)
            or any(labels.get(key) != expected for key, expected in {
                "environment": "staging", "state_owner": "platform", "managed_by": "terraform",
            }.items())
            or value.get("retentionPolicy") is not None
        ):
            raise RegistryCoordinationError("RETENTION_LOCK_BUCKET_MISMATCH")

    def _generation(self, metadata: dict) -> int:
        """Get the exact object generation and reject a different object or bucket."""

        generation = metadata.get("generation")
        if (
            metadata.get("bucket") != self._bucket
            or metadata.get("name") != _OBJECT
            or not isinstance(generation, str)
            or re.fullmatch(r"[1-9][0-9]{0,19}", generation) is None
        ):
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        return int(generation)

    def read(self) -> LockSnapshot:
        """Read the live object and its contents under the same generation precondition."""

        with self._client() as client:
            self._verify_bucket(client)
            metadata = self._request(client, "GET", self._object_url, absent_ok=True)
            if metadata is None:
                return LockSnapshot(0, RegistryLock())
            generation = self._generation(metadata)
            value = self._request(
                client, "GET", self._object_url, params={"alt": "media", "ifGenerationMatch": str(generation)},
            )
        if value is None or set(value) - {"history_scope"} != {
            "version", "environment", "owner", "operation", "package", "restore_immutability",
        } or type(value["version"]) is not int or value["version"] != 1 or value["environment"] != "staging":
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        if (
            any(value[key] is not None and not isinstance(value[key], str) for key in ("owner", "operation", "package"))
            or type(value["restore_immutability"]) is not bool
        ):
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        return LockSnapshot(generation, RegistryLock(
            value["owner"], value["operation"], value["package"], value["restore_immutability"],
            value.get("history_scope"),
        ))

    def replace(self, generation: int, lock: RegistryLock) -> LockSnapshot:
        """Conditionally write a new generation, including an idle record on release."""

        document = {"version": 1, "environment": "staging", **asdict(lock)}
        if lock.history_scope is None:
            document.pop("history_scope")
        with self._client() as client:
            self._verify_bucket(client)
            metadata = self._request(
                client, "POST", self._upload_url, json=document,
                params={"uploadType": "media", "name": _OBJECT, "ifGenerationMatch": str(generation)},
            )
        assert metadata is not None
        updated = self._generation(metadata)
        if updated == generation:
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        return LockSnapshot(updated, lock)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous metadata or lock documents."""

    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate key")
    return value
