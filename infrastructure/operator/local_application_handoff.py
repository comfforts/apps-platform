"""Private publication for generic application handoff requests and families."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import stat
from typing import Any

from contracts.lifecycle import (
    canonical_lifecycle_bytes,
    canonical_versioned_lifecycle_bytes,
    lifecycle_digest,
    load_lifecycle_document,
    versioned_lifecycle_digest,
)
from infrastructure.operator.application_handoff import ApplicationHandoffCompiler
from infrastructure.operator.local import LocalFilesystem


_APPLICATION_ID = re.compile(r"[a-z][a-z0-9-]{1,61}[a-z0-9]")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _canonical(value: object) -> bytes:
    """Serialize private metadata with Canonical JSON Version 1 rules."""

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: object) -> str:
    """Bind private metadata to its exact canonical bytes."""

    return "sha256:" + hashlib.sha256(_canonical(value)).hexdigest()


@dataclass(frozen=True, slots=True)
class ApplicationHandoffPublication:
    """Least-data result for one request or compiled handoff publication."""

    outcome: str
    application_id: str
    request_digest: str | None = None
    request_path: str | None = None
    integration_bundle_digest: str | None = None
    integration_bundle_path: str | None = None
    attachment_bundle_digest: str | None = None
    attachment_bundle_path: str | None = None
    registration_intent_digest: str | None = None
    registration_intent_path: str | None = None
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ApplicationHandoffCheckResult:
    """Least-data result from compiling a handoff without publishing files."""

    outcome: str
    application_id: str
    contract_version: int | None = None
    attachment_ids: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ApplicationHandoffRecord:
    """Complete validated current handoff family read from private state."""

    request: dict[str, Any]
    integration_bundle: dict[str, Any]
    attachment_bundle: dict[str, Any]
    registration_intent: dict[str, Any]
    request_digest: str
    integration_bundle_digest: str
    attachment_bundle_digest: str
    registration_intent_digest: str
    request_path: str
    integration_bundle_path: str
    attachment_bundle_path: str
    registration_intent_path: str


class LocalApplicationHandoffStore:
    """Atomically publish and reread application-neutral handoff documents.

    All files remain beneath the ignored private operator state root with mode
    0600.  Immutable digest-addressed records are never replaced; only a small
    canonical current pointer is replaced.  Reads validate canonical bytes,
    digests, document relationships, and application/environment bindings and
    never access provider or application state.
    """

    def __init__(self, filesystem: LocalFilesystem) -> None:
        """Bind the store to the approved private atomic filesystem."""

        self._filesystem = filesystem

    @staticmethod
    def _application_base(environment: str, application_id: str) -> str:
        """Return one bounded logical application path after identifier checks."""

        if environment not in {"production", "staging"}:
            raise ValueError("application handoff environment is invalid")
        if _APPLICATION_ID.fullmatch(application_id) is None:
            raise ValueError("application handoff application ID is invalid")
        return f"environments/{environment}/applications/{application_id}"

    def publish_request(self, request: dict[str, Any]) -> ApplicationHandoffPublication:
        """Publish and reread one canonical application-owned request idempotently."""

        canonical = canonical_lifecycle_bytes(request, "application-handoff-request")
        request_digest = lifecycle_digest(request, "application-handoff-request")
        base = self._application_base(
            str(request["environment"]),
            str(request["application_id"]),
        )
        relative = (
            f"{base}/deployments/{request_digest[7:]}/"
            "application-handoff-request.v1.json"
        )
        self._publish_immutable(relative, canonical + b"\n")
        return ApplicationHandoffPublication(
            "deployed",
            str(request["application_id"]),
            request_digest=request_digest,
            request_path=str(self._filesystem.state_path(relative)),
        )

    def latest_deployment_request(self, environment: str, application_id: str) -> dict[str, Any] | None:
        """Reread the newest fixture deployment request from its private digest address.

        Deployment requests are create-only. Order by private publication time and
        digest, and reject malformed or incomplete paths rather than treating them
        as an empty history. Runtime readback covers any later reuse of an old request.
        """

        root = self._filesystem.state_path(self._application_base(environment, application_id)) / "deployments"
        if root.is_symlink():
            raise ValueError("application deployment directory is invalid")
        try:
            entries = tuple(root.iterdir())
        except FileNotFoundError:
            return None
        requests = []
        for entry in entries:
            path = entry / "application-handoff-request.v1.json"
            if (
                entry.is_symlink() or not entry.is_dir()
                or _DIGEST.fullmatch(f"sha256:{entry.name}") is None
                or path.is_symlink() or not path.is_file()
            ):
                raise ValueError("application deployment request path is invalid")
            details = path.stat()
            if stat.S_IMODE(details.st_mode) & 0o077:
                raise ValueError("application deployment request is not private")
            requests.append((details.st_mtime_ns, entry.name, path))
        if not requests:
            return None
        _, digest, path = max(requests)
        loaded = load_lifecycle_document(path, "application-handoff-request")
        value = loaded.value
        if (
            value is None or loaded.violations or loaded.digest != f"sha256:{digest}"
            or value["environment"] != environment or value["application_id"] != application_id
        ):
            raise ValueError("application deployment request binding is invalid")
        return value

    def _publish_immutable(self, relative: str, payload: bytes) -> None:
        """Create one immutable private file or accept only identical prior bytes."""

        try:
            self._filesystem.write_state(relative, payload, replace=False)
        except FileExistsError:
            if self._read_private(relative) != payload:
                raise ValueError("application handoff immutable publication conflict")
        if self._read_private(relative) != payload:
            raise ValueError("application handoff publication readback mismatch")

    @staticmethod
    def _matches_compilation(
        request: dict[str, Any],
        integration: dict[str, Any],
        attachment: dict[str, Any],
        intent: dict[str, Any],
    ) -> bool:
        """Require the family to be the exact pure projection of its request."""

        compiled = ApplicationHandoffCompiler().compile(integration, request)
        return (
            compiled.outcome == "compiled"
            and compiled.integration_bundle == integration
            and compiled.attachment_bundle == attachment
            and compiled.registration_intent == intent
        )

    @staticmethod
    def _metadata(
        request: dict[str, Any],
        integration: dict[str, Any],
        attachment: dict[str, Any],
        intent: dict[str, Any],
    ) -> dict[str, object]:
        """Build the self-bound current pointer for one canonical family."""

        value: dict[str, object] = {
            "format_version": 1,
            "environment": integration["environment"],
            "application_id": integration["application_id"],
            "contract_version": integration["contract_version"],
            "request_digest": lifecycle_digest(
                request,
                "application-handoff-request",
            ),
            "integration_bundle_digest": versioned_lifecycle_digest(
                integration,
                "platform-integration-bundle",
            ),
            "attachment_bundle_digest": versioned_lifecycle_digest(
                attachment,
                "application-attachment-bundle",
            ),
            "registration_intent_digest": versioned_lifecycle_digest(
                intent,
                "registration-intent",
            ),
        }
        value["handoff_digest"] = _digest(value)
        return value

    def publish(
        self,
        request: dict[str, Any],
        integration: dict[str, Any],
        attachment: dict[str, Any],
        intent: dict[str, Any],
    ) -> ApplicationHandoffRecord:
        """Publish one complete canonical family and reread it before success."""

        if not self._matches_compilation(
            request,
            integration,
            attachment,
            intent,
        ):
            raise ValueError("application handoff family is invalid")
        metadata = self._metadata(request, integration, attachment, intent)
        environment = str(metadata["environment"])
        application_id = str(metadata["application_id"])
        version = int(metadata["contract_version"])
        base = self._application_base(environment, application_id)
        immutable = (
            f"{base}/handoff-families/{str(metadata['handoff_digest'])[7:]}"
        )
        paths = {
            "request": f"{immutable}/application-handoff-request.v1.json",
            "integration": (
                f"{immutable}/platform-integration-bundle.v{version}.json"
            ),
            "attachment": (
                f"{immutable}/application-attachment-bundle.v{version}.json"
            ),
            "intent": f"{immutable}/registration-intent.v{version}.json",
            "manifest": f"{immutable}/handoff.v1.json",
            "current": f"{base}/handoff-families/current.v1.json",
        }
        payloads = {
            "request": canonical_lifecycle_bytes(
                request,
                "application-handoff-request",
            ),
            "integration": canonical_versioned_lifecycle_bytes(
                integration,
                "platform-integration-bundle",
            ),
            "attachment": canonical_versioned_lifecycle_bytes(
                attachment,
                "application-attachment-bundle",
            ),
            "intent": canonical_versioned_lifecycle_bytes(
                intent,
                "registration-intent",
            ),
            "manifest": _canonical(metadata),
        }
        for name, payload in payloads.items():
            self._publish_immutable(paths[name], payload + b"\n")
        self._filesystem.write_state(
            paths["current"],
            payloads["manifest"] + b"\n",
            replace=True,
        )
        record = self.read_current(environment, application_id)
        if record is None or record.request != request:
            raise ValueError("application handoff publication readback mismatch")
        return record

    def _read_private(self, relative: str) -> bytes | None:
        """Read one state file only while it remains a regular private file."""

        payload = self._filesystem.read_state(relative)
        if payload is None:
            return None
        path = self._filesystem.state_path(relative)
        if not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise ValueError("application handoff state is not private")
        return payload

    @staticmethod
    def _json(payload: bytes | None) -> dict[str, Any]:
        """Decode one bounded object without accepting partial or oversized data."""

        if payload is None or len(payload) > 262_144:
            raise ValueError("application handoff document is unavailable")
        try:
            value = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("application handoff document is invalid") from error
        if not isinstance(value, dict):
            raise ValueError("application handoff document is invalid")
        return value

    def read_current(
        self,
        environment: str,
        application_id: str,
    ) -> ApplicationHandoffRecord | None:
        """Read the exact current family with full canonical and digest validation."""

        base = self._application_base(environment, application_id)
        current = self._read_private(
            f"{base}/handoff-families/current.v1.json"
        )
        if current is None:
            return None
        metadata = self._json(current)
        required = {
            "format_version",
            "environment",
            "application_id",
            "contract_version",
            "request_digest",
            "integration_bundle_digest",
            "attachment_bundle_digest",
            "registration_intent_digest",
            "handoff_digest",
        }
        digest_input = {
            key: value for key, value in metadata.items() if key != "handoff_digest"
        }
        if (
            set(metadata) != required
            or metadata.get("format_version") != 1
            or metadata.get("environment") != environment
            or metadata.get("application_id") != application_id
            or metadata.get("contract_version") not in {2, 3}
            or any(
                not isinstance(metadata.get(field), str)
                or _DIGEST.fullmatch(str(metadata[field])) is None
                for field in (
                    "request_digest",
                    "integration_bundle_digest",
                    "attachment_bundle_digest",
                    "registration_intent_digest",
                    "handoff_digest",
                )
            )
            or metadata.get("handoff_digest") != _digest(digest_input)
            or current != _canonical(metadata) + b"\n"
        ):
            raise ValueError("application handoff pointer is invalid")
        immutable = (
            f"{base}/handoff-families/{str(metadata['handoff_digest'])[7:]}"
        )
        version = int(metadata["contract_version"])
        relatives = {
            "request": f"{immutable}/application-handoff-request.v1.json",
            "integration": (
                f"{immutable}/platform-integration-bundle.v{version}.json"
            ),
            "attachment": (
                f"{immutable}/application-attachment-bundle.v{version}.json"
            ),
            "intent": f"{immutable}/registration-intent.v{version}.json",
            "manifest": f"{immutable}/handoff.v1.json",
        }
        manifest = self._read_private(relatives["manifest"])
        if manifest != current:
            raise ValueError("application handoff manifest mismatch")
        request = self._json(self._read_private(relatives["request"]))
        integration = self._json(self._read_private(relatives["integration"]))
        attachment = self._json(self._read_private(relatives["attachment"]))
        intent = self._json(self._read_private(relatives["intent"]))
        canonical_payloads = (
            (
                relatives["request"],
                canonical_lifecycle_bytes(request, "application-handoff-request"),
            ),
            (
                relatives["integration"],
                canonical_versioned_lifecycle_bytes(
                    integration,
                    "platform-integration-bundle",
                ),
            ),
            (
                relatives["attachment"],
                canonical_versioned_lifecycle_bytes(
                    attachment,
                    "application-attachment-bundle",
                ),
            ),
            (
                relatives["intent"],
                canonical_versioned_lifecycle_bytes(intent, "registration-intent"),
            ),
        )
        if any(
            self._read_private(relative) != canonical + b"\n"
            for relative, canonical in canonical_payloads
        ):
            raise ValueError("application handoff document is not canonical")
        if (
            metadata["request_digest"]
            != lifecycle_digest(request, "application-handoff-request")
            or metadata["integration_bundle_digest"]
            != versioned_lifecycle_digest(
                integration,
                "platform-integration-bundle",
            )
            or metadata["attachment_bundle_digest"]
            != versioned_lifecycle_digest(
                attachment,
                "application-attachment-bundle",
            )
            or metadata["registration_intent_digest"]
            != versioned_lifecycle_digest(intent, "registration-intent")
            or request.get("environment") != environment
            or request.get("application_id") != application_id
            or not self._matches_compilation(
                request,
                integration,
                attachment,
                intent,
            )
        ):
            raise ValueError("application handoff binding is invalid")
        return ApplicationHandoffRecord(
            request,
            integration,
            attachment,
            intent,
            str(metadata["request_digest"]),
            str(metadata["integration_bundle_digest"]),
            str(metadata["attachment_bundle_digest"]),
            str(metadata["registration_intent_digest"]),
            str(self._filesystem.state_path(relatives["request"])),
            str(self._filesystem.state_path(relatives["integration"])),
            str(self._filesystem.state_path(relatives["attachment"])),
            str(self._filesystem.state_path(relatives["intent"])),
        )


class LocalApplicationHandoffOperator:
    """Compile and publish one generic handoff without provider interaction."""

    def __init__(
        self,
        compiler: ApplicationHandoffCompiler,
        store: LocalApplicationHandoffStore,
    ) -> None:
        """Bind the pure compiler to private atomic local publication."""

        self._compiler = compiler
        self._store = store

    def check(
        self,
        integration_bundle: dict[str, Any],
        handoff_request: dict[str, Any],
    ) -> ApplicationHandoffCheckResult:
        """Return compiler readiness for exact in-memory handoff inputs.

        The check executes the same deterministic compiler used by ``prepare`` and
        returns its ordered attachment projection or blockers. It never calls the
        private store, reads a provider, validates a live target, or publishes a
        canonical file.
        """

        application_id = str(handoff_request.get("application_id", "invalid"))
        compiled = self._compiler.compile(integration_bundle, handoff_request)
        if (
            compiled.outcome != "compiled"
            or compiled.registration_intent is None
        ):
            return ApplicationHandoffCheckResult(
                "blocked",
                application_id,
                blockers=compiled.blockers
                or ("APPLICATION_HANDOFF_COMPILATION_FAILED",),
            )
        intent = compiled.registration_intent
        additional = intent.get("additional_attachment_bindings", [])
        attachment_ids = (str(intent["attachment_id"]),) + tuple(
            str(item["attachment_id"])
            for item in additional
            if isinstance(item, dict)
        )
        return ApplicationHandoffCheckResult(
            "ready",
            application_id,
            contract_version=int(integration_bundle["contract_version"]),
            attachment_ids=attachment_ids,
        )

    def prepare(
        self,
        integration_bundle: dict[str, Any],
        handoff_request: dict[str, Any],
    ) -> ApplicationHandoffPublication:
        """Compile, publish, and reread one family or return stable blockers."""

        application_id = str(handoff_request.get("application_id", "invalid"))
        compiled = self._compiler.compile(integration_bundle, handoff_request)
        if (
            compiled.outcome != "compiled"
            or compiled.integration_bundle is None
            or compiled.attachment_bundle is None
            or compiled.registration_intent is None
        ):
            return ApplicationHandoffPublication(
                "blocked",
                application_id,
                blockers=compiled.blockers or ("APPLICATION_HANDOFF_COMPILATION_FAILED",),
            )
        try:
            record = self._store.publish(
                handoff_request,
                compiled.integration_bundle,
                compiled.attachment_bundle,
                compiled.registration_intent,
            )
        except (FileExistsError, OSError, ValueError):
            return ApplicationHandoffPublication(
                "blocked",
                application_id,
                blockers=("APPLICATION_HANDOFF_PUBLICATION_FAILED",),
            )
        return ApplicationHandoffPublication(
            "prepared",
            application_id,
            request_digest=record.request_digest,
            request_path=record.request_path,
            integration_bundle_digest=record.integration_bundle_digest,
            integration_bundle_path=record.integration_bundle_path,
            attachment_bundle_digest=record.attachment_bundle_digest,
            attachment_bundle_path=record.attachment_bundle_path,
            registration_intent_digest=record.registration_intent_digest,
            registration_intent_path=record.registration_intent_path,
        )


__all__ = (
    "ApplicationHandoffCheckResult",
    "ApplicationHandoffPublication",
    "ApplicationHandoffRecord",
    "LocalApplicationHandoffOperator",
    "LocalApplicationHandoffStore",
)
