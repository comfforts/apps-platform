"""Concrete fixture image, Terraform deployment, request, status, and destroy seams."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Protocol

from contracts.lifecycle import (
    validate_lifecycle_document,
    versioned_lifecycle_digest,
)
from infrastructure.operator._interfaces import StageContext, StageExecution
from infrastructure.operator._interfaces import GitAdapter
from infrastructure.operator._interfaces import OperatorInterrupted, OperatorTerminal
from infrastructure.operator.deployment_provider import DeploymentProviderError
from infrastructure.operator.fixture_lifecycle import (
    FixtureApplicationDeployment,
    FixtureApplicationStatus,
    FixtureApplicationDeployRequest,
    FixtureAttachmentStatus,
    FixtureCommandError,
    FixtureDeploymentRecord,
    FixtureDeployRequest,
    FixtureImageReadback,
    FixtureImageRequest,
    FixtureDestroyReadback,
    FixtureDestroyRequest,
    FixtureStatusResult,
)
from infrastructure.operator.integration import (
    ApplicationIntegrationLifecycle,
    IntegrationBundleRequest,
    PlatformIntegrationReader,
)
from infrastructure.operator.source_authority import (
    source_authority_blockers,
    validate_source_authority,
)
from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
from infrastructure.operator.local_application_handoff import (
    LocalApplicationHandoffStore,
)
from infrastructure.operator.local_integration import PlatformIntegrationReadbackError


class FixtureImageProvider(Protocol):
    def publish_fixture_image(self, source_revision: str) -> str:
        """Publish the fixture image for one exact source revision."""

        ...

    def read_fixture_image(self, source_revision: str) -> str | None:
        """Read the immutable image reference bound to one source revision."""

        ...


class FixtureTerraformExecutor(Protocol):
    def execute(self, context: StageContext) -> StageExecution:
        """Execute one reviewed fixture state-root stage and return closed outputs."""

        ...


def _canonical(value: object) -> str:
    """Serialize one private stage input deterministically for digest binding."""

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _digest(value: object) -> str:
    """Return the canonical SHA-256 binding for one private stage input."""

    return "sha256:" + hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _status(
    integration: ApplicationIntegrationLifecycle,
    environment: str,
    application_id: str | None = None,
    route_readiness: Callable[[str], bool] | None = None,
) -> FixtureStatusResult:
    """Reconcile one fixture or the ordered four-application suite without mutation."""

    application_ids = (
        (application_id,)
        if application_id is not None
        else (
            "fixture-public",
            "fixture-authenticated",
            "fixture-restricted",
            "fixture-multi-attachment",
        )
    )
    readback = integration.status_applications(
        environment,
        application_ids,
    )
    return FixtureStatusResult(
        outcome=readback.outcome,
        registration_generation=readback.generation,
        registration_generation_digest=readback.generation_digest,
        applications=tuple(
            FixtureApplicationStatus(
                item.application_id,
                item.lifecycle,
                item.catalogue_visibility,
                item.target_exists,
                item.target_ready,
                (
                    item.lifecycle == "active"
                    and item.target_exists
                    and item.target_ready
                    and route_readiness is not None
                    and route_readiness(item.application_id)
                ),
                tuple(
                    FixtureAttachmentStatus(
                        attachment.attachment_id,
                        attachment.target_exists,
                        attachment.target_ready,
                    )
                    for attachment in item.attachments
                ),
            )
            for item in readback.applications
        ),
        blockers=readback.blockers,
    )


class LocalFixtureLifecycleCommands:
    """Provide one shallow fixture lifecycle over reviewed deep modules."""

    def __init__(
        self,
        integration: ApplicationIntegrationLifecycle,
        image_provider: FixtureImageProvider,
        terraform_executor: FixtureTerraformExecutor,
        handoffs: LocalApplicationHandoffs | None = None,
        terminal: OperatorTerminal | None = None,
        handoff_store: LocalApplicationHandoffStore | None = None,
        retention_review: Callable[[FixtureApplicationDeployRequest, str], None] | None = None,
    ) -> None:
        """Bind fixture image, Terraform, revision, terminal, and request-store seams."""

        self._integration = integration
        self._image_provider = image_provider
        self._terraform_executor = terraform_executor
        self._handoffs = handoffs
        self._terminal = terminal
        self._handoff_store = handoff_store
        self._retention_review = retention_review

    def build_image(self, request: FixtureImageRequest) -> FixtureImageReadback:
        """Publish one immutable fixture image and require exact provider readback."""

        try:
            reference = self._image_provider.publish_fixture_image(
                request.source_revision
            )
            observed = self._image_provider.read_fixture_image(request.source_revision)
        except DeploymentProviderError as error:
            if self._terminal is not None and error.diagnostic:
                self._terminal.write(
                    "FIXTURE IMAGE BUILD ERROR\n"
                    + json.dumps(
                        {"blocker": str(error), **error.diagnostic},
                        indent=2,
                        sort_keys=True,
                    )
                )
                if "diagnostic_path" in error.diagnostic:
                    self._terminal.write(
                        "Private command diagnostics may contain sensitive provider "
                        "data. Inspect locally; do not commit or share them unredacted."
                    )
            raise FixtureCommandError(str(error) or "FIXTURE_IMAGE_FAILED") from error
        if observed != reference:
            raise FixtureCommandError("FIXTURE_IMAGE_READBACK_MISMATCH")
        return FixtureImageReadback(reference, request.source_revision)

    @staticmethod
    def _stage(request: FixtureApplicationDeployRequest) -> StageContext:
        """Build one exact Terraform stage for the fixture's single state root."""

        specification_digest = _digest(
            {
                "application_id": request.application_id,
                "environment": request.environment,
                "fixture_source_revision": request.source_revision,
                "image_reference": request.image.reference,
                "integration_bundle": request.integration_bundle,
                "catalogue_visibility": request.catalogue_visibility,
            }
        )
        return StageContext(
            environment=request.environment,
            source_revision=request.source_revision,
            specification_digest=specification_digest,
            stage={
                "stage_id": request.application_id,
                "actions": ["create", "read", "update"],
                "resource_types": [
                    "google_service_account",
                    "google_cloud_run_v2_service",
                    "google_cloud_run_v2_service_iam_member",
                ],
                "consumes": [
                    "fixture-image-reference",
                    "platform-integration-bundle",
                ],
                "produces": [
                    (
                        "attachment-references"
                        if request.application_id == "fixture-multi-attachment"
                        else "attachment-reference"
                    )
                ],
                "manual_checkpoint": "none",
                "readback": "provider-verified",
            },
            inputs=(
                ("fixture-image-reference", request.image.reference),
                (
                    "platform-integration-bundle",
                    _canonical(request.integration_bundle),
                ),
            ),
        )

    def deploy_application(
        self,
        request: FixtureApplicationDeployRequest,
    ) -> FixtureApplicationDeployment:
        """Review the verified image before planning, then deploy and construct its handoff request."""

        stage = self._stage(request)
        if self._retention_review is not None:
            self._retention_review(request, stage.specification_digest)
        execution = self._terraform_executor.execute(stage)
        if execution.outcome != "succeeded":
            raise FixtureCommandError(
                execution.blockers[0] if execution.blockers else "FIXTURE_DEPLOY_FAILED"
            )
        expected_output = (
            "attachment-references"
            if request.application_id == "fixture-multi-attachment"
            else "attachment-reference"
        )
        if tuple(name for name, _ in execution.outputs) != (expected_output,):
            raise FixtureCommandError("FIXTURE_READBACK_MISSING")
        try:
            output = json.loads(execution.outputs[0][1])
            if not isinstance(output, dict):
                raise TypeError

            multi_attachment = request.application_id == "fixture-multi-attachment"
            if multi_attachment:
                if set(output) != {"api", "web"} or any(
                    not isinstance(output[name], dict) for name in ("api", "web")
                ):
                    raise TypeError
                root_reference = output["web"]
            else:
                root_reference = output
            handoff_request: dict[str, Any] = {
                "contract_version": 1,
                "document_kind": "application-handoff-request",
                "environment": request.environment,
                "application_id": request.application_id,
                "attachment_revision": self._attachment_revision(
                    request.integration_bundle,
                    request.source_revision,
                ),
                "catalogue_visibility": request.catalogue_visibility,
                "catalogue_title": {
                    "fixture-public": "Public fixture",
                    "fixture-authenticated": "Authenticated fixture",
                    "fixture-multi-attachment": "Multi-Attachment Fixture",
                    "fixture-restricted": "Restricted fixture",
                }[request.application_id],
                "catalogue_summary": (
                    "Synthetic authenticated multi-attachment fixture"
                    if multi_attachment
                    else "Synthetic App Platform qualification application"
                ),
                "application_source_revision": request.source_revision,
                "root_attachment": {
                    "attachment_id": "web" if multi_attachment else "primary",
                    "resource_reference": root_reference["resource_reference"],
                    "mount_path": "/",
                    "forwarding_mode": "strip_application_prefix",
                },
            }
            if multi_attachment:
                handoff_request["additional_attachments"] = [
                    {
                        "attachment_id": "api",
                        "resource_reference": output["api"]["resource_reference"],
                        "mount_path": "/api",
                        "forwarding_mode": "strip_attachment_mount",
                    }
                ]
        except (IndexError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise FixtureCommandError("FIXTURE_READBACK_INVALID") from error
        if validate_lifecycle_document(
            handoff_request,
            "application-handoff-request",
        ):
            raise FixtureCommandError("APPLICATION_HANDOFF_REQUEST_INVALID")
        return FixtureApplicationDeployment(
            request.application_id,
            request.image.reference,
            handoff_request,
        )

    def record_deployment(
        self,
        deployment: FixtureApplicationDeployment,
    ) -> FixtureDeploymentRecord:
        """Publish one generic request and return exact canonical readback paths."""

        if self._handoff_store is None:
            raise FixtureCommandError("APPLICATION_HANDOFF_REQUEST_STORE_UNAVAILABLE")
        try:
            published = self._handoff_store.publish_request(
                deployment.handoff_request
            )
        except (FileExistsError, OSError, ValueError) as error:
            raise FixtureCommandError(
                "APPLICATION_HANDOFF_REQUEST_PUBLICATION_FAILED"
            ) from error
        if published.request_digest is None or published.request_path is None:
            raise FixtureCommandError("APPLICATION_HANDOFF_REQUEST_READBACK_FAILED")
        return FixtureDeploymentRecord(
            deployment,
            published.request_digest,
            published.request_path,
        )

    def _attachment_revision(
        self,
        bundle: dict[str, Any],
        source_revision: str,
    ) -> int:
        """Reuse an unchanged accepted revision or allocate its next monotonic value."""

        if self._handoffs is None:
            return 1
        application_id = str(bundle["application_id"])
        generation = int(bundle["generation"])
        try:
            previous = self._handoffs.latest_for_application(
                str(bundle["environment"]),
                application_id,
                generation,
            )
        except ValueError as error:
            raise FixtureCommandError("APPLICATION_HANDOFF_READBACK_FAILED") from error
        if previous is None:
            return 1
        if (
            previous.application_source_revision == source_revision
            and previous.integration_bundle_digest
            == versioned_lifecycle_digest(bundle, "platform-integration-bundle")
        ):
            return previous.attachment_revision
        return previous.attachment_revision + 1

    def status(
        self,
        environment: str,
        application_id: str | None = None,
    ) -> FixtureStatusResult:
        """Read one selected fixture or the complete four-application fixture suite."""

        return _status(self._integration, environment, application_id)

    def destroy_application(
        self,
        request: FixtureDestroyRequest,
    ) -> FixtureDestroyReadback:
        """Destroy one detached fixture state root through confirmed Terraform stages.

        The active registration must match the requested generation, remain suspended,
        and still reference the target. After exact typed confirmation, the method
        rereads that posture, generates a V3 integration bundle for the selected closed
        fixture profile, reads the immutable fixture image, unlocks destruction, deletes
        only that fixture's Application State, and verifies the target is absent while
        the route stays suspended. Interruption or declined confirmation returns a
        non-mutating readback; stale state, bundle/image failures, Terraform failures,
        and final readback mismatches raise :class:`FixtureCommandError`.
        """

        if self._terminal is None:
            raise FixtureCommandError("FIXTURE_DESTRUCTION_TERMINAL_UNAVAILABLE")
        detached = self._integration.status_applications(
            request.environment,
            (request.application_id,),
        )
        if (
            detached.outcome != "read"
            or detached.generation is None
            or detached.generation_digest is None
            or detached.generation != request.expected_platform_generation
            or detached.generation_digest
            != request.expected_registration_generation_digest
            or len(detached.applications) != 1
            or detached.applications[0].application_id != request.application_id
            or detached.applications[0].lifecycle != "suspended"
            or not detached.applications[0].target_exists
        ):
            raise FixtureCommandError("FIXTURE_ROUTE_MUST_BE_DETACHED")

        expected = (
            f"DESTROY {request.environment} FIXTURE {request.application_id} "
            "APPLICATION STATE"
        )
        try:
            confirmed = self._terminal.confirm_exact(
                f"Type {expected!r} to destroy only this Fixture Application State: ",
                expected,
            )
        except OperatorInterrupted:
            return FixtureDestroyReadback(
                "interrupted",
                request.application_id,
                detached.generation,
                detached.generation_digest,
                ("FIXTURE_DESTRUCTION_INTERRUPTED",),
            )
        if not confirmed:
            return FixtureDestroyReadback(
                "cancelled",
                request.application_id,
                detached.generation,
                detached.generation_digest,
                ("FIXTURE_DESTRUCTION_NOT_CONFIRMED",),
            )

        reread = self._integration.status_applications(
            request.environment,
            (request.application_id,),
        )
        if (
            reread.outcome != "read"
            or reread.generation != detached.generation
            or reread.generation_digest != detached.generation_digest
            or len(reread.applications) != 1
            or reread.applications[0].application_id != request.application_id
            or reread.applications[0].lifecycle != "suspended"
            or not reread.applications[0].target_exists
        ):
            raise FixtureCommandError("FIXTURE_DESTRUCTION_REREAD_MISMATCH")

        definition = {
            "fixture-public": ("public", "none", "/fixture-public"),
            "fixture-authenticated": (
                "authenticated",
                "required",
                "/fixture-authenticated",
            ),
            "fixture-multi-attachment": (
                "authenticated",
                "required",
                "/fixture-multi-attachment",
            ),
            "fixture-restricted": (
                "restricted",
                "required",
                "/fixture-restricted",
            ),
        }[request.application_id]
        bundle_result = self._integration.outputs(
            IntegrationBundleRequest(
                environment=request.environment,
                application_id=request.application_id,
                access_mode=definition[0],
                identity_delivery=definition[1],
                route_intent=definition[2],
                expected_platform_source_revision=(
                    request.expected_platform_source_revision
                ),
                expected_generation=detached.generation,
                handoff_version=3,
            )
        )
        if bundle_result.outcome != "generated" or bundle_result.bundle is None:
            raise FixtureCommandError("FIXTURE_DESTROY_BUNDLE_FAILED")
        try:
            image_reference = self._image_provider.read_fixture_image(
                request.fixture_source_revision
            )
        except DeploymentProviderError as error:
            raise FixtureCommandError("FIXTURE_IMAGE_READBACK_FAILED") from error
        if image_reference is None:
            raise FixtureCommandError("FIXTURE_IMAGE_READBACK_MISSING")
        application_request = FixtureApplicationDeployRequest(
            environment=request.environment,
            application_id=request.application_id,
            access_mode=definition[0],
            catalogue_visibility=detached.applications[0].catalogue_visibility,
            source_revision=request.operator_source_revision,
            image=FixtureImageReadback(
                image_reference,
                request.fixture_source_revision,
            ),
            integration_bundle=bundle_result.bundle,
        )
        base = self._stage(application_request)
        unlock = StageContext(
            environment=base.environment,
            source_revision=base.source_revision,
            specification_digest=base.specification_digest,
            stage={
                **base.stage,
                "actions": ["read", "update"],
                "destruction_enabled": True,
            },
            inputs=base.inputs,
        )
        unlocked = self._terraform_executor.execute(unlock)
        if unlocked.outcome != "succeeded":
            raise FixtureCommandError(
                unlocked.blockers[0]
                if unlocked.blockers
                else "FIXTURE_DESTRUCTION_UNLOCK_FAILED"
            )
        destroy = StageContext(
            environment=base.environment,
            source_revision=base.source_revision,
            specification_digest=base.specification_digest,
            stage={
                **base.stage,
                "actions": ["delete", "read"],
                "destruction_enabled": True,
                "produces": ["fixture-destroyed"],
            },
            inputs=base.inputs,
        )
        destroyed = self._terraform_executor.execute(destroy)
        if (
            destroyed.outcome != "succeeded"
            or destroyed.outputs
            != (("fixture-destroyed", request.application_id),)
        ):
            raise FixtureCommandError(
                destroyed.blockers[0]
                if destroyed.blockers
                else "FIXTURE_DESTRUCTION_FAILED"
            )
        final = self._integration.status_applications(
            request.environment,
            (request.application_id,),
        )
        if (
            final.outcome != "read"
            or len(final.applications) != 1
            or final.applications[0].lifecycle != "suspended"
            or final.applications[0].target_exists
        ):
            raise FixtureCommandError("FIXTURE_DESTRUCTION_FINAL_READBACK_MISMATCH")
        return FixtureDestroyReadback(
            "destroyed",
            request.application_id,
            detached.generation,
            detached.generation_digest,
        )


class LocalFixtureOperator:
    """Resolve repository and platform bindings before one fixture deployment."""

    def __init__(
        self,
        git: GitAdapter,
        platform: PlatformIntegrationReader,
        lifecycle,
        handoffs: LocalApplicationHandoffs | None = None,
        *,
        source_authority: str = "accepted",
    ) -> None:  # type: ignore[no-untyped-def]
        """Bind repository and platform readers to one fixture lifecycle."""

        self._git = git
        self._platform = platform
        self._lifecycle = lifecycle
        self._handoffs = handoffs
        self._source_authority = validate_source_authority(source_authority)

    def deploy(
        self,
        environment: str,
        application_id: str,
        catalogue_visibility: str,
        integration_bundle: dict[str, Any],
        integration_bundle_path: str,
    ):  # type: ignore[no-untyped-def]
        """Bind repository and platform readback to one explicit fixture deployment."""

        from infrastructure.operator.fixture_lifecycle import (
            FixtureDeployRequest,
            FixtureDeployResult,
        )

        try:
            source = self._git.inspect()
        except Exception:
            return FixtureDeployResult(
                "blocked",
                application_id,
                None,
                None,
                None,
                blockers=("FIXTURE_SOURCE_READBACK_FAILED",),
            )
        try:
            platform = self._platform.read_platform(environment)
        except PlatformIntegrationReadbackError as error:
            return FixtureDeployResult(
                "blocked",
                application_id,
                None,
                None,
                None,
                blockers=(error.code,),
            )
        except Exception:
            return FixtureDeployResult(
                "blocked",
                application_id,
                None,
                None,
                None,
                blockers=("PLATFORM_INTEGRATION_READBACK_FAILED",),
            )
        blockers = list(
            source_authority_blockers(
                source,
                environment,
                self._source_authority,
            )
        )
        if platform.environment != environment or platform.lifecycle_state != "deployed":
            blockers.append("PLATFORM_NOT_DEPLOYED")
        if blockers:
            return FixtureDeployResult(
                "blocked",
                application_id,
                None,
                None,
                None,
                blockers=tuple(sorted(set(blockers))),
            )
        return self._lifecycle.deploy(
            FixtureDeployRequest(
                environment=environment,
                application_id=application_id,
                fixture_source_revision=source.revision,
                expected_platform_source_revision=(
                    platform.platform_source_revision
                ),
                expected_platform_generation=platform.generation,
                catalogue_visibility=catalogue_visibility,
                source_authority=self._source_authority,
                integration_bundle=integration_bundle,
                integration_bundle_path=integration_bundle_path,
            )
        )

    def status(
        self,
        environment: str,
        application_id: str | None = None,
    ):  # type: ignore[no-untyped-def]
        """Delegate a read-only fixture reconciliation through the lifecycle core."""

        return self._lifecycle.status(environment, application_id)

    def destroy(self, environment: str, application_id: str):  # type: ignore[no-untyped-def]
        """Bind source, platform, handoff, and detached status before destruction."""

        from infrastructure.operator.fixture_lifecycle import (
            FixtureDestroyRequest,
            FixtureDestroyResult,
        )

        try:
            source = self._git.inspect()
            platform = self._platform.read_platform(environment)
            status = self._lifecycle.status(environment, application_id)
        except Exception:
            return FixtureDestroyResult(
                "blocked",
                application_id,
                None,
                None,
                ("FIXTURE_DESTRUCTION_PREFLIGHT_FAILED",),
            )
        if self._handoffs is None:
            return FixtureDestroyResult(
                "blocked",
                application_id,
                None,
                None,
                ("APPLICATION_HANDOFF_READBACK_UNAVAILABLE",),
            )
        selected = next(
            (item for item in status.applications if item.application_id == application_id),
            None,
        )
        if (
            status.outcome != "read"
            or status.registration_generation is None
            or status.registration_generation_digest is None
            or selected is None
        ):
            return FixtureDestroyResult(
                "blocked",
                application_id,
                None,
                None,
                ("FIXTURE_DESTRUCTION_STATUS_MISMATCH",),
            )
        if selected.lifecycle == "suspended" and not selected.target_exists:
            return FixtureDestroyResult(
                "destroyed",
                application_id,
                status.registration_generation,
                status.registration_generation_digest,
            )
        try:
            handoff = self._handoffs.latest_for_application(
                environment,
                application_id,
                status.registration_generation,
            )
        except ValueError:
            handoff = None
        blockers = list(
            source_authority_blockers(
                source,
                environment,
                self._source_authority,
            )
        )
        if platform.lifecycle_state != "deployed":
            blockers.append("PLATFORM_NOT_DEPLOYED")
        if handoff is None:
            blockers.append("APPLICATION_HANDOFF_READBACK_MISSING")
        if blockers:
            return FixtureDestroyResult(
                "blocked",
                application_id,
                status.registration_generation,
                status.registration_generation_digest,
                tuple(sorted(set(blockers))),
            )
        return self._lifecycle.destroy(
            FixtureDestroyRequest(
                environment,
                application_id,
                source.revision,
                handoff.application_source_revision,
                platform.platform_source_revision,
                status.registration_generation,
                status.registration_generation_digest,
            )
        )


class LocalFixtureStatusOperator:
    """Expose only the read-only registration/provider reconciliation."""

    def __init__(
        self,
        integration: ApplicationIntegrationLifecycle,
        route_readiness: Callable[[str], bool],
    ) -> None:
        """Bind registration/provider status to route-readiness observation."""

        self._integration = integration
        self._route_readiness = route_readiness

    def status(
        self,
        environment: str,
        application_id: str | None = None,
    ) -> FixtureStatusResult:
        """Return route-aware fixture status without changing provider or registration state."""

        return _status(
            self._integration,
            environment,
            application_id,
            self._route_readiness,
        )


__all__ = (
    "FixtureImageProvider",
    "FixtureTerraformExecutor",
    "LocalFixtureOperator",
    "LocalFixtureStatusOperator",
    "LocalFixtureLifecycleCommands",
)
