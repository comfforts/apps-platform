"""Revision-bound AP-M9 qualification and read-only evidence verification."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any, Mapping, Protocol

from contracts.lifecycle import (
    lifecycle_digest,
    load_lifecycle_document,
    validate_lifecycle_document,
    validate_lifecycle_material,
)
from infrastructure.operator._interfaces import FilesystemAdapter


@dataclass(frozen=True, slots=True)
class QualifiedReleaseImage:
    """Match a passing Accepted qualification to the exact completed Shared Edge deployment."""

    source_revision: str
    profile_digest: str
    specification_digest: str
    deployment_progress_digest: str
    image_digest: str


def _load_retention_qualification(
    filesystem: FilesystemAdapter, path: str, digest: str, environment: str, authority: str
) -> dict[str, Any]:
    """Read canonical evidence and check its digest, environment, and Source Authority."""

    try:
        evidence = load_lifecycle_document(filesystem.state_path(path), "qualification-evidence")
    except (OSError, ValueError, RecursionError):
        raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID") from None
    value = evidence.value
    if (
        value is None or evidence.violations or evidence.digest != digest
        or value["environment"] != environment or value["source_authority"] != authority
    ):
        raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
    return value


def read_qualified_release_images(filesystem: FilesystemAdapter, environment: str) -> frozenset[QualifiedReleaseImage]:
    """Read passing Accepted staging evidence from the private qualification history."""

    if environment != "staging":
        raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
    directory = f"environments/{environment}/qualification/evidence"
    evidence_path = re.compile(rf"{re.escape(directory)}/([0-9a-f]{{64}})\.v1\.json")
    releases: set[QualifiedReleaseImage] = set()
    for path in filesystem.list_state(directory, suffix=".v1.json"):
        match = evidence_path.fullmatch(path)
        if match is None:
            raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
        value = _load_retention_qualification(filesystem, path, f"sha256:{match[1]}", environment, "accepted")
        if value["verdict"] != "qualified":
            continue
        components = [item["digest"] for item in value["component_revisions"] if item["name"] == "shared-edge-image"]
        if len(components) != 1:
            raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
        releases.add(QualifiedReleaseImage(
            value["source_revision"], value["profile_digest"], value["specification_digest"],
            value["deployment_progress_digest"], components[0],
        ))
    return frozenset(releases)


def read_current_retention_qualification(
    filesystem: FilesystemAdapter, environment: str, authority: str
) -> tuple[str, dict[str, Any] | None]:
    """Read and bind the scoped canonical evidence. Only passing results supply pins."""

    if environment != "staging" or authority not in {"accepted", "candidate"}:
        raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
    root = f"environments/{environment}/qualification"
    if authority == "candidate":
        root += "/candidates"
    payload = filesystem.read_state(f"{root}/current-evidence.v1.json")
    if payload is None:
        return "", None
    try:
        pointer = json.loads(payload)
        digest = pointer.get("evidence_digest") if isinstance(pointer, dict) else None
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID") from None
    value = _load_retention_qualification(
        filesystem, f"{root}/evidence/{digest[7:]}.v1.json", digest, environment, authority,
    )
    if value["verdict"] == "failed" and pointer.get("outcome") == "failed":
        return digest, None
    expected = "candidate-qualified" if authority == "candidate" else "qualified"
    if value["verdict"] != "qualified" or pointer.get("outcome") != expected:
        raise ValueError("RETENTION_QUALIFICATION_READBACK_INVALID")
    return digest, value


def _matching_accepted_deployment_evidence(
    filesystem: FilesystemAdapter,
    environment: str,
    status: Mapping[str, object],
) -> dict[str, Any] | None:
    """Read passing canonical evidence for the exact recorded Accepted Source deployment.

    Use the private accepted evidence pointer without writing state or contacting a
    provider. Return no evidence for an unreadable, invalid, or mismatched record.
    """

    if status.get("source_authority") != "accepted":
        return None
    root = f"environments/{environment}/qualification"
    try:
        payload = filesystem.read_state(f"{root}/current-evidence.v1.json")
        if payload is None:
            return None
        pointer = json.loads(payload)
        if not isinstance(pointer, dict) or pointer.get("outcome") != "qualified":
            return None
        digest = pointer.get("evidence_digest")
        if (
            not isinstance(digest, str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None
        ):
            return None
        loaded = load_lifecycle_document(
            filesystem.state_path(f"{root}/evidence/{digest[7:]}.v1.json"),
            "qualification-evidence",
        )
    except (OSError, ValueError):
        return None
    evidence = loaded.value
    if evidence is None or loaded.violations or loaded.digest != digest:
        return None
    bindings = {
        "environment": environment,
        "source_authority": "accepted",
        "source_revision": status.get("source_revision"),
        "profile_digest": status.get("profile_digest"),
        "specification_digest": status.get("specification_digest"),
        "deployment_progress_digest": status.get("progress_digest"),
        "verdict": "qualified",
    }
    if any(evidence.get(name) != expected for name, expected in bindings.items()):
        return None
    return evidence


def accepted_deployment_qualification_status(
    filesystem: FilesystemAdapter,
    environment: str,
    status: Mapping[str, object],
) -> str:
    """Report whether the recorded deployment has matching Accepted Source evidence."""

    return (
        "qualified"
        if _matching_accepted_deployment_evidence(filesystem, environment, status) is not None
        else "unqualified"
    )


def accepted_qualification_status(
    filesystem: FilesystemAdapter,
    environment: str,
    status: Mapping[str, object],
    generation_digest: str,
) -> str:
    """Require the passing deployment evidence to cover the exact generation for a handoff."""

    evidence = _matching_accepted_deployment_evidence(filesystem, environment, status)
    return (
        "qualified"
        if evidence is not None and evidence["registration_generation_digest"] == generation_digest
        else "unqualified"
    )


_CHECKS = {
    "admission-identity",
    "assertion-jwks",
    "attachment-posture",
    "catalogue-routing",
    "direct-origin-denial",
    "dns-tls",
    "isolation-limits",
    "lifecycle-rollback",
    "redaction",
    "source-integrity",
}
_VERIFICATIONS = {
    "deterministic",
    "provider-verified",
    "runtime-verified",
}
QUALIFICATION_CHECK_CAPABILITIES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "admission-identity": (
            "application-feature-denial",
            "authenticated-membership-independence",
            "directory-unavailability",
            "expired-session",
            "member-add",
            "member-reactivate",
            "member-remove",
            "member-suspend",
            "oauth",
            "owner-only-member-baseline",
            "public-identity-none",
            "public-identity-optional",
            "restricted-member-admission",
            "session",
            "stale-member-cache-bound",
            "logout",
            "visitor-header-replacement",
        ),
        "assertion-jwks": ("signed-assertion", "jwks"),
        "attachment-posture": ("attachment-iam",),
        "catalogue-routing": ("catalogue", "route-selection", "mount-rewrite"),
        "direct-origin-denial": ("direct-origin-denial",),
        "dns-tls": ("dns", "tls"),
        "isolation-limits": (
            "cross-application-isolation",
            "failure-isolation",
            "http",
            "sse",
            "websocket",
            "upload",
            "download",
            "stream-limits",
            "timeout",
            "concurrency",
        ),
        "lifecycle-rollback": (
            "detachment",
            "reactivation",
            "retirement",
            "rollback",
            "cache-window",
        ),
        "redaction": ("redaction",),
        "source-integrity": (
            "source-revision",
            "component-revisions",
            "fixture-revisions",
            "active-generation",
        ),
    }
)
_CHECK_VERIFICATIONS = {
    "admission-identity": "runtime-verified",
    "assertion-jwks": "runtime-verified",
    "attachment-posture": "provider-verified",
    "catalogue-routing": "runtime-verified",
    "direct-origin-denial": "provider-verified",
    "dns-tls": "provider-verified",
    "isolation-limits": "runtime-verified",
    "lifecycle-rollback": "provider-verified",
    "redaction": "deterministic",
    "source-integrity": "deterministic",
}
_BLOCKER = re.compile(r"[A-Z][A-Z0-9_]{2,63}")


@dataclass(frozen=True, slots=True)
class QualificationVerificationResult:
    """Carry one least-data live proof and its stable failure reasons."""

    verified: bool
    blockers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        normalized = tuple(sorted(set(self.blockers)))
        if normalized != self.blockers:
            raise ValueError("qualification verification blockers are not canonical")
        if any(_BLOCKER.fullmatch(blocker) is None for blocker in normalized):
            raise ValueError("qualification verification blocker is invalid")
        if self.verified == bool(normalized):
            raise ValueError("qualification verification result is inconsistent")


@dataclass(frozen=True, slots=True, order=True)
class ComponentRevision:
    name: str
    digest: str


@dataclass(frozen=True, slots=True, order=True)
class FixtureRevision:
    application_id: str
    application_source_revision: str
    integration_bundle_digest: str
    attachment_bundle_digest: str


@dataclass(frozen=True, slots=True, order=True)
class FixtureQualificationPolicy:
    """Non-secret active-generation expectations used by Live qualification."""

    application_id: str
    admission_mode: str
    identity_delivery: str
    catalogue_visibility: str
    catalogue_title: str
    route_prefix: str
    target_reference: str
    target_audience: str | None


@dataclass(frozen=True, slots=True)
class QualificationRequest:
    environment: str
    source_revision: str
    profile_digest: str
    specification_digest: str
    deployment_progress_digest: str
    registration_generation_digest: str
    component_revisions: tuple[ComponentRevision, ...]
    fixture_revisions: tuple[FixtureRevision, ...]
    source_authority: str = "accepted"


@dataclass(frozen=True, slots=True)
class QualificationReadback:
    """Closed current facts; deliberately exposes no Application State accessor."""

    environment: str
    lifecycle_state: str
    source_revision: str
    profile_digest: str
    specification_digest: str
    deployment_progress_digest: str
    registration_generation_digest: str
    component_revisions: tuple[ComponentRevision, ...]
    fixture_revisions: tuple[FixtureRevision, ...]
    source_authority: str = "accepted"
    fixture_policies: tuple[FixtureQualificationPolicy, ...] = ()


@dataclass(frozen=True, slots=True)
class QualificationCheckObservation:
    """One bounded result whose raw observation is scanned, hashed, then discarded."""

    check_id: str
    outcome: str
    verification: str
    observation: Mapping[str, object]
    blockers: tuple[str, ...] = ()


class QualificationStateReader(Protocol):
    def read_current(self, environment: str) -> QualificationReadback: ...


class QualificationEvaluator(Protocol):
    def evaluate(
        self,
        current: QualificationReadback,
    ) -> tuple[QualificationCheckObservation, ...]: ...


@dataclass(frozen=True, slots=True)
class QualificationProbeRequest:
    check_id: str
    capabilities: tuple[str, ...]
    current: QualificationReadback


@dataclass(frozen=True, slots=True)
class QualificationProbeOutcome:
    outcome: str
    observation: Mapping[str, object]
    blockers: tuple[str, ...] = ()


class QualificationProbe(Protocol):
    def evaluate(
        self,
        request: QualificationProbeRequest,
    ) -> QualificationProbeOutcome: ...


@dataclass(frozen=True, slots=True)
class QualificationFailureInjection:
    """Explicit repository-test-only failure selected by closed check identifier."""

    check_id: str
    blocker: str

    def __post_init__(self) -> None:
        if self.check_id not in _CHECKS:
            raise ValueError("unknown qualification check")
        if _BLOCKER.fullmatch(self.blocker) is None:
            raise ValueError("failure injection blocker must be a coarse code")


class QualificationSuiteEvaluator:
    """Run the complete closed qualification profile through one probe seam."""

    def __init__(
        self,
        probe: QualificationProbe,
        *,
        failure_injections: tuple[QualificationFailureInjection, ...] = (),
    ) -> None:
        identifiers = [item.check_id for item in failure_injections]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("duplicate qualification failure injection")
        self._probe = probe
        self._injections = {
            item.check_id: item.blocker for item in failure_injections
        }

    @staticmethod
    def _invalid(check_id: str) -> QualificationCheckObservation:
        return QualificationCheckObservation(
            check_id=check_id,
            outcome="fail",
            verification=_CHECK_VERIFICATIONS[check_id],
            observation={
                "check_id": check_id,
                "outcome": "invalid-probe-result",
            },
            blockers=("QUALIFICATION_PROBE_RESULT_INVALID",),
        )

    def _evaluate_check(
        self,
        check_id: str,
        current: QualificationReadback,
    ) -> QualificationCheckObservation:
        injected = self._injections.get(check_id)
        if injected is not None:
            return QualificationCheckObservation(
                check_id=check_id,
                outcome="fail",
                verification="deterministic",
                observation={
                    "check_id": check_id,
                    "outcome": "injected-failure",
                },
                blockers=(injected,),
            )
        request = QualificationProbeRequest(
            check_id=check_id,
            capabilities=QUALIFICATION_CHECK_CAPABILITIES[check_id],
            current=current,
        )
        try:
            result = self._probe.evaluate(request)
        except Exception:
            return QualificationCheckObservation(
                check_id=check_id,
                outcome="fail",
                verification=_CHECK_VERIFICATIONS[check_id],
                observation={
                    "check_id": check_id,
                    "outcome": "probe-failed",
                },
                blockers=("QUALIFICATION_PROBE_FAILED",),
            )
        valid = (
            result.outcome in {"blocked", "fail", "pass", "unavailable"}
            and isinstance(result.observation, Mapping)
            and all(_BLOCKER.fullmatch(item) for item in result.blockers)
            and (
                (result.outcome == "pass" and not result.blockers)
                or (result.outcome != "pass" and bool(result.blockers))
            )
        )
        if not valid:
            return self._invalid(check_id)
        return QualificationCheckObservation(
            check_id=check_id,
            outcome=result.outcome,
            verification=_CHECK_VERIFICATIONS[check_id],
            observation=result.observation,
            blockers=tuple(sorted(set(result.blockers))),
        )

    def evaluate(
        self,
        current: QualificationReadback,
    ) -> tuple[QualificationCheckObservation, ...]:
        rollback_check = "lifecycle-rollback"
        observations = [
            self._evaluate_check(check_id, current)
            for check_id in sorted(
                set(QUALIFICATION_CHECK_CAPABILITIES) - {rollback_check}
            )
        ]
        if any(item.outcome != "pass" for item in observations):
            observations.append(
                QualificationCheckObservation(
                    check_id=rollback_check,
                    outcome="blocked",
                    verification=_CHECK_VERIFICATIONS[rollback_check],
                    observation={
                        "check_id": rollback_check,
                        "outcome": "prerequisite-failed",
                    },
                    blockers=("QUALIFICATION_ROLLBACK_PREREQUISITE_FAILED",),
                )
            )
        else:
            observations.append(self._evaluate_check(rollback_check, current))
        return tuple(observations)


@dataclass(frozen=True, slots=True)
class QualificationResult:
    outcome: str
    evidence: dict[str, Any] | None
    evidence_digest: str | None
    blockers: tuple[str, ...] = ()


class QualificationLifecycle:
    """Validate current state and compile only redacted qualification evidence."""

    def __init__(
        self,
        state_reader: QualificationStateReader,
        evaluator: QualificationEvaluator,
    ) -> None:
        self._state_reader = state_reader
        self._evaluator = evaluator

    @staticmethod
    def _blocked(*blockers: str) -> QualificationResult:
        return QualificationResult(
            outcome="blocked",
            evidence=None,
            evidence_digest=None,
            blockers=tuple(sorted(set(blockers))),
        )

    @staticmethod
    def _readback_blockers(
        request: QualificationRequest,
        current: QualificationReadback,
    ) -> tuple[str, ...]:
        blockers: list[str] = []
        comparisons = (
            (
                current.environment == request.environment,
                "QUALIFICATION_ENVIRONMENT_MISMATCH",
            ),
            (
                current.source_revision == request.source_revision,
                "QUALIFICATION_SOURCE_MISMATCH",
            ),
            (
                current.source_authority == request.source_authority,
                "QUALIFICATION_SOURCE_AUTHORITY_MISMATCH",
            ),
            (
                current.profile_digest == request.profile_digest,
                "QUALIFICATION_PROFILE_MISMATCH",
            ),
            (
                current.specification_digest == request.specification_digest,
                "QUALIFICATION_SPECIFICATION_MISMATCH",
            ),
            (
                current.deployment_progress_digest
                == request.deployment_progress_digest,
                "QUALIFICATION_PROGRESS_MISMATCH",
            ),
            (
                current.registration_generation_digest
                == request.registration_generation_digest,
                "QUALIFICATION_GENERATION_MISMATCH",
            ),
            (
                tuple(sorted(current.component_revisions))
                == tuple(sorted(request.component_revisions)),
                "QUALIFICATION_COMPONENT_MISMATCH",
            ),
            (
                tuple(sorted(current.fixture_revisions))
                == tuple(sorted(request.fixture_revisions)),
                "QUALIFICATION_FIXTURE_MISMATCH",
            ),
        )
        if current.lifecycle_state != "deployed":
            blockers.append("PLATFORM_NOT_DEPLOYED")
        blockers.extend(code for matches, code in comparisons if not matches)
        return tuple(sorted(set(blockers)))

    @staticmethod
    def _observation_digest(observation: Mapping[str, object]) -> str | None:
        if validate_lifecycle_material(observation):
            return None
        try:
            payload = json.dumps(
                observation,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError):
            return None
        return "sha256:" + hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _fixture_value(fixture: FixtureRevision) -> dict[str, str]:
        return {
            "application_id": fixture.application_id,
            "application_source_revision": fixture.application_source_revision,
            "integration_bundle_digest": fixture.integration_bundle_digest,
            "attachment_bundle_digest": fixture.attachment_bundle_digest,
        }

    def qualify(self, request: QualificationRequest) -> QualificationResult:
        try:
            current = self._state_reader.read_current(request.environment)
        except Exception:
            return self._blocked("QUALIFICATION_READBACK_FAILED")
        readback_blockers = self._readback_blockers(request, current)
        if readback_blockers:
            return self._blocked(*readback_blockers)

        try:
            observations = self._evaluator.evaluate(current)
        except Exception:
            return self._blocked("QUALIFICATION_EVALUATION_FAILED")
        identifiers = [item.check_id for item in observations]
        if len(identifiers) != len(set(identifiers)) or set(identifiers) != _CHECKS:
            return self._blocked("QUALIFICATION_CHECK_SET_INVALID")
        if any(item.verification not in _VERIFICATIONS for item in observations):
            return self._blocked("QUALIFICATION_VERIFICATION_INVALID")
        if any(item.outcome not in {"blocked", "fail", "pass", "unavailable"} for item in observations):
            return self._blocked("QUALIFICATION_OUTCOME_INVALID")

        checks: list[dict[str, object]] = []
        result_blockers: set[str] = set()
        for item in sorted(observations, key=lambda value: value.check_id):
            evidence_digest = self._observation_digest(item.observation)
            if evidence_digest is None:
                return self._blocked("PROHIBITED_QUALIFICATION_MATERIAL")
            if item.outcome == "pass" and item.blockers:
                return self._blocked("QUALIFICATION_CHECK_INVALID")
            if item.outcome != "pass" and not item.blockers:
                return self._blocked("QUALIFICATION_CHECK_INVALID")
            result_blockers.update(item.blockers)
            checks.append(
                {
                    "check_id": item.check_id,
                    "outcome": item.outcome,
                    "verification": item.verification,
                    "evidence_digest": evidence_digest,
                    "blockers": list(sorted(set(item.blockers))),
                }
            )

        verdict = "failed" if result_blockers else "qualified"
        evidence: dict[str, Any] = {
            "contract_version": 1,
            "document_kind": "qualification-evidence",
            "environment": request.environment,
            "source_authority": request.source_authority,
            "source_revision": request.source_revision,
            "profile_digest": request.profile_digest,
            "specification_digest": request.specification_digest,
            "deployment_progress_digest": request.deployment_progress_digest,
            "registration_generation_digest": request.registration_generation_digest,
            "component_revisions": [
                {"name": item.name, "digest": item.digest}
                for item in sorted(request.component_revisions)
            ],
            "fixture_revisions": [
                self._fixture_value(item)
                for item in sorted(request.fixture_revisions)
            ],
            "checks": checks,
            "limitations": ["DISTRIBUTED_REPLAY_PREVENTION_UNAVAILABLE"],
            "verdict": verdict,
        }
        if validate_lifecycle_document(evidence, "qualification-evidence"):
            return self._blocked("QUALIFICATION_EVIDENCE_INVALID")
        outcome = (
            "candidate-qualified"
            if verdict == "qualified" and request.source_authority == "candidate"
            else verdict
        )
        return QualificationResult(
            outcome=outcome,
            evidence=evidence,
            evidence_digest=lifecycle_digest(
                evidence,
                "qualification-evidence",
            ),
            blockers=tuple(sorted(result_blockers)),
        )

    def qualify_current(self, environment: str) -> QualificationResult:
        """Discover current revision bindings, then re-read them during evaluation."""

        try:
            current = self._state_reader.read_current(environment)
        except Exception:
            return self._blocked("QUALIFICATION_READBACK_FAILED")
        request = QualificationRequest(
            environment=environment,
            source_revision=current.source_revision,
            profile_digest=current.profile_digest,
            specification_digest=current.specification_digest,
            deployment_progress_digest=current.deployment_progress_digest,
            registration_generation_digest=(
                current.registration_generation_digest
            ),
            component_revisions=current.component_revisions,
            fixture_revisions=current.fixture_revisions,
            source_authority=current.source_authority,
        )
        return self.qualify(request)


__all__ = (
    "QUALIFICATION_CHECK_CAPABILITIES",
    "ComponentRevision",
    "FixtureQualificationPolicy",
    "FixtureRevision",
    "QualificationCheckObservation",
    "QualificationEvaluator",
    "QualificationFailureInjection",
    "QualificationLifecycle",
    "QualificationProbe",
    "QualificationProbeOutcome",
    "QualificationProbeRequest",
    "QualificationReadback",
    "QualificationRequest",
    "QualificationResult",
    "QualificationStateReader",
    "QualificationSuiteEvaluator",
    "QualificationVerificationResult",
    "accepted_deployment_qualification_status",
    "accepted_qualification_status",
)
