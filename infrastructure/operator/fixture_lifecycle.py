"""Deep Fixture Application deployment lifecycle behind injected commands."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Protocol

from contracts.lifecycle import (
    validate_lifecycle_document,
    validate_versioned_lifecycle_document,
)
from infrastructure.operator._interfaces import OperatorInterrupted, OperatorTerminal


_REVISION = re.compile(r"^[0-9a-f]{40}$")
_IMAGE_REFERENCE = re.compile(
    r"^[a-z][a-z0-9-]{1,61}[a-z0-9]-docker\.pkg\.dev/"
    r"[a-z][a-z0-9-]{4,28}[a-z0-9]/"
    r"[a-z][a-z0-9_-]{0,126}/"
    r"[a-z][a-z0-9._-]{0,126}@sha256:[0-9a-f]{64}$"
)


@dataclass(frozen=True, slots=True)
class FixtureDefinition:
    """Stable fixture policy and attachment shape independent of handoff version.

    Each closed profile fixes application identity, admission, route, identity
    delivery, catalogue visibility, and attachment identifiers. A caller may
    select only the handoff version and the public profile's allowed identity
    delivery; it cannot redefine qualification-fixture policy.
    """

    application_id: str
    access_mode: str
    route_intent: str
    identity_deliveries: tuple[str, ...]
    catalogue_visibility: str
    root_attachment_id: str = "primary"
    additional_attachment_ids: tuple[str, ...] = ()


_FIXTURES = (
    FixtureDefinition(
        "fixture-public",
        "public",
        "/fixture-public",
        ("none", "optional"),
        "listed",
    ),
    FixtureDefinition(
        "fixture-authenticated",
        "authenticated",
        "/fixture-authenticated",
        ("required",),
        "unlisted",
    ),
    FixtureDefinition(
        "fixture-restricted",
        "restricted",
        "/fixture-restricted",
        ("required",),
        "listed",
    ),
    FixtureDefinition(
        "fixture-multi-attachment",
        "authenticated",
        "/fixture-multi-attachment",
        ("required",),
        "unlisted",
        root_attachment_id="web",
        additional_attachment_ids=("api",),
    ),
)
_FIXTURE_BY_ID = {item.application_id: item for item in _FIXTURES}


@dataclass(frozen=True, slots=True)
class FixtureRuntimeTarget:
    """One closed attachment service in the dedicated fixture project."""

    application_id: str
    attachment_id: str
    service_name: str
    allowed_environments: tuple[str, ...]


def fixture_runtime_targets() -> tuple[FixtureRuntimeTarget, ...]:
    """Return every fixture service, including both services of the multi-attachment fixture."""

    targets = []
    for fixture in _FIXTURES:
        multiple = bool(fixture.additional_attachment_ids)
        for attachment in (fixture.root_attachment_id, *fixture.additional_attachment_ids):
            targets.append(FixtureRuntimeTarget(
                application_id=fixture.application_id,
                attachment_id=attachment,
                service_name=f"{fixture.application_id}-{attachment}" if multiple else fixture.application_id,
                allowed_environments=("staging", "qualification") if multiple else ("qualification",),
            ))
    return tuple(targets)


@dataclass(frozen=True, slots=True)
class FixtureDeployRequest:
    """Exact fixture deployment request including the reviewed catalogue choice."""

    environment: str
    application_id: str
    fixture_source_revision: str
    expected_platform_source_revision: str
    expected_platform_generation: int
    catalogue_visibility: str
    source_authority: str = "accepted"
    integration_bundle: dict[str, Any] | None = None
    integration_bundle_path: str | None = None


@dataclass(frozen=True, slots=True)
class FixtureImageRequest:
    """Immutable fixture-image publication request for one source revision."""

    environment: str
    source_revision: str


@dataclass(frozen=True, slots=True)
class FixtureImageReadback:
    """Provider-read immutable fixture image reference and source binding."""

    reference: str
    source_revision: str


@dataclass(frozen=True, slots=True)
class FixtureApplicationDeployRequest:
    """Exact application-owned input for one fixture deployment."""

    environment: str
    application_id: str
    access_mode: str
    catalogue_visibility: str
    source_revision: str
    image: FixtureImageReadback
    integration_bundle: dict[str, Any]
    source_authority: str = "accepted"


@dataclass(frozen=True, slots=True)
class FixtureApplicationDeployment:
    """Application-owned handoff request read back from one fixture deployment."""

    application_id: str
    image_reference: str
    handoff_request: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FixtureDeployResult:
    """Least-data fixture deployment and request-publication result."""

    outcome: str
    application_id: str
    image_reference: str | None
    handoff_request_digest: str | None
    handoff_request_path: str | None
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FixtureDeploymentRecord:
    """Canonical request publication returned by the application deployment adapter."""

    deployment: FixtureApplicationDeployment
    handoff_request_digest: str
    handoff_request_path: str


@dataclass(frozen=True, slots=True)
class FixtureAttachmentStatus:
    """Read-only provider posture for one fixture attachment target."""

    attachment_id: str
    target_exists: bool
    target_ready: bool


@dataclass(frozen=True, slots=True)
class FixtureApplicationStatus:
    """Registration policy, provider posture, and route readiness for one fixture."""

    application_id: str
    lifecycle: str
    catalogue_visibility: str
    target_exists: bool
    target_ready: bool
    route_ready: bool
    attachments: tuple[FixtureAttachmentStatus, ...] = ()


@dataclass(frozen=True, slots=True)
class FixtureStatusResult:
    """Read-only status result for all or one selected qualification fixture."""

    outcome: str
    registration_generation: int | None
    registration_generation_digest: str | None
    applications: tuple[FixtureApplicationStatus, ...]
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FixtureDestroyRequest:
    """Exact detached-fixture destruction authority and revision bindings."""

    environment: str
    application_id: str
    operator_source_revision: str
    fixture_source_revision: str
    expected_platform_source_revision: str
    expected_platform_generation: int
    expected_registration_generation_digest: str


@dataclass(frozen=True, slots=True)
class FixtureDestroyReadback:
    """Least-data terminal destruction result bound to registration readback."""

    outcome: str
    application_id: str
    registration_generation: int | None
    registration_generation_digest: str | None
    blockers: tuple[str, ...] = ()


FixtureDestroyResult = FixtureDestroyReadback


class FixtureCommandError(RuntimeError):
    """One safe blocker returned by a Fixture Application command boundary."""


class FixtureCommands(Protocol):
    """Closed side-effect boundary consumed by the fixture lifecycle core."""

    def build_image(self, request: FixtureImageRequest) -> FixtureImageReadback:
        """Publish and read back the immutable fixture image."""

        ...

    def deploy_application(
        self,
        request: FixtureApplicationDeployRequest,
    ) -> FixtureApplicationDeployment:
        """Reconcile one fixture state root and return its generic handoff request."""

        ...

    def record_deployment(
        self,
        deployment: FixtureApplicationDeployment,
    ) -> FixtureDeploymentRecord:
        """Publish and reread the fixture's generic application handoff request."""

        ...

    def status(
        self,
        environment: str,
        application_id: str | None = None,
    ) -> FixtureStatusResult:
        """Reconcile registration and provider posture without mutation."""

        ...

    def destroy_application(
        self,
        request: FixtureDestroyRequest,
    ) -> FixtureDestroyReadback:
        """Destroy one detached fixture state root and prove all targets absent."""

        ...


class FixtureSuiteLifecycle:
    """Operate one selected fixture while preserving suite-wide qualification."""

    def __init__(
        self,
        commands: FixtureCommands,
        terminal: OperatorTerminal | None = None,
    ) -> None:
        """Bind the deep fixture lifecycle to injected commands and output."""

        self._commands = commands
        self._terminal = terminal

    def _announce_stage(self, index: int, total: int, title: str) -> None:
        """Write one bounded progress message when a terminal is available."""

        if self._terminal is not None:
            self._terminal.write(f"▸ Stage {index}/{total} · {title}")

    @staticmethod
    def _deploy_blocked(
        request: FixtureDeployRequest,
        *blockers: str,
    ) -> FixtureDeployResult:
        """Return a deduplicated least-data blocked deployment result."""

        return FixtureDeployResult(
            outcome="blocked",
            application_id=request.application_id,
            image_reference=None,
            handoff_request_digest=None,
            handoff_request_path=None,
            blockers=tuple(sorted(set(blockers))),
        )

    @staticmethod
    def _definition(
        request: FixtureDeployRequest,
    ) -> tuple[FixtureDefinition | None, str | None]:
        """Return the selected closed profile or one stable request blocker.

        Validation covers staging availability, revisions, generation, source
        authority, and exact catalogue visibility. It performs no side effect.
        """

        if request.environment != "staging":
            return None, "FIXTURE_ENVIRONMENT_UNAVAILABLE"
        definition = _FIXTURE_BY_ID.get(request.application_id)
        if (
            definition is None
            or _REVISION.fullmatch(request.fixture_source_revision) is None
            or _REVISION.fullmatch(request.expected_platform_source_revision) is None
            or request.expected_platform_generation < 1
            or request.catalogue_visibility not in {"listed", "unlisted"}
            or request.source_authority not in {"accepted", "candidate"}
        ):
            return None, "FIXTURE_REQUEST_INVALID"
        if request.catalogue_visibility != definition.catalogue_visibility:
            return None, "FIXTURE_CATALOGUE_VISIBILITY_MISMATCH"
        return definition, None

    @staticmethod
    def _bundle_matches(
        bundle: dict[str, Any],
        definition: FixtureDefinition,
        request: FixtureDeployRequest,
    ) -> bool:
        """Require a compatible handoff version plus exact fixture/source bindings.

        Root-only fixtures retain the readable V2 compatibility path and accept V3.
        A fixture declaring additional attachments requires V3. Every V3 bundle must
        carry the complete root-plus-optionals attachment policy.
        """

        attachment_contract = bundle.get("attachment_contract")
        version = bundle.get("contract_version")
        version_matches = version == 3 or (
            version == 2 and not definition.additional_attachment_ids
        )
        v3_policy_matches = version != 3 or (
            isinstance(attachment_contract, dict)
            and attachment_contract.get("root_attachment_required") is True
            and attachment_contract.get("maximum_additional_attachments") == 15
        )
        return (
            version_matches
            and not validate_versioned_lifecycle_document(
                bundle,
                "platform-integration-bundle",
            )
            and bundle.get("environment") == request.environment
            and bundle.get("application_id") == definition.application_id
            and bundle.get("access_mode") == definition.access_mode
            and bundle.get("identity_delivery") in definition.identity_deliveries
            and bundle.get("route_intent") == definition.route_intent
            and bundle.get("platform_source_revision")
            == request.expected_platform_source_revision
            and bundle.get("platform_source_authority")
            == request.source_authority
            and bundle.get("generation") == request.expected_platform_generation
            and v3_policy_matches
        )

    @staticmethod
    def _deployment_matches(
        deployment: FixtureApplicationDeployment,
        definition: FixtureDefinition,
        image: FixtureImageReadback,
        request: FixtureDeployRequest,
    ) -> tuple[bool, str]:
        """Validate the deployed request shape and immutable image/source binding."""

        handoff = deployment.handoff_request
        if validate_lifecycle_document(handoff, "application-handoff-request"):
            return False, "APPLICATION_HANDOFF_REQUEST_INVALID"
        root = handoff.get("root_attachment")
        additional = handoff.get("additional_attachments", [])
        additional_ids = (
            tuple(
                item.get("attachment_id")
                for item in additional
                if isinstance(item, dict)
            )
            if isinstance(additional, list)
            else ()
        )
        if (
            deployment.application_id != definition.application_id
            or deployment.image_reference != image.reference
            or handoff.get("environment") != request.environment
            or handoff.get("application_id") != definition.application_id
            or handoff.get("application_source_revision")
            != request.fixture_source_revision
            or handoff.get("catalogue_visibility")
            != definition.catalogue_visibility
            or not isinstance(root, dict)
            or root.get("attachment_id") != definition.root_attachment_id
            or additional_ids != definition.additional_attachment_ids
        ):
            return False, "FIXTURE_DEPLOYMENT_READBACK_MISMATCH"
        return True, ""

    def deploy(self, request: FixtureDeployRequest) -> FixtureDeployResult:
        """Deploy one closed fixture and publish only its generic handoff request.

        The request and integration bundle must match the selected profile before
        image publication or Application State execution. The injected commands then
        publish/read an immutable image, optionally review its retention, reconcile one fixture state root, and store
        the exact Application Handoff Request. Success returns its private path and
        digest without compiling or registering it; validation, provider, image,
        deployment, and readback failures return stable least-data blockers.
        """

        definition, blocker = self._definition(request)
        if definition is None:
            return self._deploy_blocked(
                request,
                blocker or "FIXTURE_REQUEST_INVALID",
            )
        bundle = request.integration_bundle
        if bundle is None:
            return self._deploy_blocked(request, "INTEGRATION_BUNDLE_REQUIRED")
        if not self._bundle_matches(bundle, definition, request):
            return self._deploy_blocked(request, "INTEGRATION_BUNDLE_MISMATCH")
        try:
            self._announce_stage(1, 2, "Build the Fixture Application Image")
            image = self._commands.build_image(
                FixtureImageRequest(request.environment, request.fixture_source_revision)
            )
            if _IMAGE_REFERENCE.fullmatch(image.reference) is None:
                return self._deploy_blocked(request, "FIXTURE_IMAGE_NOT_IMMUTABLE")
            if image.source_revision != request.fixture_source_revision:
                return self._deploy_blocked(request, "FIXTURE_IMAGE_SOURCE_MISMATCH")
            self._announce_stage(2, 2, "Deploy the Fixture Application")
            deployment = self._commands.deploy_application(
                FixtureApplicationDeployRequest(
                    environment=request.environment,
                    application_id=definition.application_id,
                    access_mode=definition.access_mode,
                    catalogue_visibility=definition.catalogue_visibility,
                    source_revision=request.fixture_source_revision,
                    image=image,
                    integration_bundle=bundle,
                    source_authority=request.source_authority,
                )
            )
            matched, deployment_blocker = self._deployment_matches(
                deployment,
                definition,
                image,
                request,
            )
            if not matched:
                return self._deploy_blocked(request, deployment_blocker)
            record = self._commands.record_deployment(deployment)
            if record.deployment != deployment:
                return self._deploy_blocked(
                    request,
                    "FIXTURE_DEPLOYMENT_READBACK_MISMATCH",
                )
        except OperatorInterrupted:
            return FixtureDeployResult("interrupted", request.application_id, None, None, None)
        except FixtureCommandError as error:
            return self._deploy_blocked(
                request,
                str(error) or "FIXTURE_COMMAND_FAILED",
            )
        except ValueError:
            return self._deploy_blocked(request, "FIXTURE_DEPLOYMENT_INVALID")
        return FixtureDeployResult(
            "deployed",
            request.application_id,
            image.reference,
            record.handoff_request_digest,
            record.handoff_request_path,
        )

    def status(
        self,
        environment: str,
        application_id: str | None = None,
    ) -> FixtureStatusResult:
        """Read one selected fixture or the complete qualification suite."""

        if environment != "staging":
            return FixtureStatusResult(
                "blocked",
                None,
                None,
                (),
                ("FIXTURE_ENVIRONMENT_UNAVAILABLE",),
            )
        if application_id is not None and application_id not in _FIXTURE_BY_ID:
            return FixtureStatusResult(
                "blocked",
                None,
                None,
                (),
                ("FIXTURE_REQUEST_INVALID",),
            )
        try:
            return self._commands.status(environment, application_id)
        except FixtureCommandError as error:
            return FixtureStatusResult(
                "blocked",
                None,
                None,
                (),
                (str(error) or "FIXTURE_STATUS_FAILED",),
            )

    def destroy(self, request: FixtureDestroyRequest) -> FixtureDestroyResult:
        """Destroy one already detached fixture Application State lineage."""

        if (
            request.environment != "staging"
            or request.application_id
            not in _FIXTURE_BY_ID
            or _REVISION.fullmatch(request.operator_source_revision) is None
            or _REVISION.fullmatch(request.fixture_source_revision) is None
            or _REVISION.fullmatch(request.expected_platform_source_revision) is None
            or request.expected_platform_generation < 1
            or re.fullmatch(
                r"sha256:[0-9a-f]{64}",
                request.expected_registration_generation_digest,
            )
            is None
        ):
            return FixtureDestroyResult(
                "blocked",
                request.application_id,
                None,
                None,
                ("FIXTURE_DESTROY_REQUEST_INVALID",),
            )
        try:
            return self._commands.destroy_application(request)
        except FixtureCommandError as error:
            return FixtureDestroyResult(
                "blocked",
                request.application_id,
                None,
                None,
                (str(error) or "FIXTURE_DESTROY_FAILED",),
            )


__all__ = (
    "FixtureApplicationDeployRequest",
    "FixtureApplicationDeployment",
    "FixtureApplicationStatus",
    "FixtureAttachmentStatus",
    "FixtureCommandError",
    "FixtureCommands",
    "FixtureDefinition",
    "FixtureDeployRequest",
    "FixtureDeployResult",
    "FixtureDeploymentRecord",
    "FixtureDestroyReadback",
    "FixtureDestroyRequest",
    "FixtureDestroyResult",
    "FixtureImageReadback",
    "FixtureImageRequest",
    "FixtureSuiteLifecycle",
    "FixtureStatusResult",
)
