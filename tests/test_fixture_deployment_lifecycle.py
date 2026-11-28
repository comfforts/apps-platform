"""Focused Fixture Application handoff behavior."""

from __future__ import annotations

import json
import unittest

from infrastructure.operator._interfaces import GitSnapshot, StageExecution
from infrastructure.operator.fixture_lifecycle import (
    FixtureApplicationDeployRequest,
    FixtureApplicationDeployment,
    FixtureApplicationStatus,
    FixtureDeployRequest,
    FixtureDeploymentRecord,
    FixtureDeployResult,
    FixtureDestroyReadback,
    FixtureImageReadback,
    FixtureImageRequest,
    FixtureStatusResult,
    FixtureSuiteLifecycle,
)
from tests.environment import FIXTURES_PROJECT_ID
from infrastructure.operator.integration import PlatformIntegrationState
from infrastructure.operator.integration import (
    RegistrationAttachmentStatus,
    RegistrationApplicationStatus,
    RegistrationStatusResult,
)
from infrastructure.operator.local_fixture_lifecycle import (
    LocalFixtureLifecycleCommands,
    LocalFixtureOperator,
    LocalFixtureStatusOperator,
)


SOURCE = "a" * 40
PLATFORM_SOURCE = "b" * 40
EDGE_CALLER = (
    "serviceAccount:app-platform-edge-caller@"
    "comfforts-platform-non-prod.iam.gserviceaccount.com"
)
NETWORK = "projects/comfforts-platform-non-prod/global/networks/app-platform-shared"
SUBNET = (
    "projects/comfforts-platform-non-prod/regions/us-west1/subnetworks/"
    "app-platform-applications-us-west1"
)


def _bundle(application_id: str = "fixture-public") -> dict[str, object]:
    multi_attachment = application_id == "fixture-multi-attachment"
    identity_enabled = multi_attachment
    return {
        "contract_version": 3 if multi_attachment else 2,
        "document_kind": "platform-integration-bundle",
        "environment": "staging",
        "application_id": application_id,
        "access_mode": "authenticated" if multi_attachment else "public",
        "identity_delivery": "required" if multi_attachment else "none",
        "route_intent": f"/{application_id}",
        "generation": 2,
        "profile_digest": "sha256:" + ("1" * 64),
        "platform_source_authority": "candidate",
        "platform_source_revision": PLATFORM_SOURCE,
        "specification_digest": "sha256:" + ("2" * 64),
        "deployment_progress_digest": "sha256:" + ("3" * 64),
        "endpoints": {
            "external_origin": "https://apps-staging.comfforts.com",
            "issuer": (
                "https://apps-staging.comfforts.com/_platform"
                if identity_enabled
                else None
            ),
            "jwks_uri": (
                "https://apps-staging.comfforts.com/.well-known/jwks.json"
                if identity_enabled
                else None
            ),
            "oauth_redirect_uri": (
                "https://apps-staging.comfforts.com/_platform/auth/callback"
                if identity_enabled
                else None
            ),
        },
        "identity": {
            "oauth_client_id": (
                "1234567890-appsplatform.apps.googleusercontent.com"
                if identity_enabled
                else None
            ),
            "audience": (
                "urn:comfforts:app-platform:audience:fixture-multi-attachment"
                if identity_enabled
                else None
            ),
            "edge_caller_reference": EDGE_CALLER,
        },
        "application_project": {
            "project_id": FIXTURES_PROJECT_ID,
            "project_number": "123456789012",
        },
        "network": {
            "host_project_id": "comfforts-platform-non-prod",
            "host_project_number": "455651441682",
            "region": "us-west1",
            "network_reference": NETWORK,
            "subnetwork_reference": SUBNET,
            "egress_mode": "all-traffic",
        },
        "attachment_contract": {
            "adapter_kind": "gcp-cloud-run-v1",
            "ingress_mode": "shared_edge_only",
            **(
                {
                    "maximum_additional_attachments": 15,
                    "root_attachment_required": True,
                }
                if multi_attachment
                else {}
            ),
        },
        "qualification_status": "unqualified",
    }


def _request(
    bundle: dict[str, object] | None = None,
    application_id: str = "fixture-public",
) -> FixtureDeployRequest:
    version = 3 if application_id == "fixture-multi-attachment" else 2
    return FixtureDeployRequest(
        environment="staging",
        application_id=application_id,
        fixture_source_revision=SOURCE,
        expected_platform_source_revision=PLATFORM_SOURCE,
        expected_platform_generation=2,
        catalogue_visibility=(
            "unlisted" if application_id == "fixture-multi-attachment" else "listed"
        ),
        source_authority="candidate",
        integration_bundle=bundle,
        integration_bundle_path=(
            f"/private/platform-integration-bundle.v{version}.json"
        ),
    )


class Terminal:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def write(self, message: str) -> None:
        self.messages.append(message)


class Commands:
    def __init__(self) -> None:
        self.deployments = 0

    def build_image(self, request: FixtureImageRequest) -> FixtureImageReadback:
        return FixtureImageReadback(
            f"us-west1-docker.pkg.dev/{FIXTURES_PROJECT_ID}/"
            "app-platform-images/fixture@sha256:" + ("4" * 64),
            request.source_revision,
        )

    def deploy_application(
        self,
        request: FixtureApplicationDeployRequest,
    ) -> FixtureApplicationDeployment:
        self.deployments += 1
        multi_attachment = request.application_id == "fixture-multi-attachment"
        handoff_request = {
            "contract_version": 1,
            "document_kind": "application-handoff-request",
            "environment": "staging",
            "application_id": request.application_id,
            "attachment_revision": 1,
            "application_source_revision": request.source_revision,
            "catalogue_visibility": request.catalogue_visibility,
            "catalogue_title": (
                "Multi-Attachment Fixture" if multi_attachment else "Public fixture"
            ),
            "catalogue_summary": (
                "Synthetic authenticated multi-attachment fixture"
                if multi_attachment
                else "Synthetic App Platform qualification application"
            ),
            "root_attachment": {
                "attachment_id": "web" if multi_attachment else "primary",
                "resource_reference": (
                    "urn:comfforts:app-platform:gcp:cloud-run:123456789012:"
                    f"us-west1:{request.application_id}"
                    + ("-web" if multi_attachment else "")
                ),
                "mount_path": "/",
                "forwarding_mode": "strip_application_prefix",
            },
        }
        if multi_attachment:
            handoff_request["additional_attachments"] = [
                {
                    "attachment_id": "api",
                    "resource_reference": (
                        "urn:comfforts:app-platform:gcp:cloud-run:"
                        "123456789012:us-west1:fixture-multi-attachment-api"
                    ),
                    "mount_path": "/api",
                    "forwarding_mode": "strip_attachment_mount",
                }
            ]
        return FixtureApplicationDeployment(
            request.application_id,
            request.image.reference,
            handoff_request,
        )

    def record_deployment(
        self,
        deployment: FixtureApplicationDeployment,
    ) -> FixtureDeploymentRecord:
        return FixtureDeploymentRecord(
            deployment,
            "sha256:" + ("9" * 64),
            "/private/application-handoff-request.v1.json",
        )

    def status(
        self,
        environment: str,
        application_id: str | None = None,
    ) -> FixtureStatusResult:
        selected = application_id or "fixture-public"
        return FixtureStatusResult(
            "read",
            2,
            "sha256:" + ("5" * 64),
            (
                FixtureApplicationStatus(
                    selected,
                    "active",
                    "listed",
                    True,
                    True,
                    True,
                ),
            ),
        )

    def destroy_application(self, request):  # type: ignore[no-untyped-def]
        return FixtureDestroyReadback("destroyed", request.application_id, 3, "sha256:" + ("6" * 64))


class FixtureDeploymentLifecycleTest(unittest.TestCase):
    def test_deploy_requires_operator_generated_platform_bundle(self) -> None:
        result = FixtureSuiteLifecycle(Commands()).deploy(_request())

        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(result.blockers, ("INTEGRATION_BUNDLE_REQUIRED",))

    def test_deploy_publishes_request_and_stops_before_compilation(self) -> None:
        terminal = Terminal()
        commands = Commands()
        lifecycle = FixtureSuiteLifecycle(commands, terminal)

        result = lifecycle.deploy(_request(_bundle()))

        self.assertEqual(result.outcome, "deployed")
        self.assertEqual(commands.deployments, 1)
        self.assertEqual(
            result.handoff_request_path,
            "/private/application-handoff-request.v1.json",
        )
        self.assertFalse(hasattr(lifecycle, "handoff"))
        self.assertEqual(
            terminal.messages,
            [
                "▸ Stage 1/2 · Build the Fixture Application Image",
                "▸ Stage 2/2 · Deploy the Fixture Application",
            ],
        )

    def test_local_fixture_owner_constructs_complete_v3_handoff_request(
        self,
    ) -> None:
        class Integration:
            pass

        class Executor:
            @staticmethod
            def execute(context):  # type: ignore[no-untyped-def]
                self_output = {
                    attachment_id: {
                        "reference_kind": "attachment",
                        "state_owner": "application",
                        "owner_id": "fixture-multi-attachment",
                        "application_id": "fixture-multi-attachment",
                        "attachment_id": attachment_id,
                        "adapter_kind": "gcp-cloud-run-v1",
                        "resource_reference": (
                            "urn:comfforts:app-platform:gcp:cloud-run:"
                            "123456789012:us-west1:"
                            f"fixture-multi-attachment-{attachment_id}"
                        ),
                        "audience": (
                            "urn:comfforts:app-platform:audience:"
                            "fixture-multi-attachment"
                        ),
                    }
                    for attachment_id in ("api", "web")
                }
                if context.stage["produces"] != ["attachment-references"]:
                    raise AssertionError("multi-attachment stage output is incomplete")
                return StageExecution(
                    "succeeded",
                    (("attachment-references", json.dumps(self_output)),),
                )

        integration = Integration()
        commands = LocalFixtureLifecycleCommands(  # type: ignore[arg-type]
            integration,
            object(),
            Executor(),
        )
        bundle = _bundle("fixture-multi-attachment")
        deployment = commands.deploy_application(
            FixtureApplicationDeployRequest(
                environment="staging",
                application_id="fixture-multi-attachment",
                access_mode="authenticated",
                catalogue_visibility="unlisted",
                source_revision=SOURCE,
                image=FixtureImageReadback(
                    f"us-west1-docker.pkg.dev/{FIXTURES_PROJECT_ID}/"
                    "app-platform-images/fixture@sha256:" + ("4" * 64),
                    SOURCE,
                ),
                integration_bundle=bundle,
            )
        )

        self.assertEqual(deployment.handoff_request["contract_version"], 1)
        self.assertEqual(
            deployment.handoff_request["root_attachment"]["resource_reference"],
            "urn:comfforts:app-platform:gcp:cloud-run:123456789012:"
            "us-west1:fixture-multi-attachment-web",
        )
        self.assertEqual(
            deployment.handoff_request["additional_attachments"][0]["attachment_id"],
            "api",
        )
        self.assertEqual(
            deployment.handoff_request["additional_attachments"][0]["mount_path"],
            "/api",
        )

    def test_multi_attachment_deploy_emits_one_request_for_both_services(self) -> None:
        commands = Commands()
        bundle = _bundle("fixture-multi-attachment")

        result = FixtureSuiteLifecycle(commands).deploy(
            _request(bundle, "fixture-multi-attachment")
        )

        self.assertEqual(result.outcome, "deployed")
        self.assertEqual(
            result.handoff_request_path,
            "/private/application-handoff-request.v1.json",
        )
        self.assertEqual(commands.deployments, 1)

    def test_status_distinguishes_target_and_route_readiness(self) -> None:
        result = FixtureSuiteLifecycle(Commands()).status(
            "staging", "fixture-public"
        )

        self.assertEqual(result.outcome, "read")
        self.assertTrue(result.applications[0].target_ready)
        self.assertTrue(result.applications[0].route_ready)

    def test_local_status_reads_the_live_route_instead_of_inferring_it(self) -> None:
        class Integration:
            @staticmethod
            def status_applications(
                environment: str,
                application_ids: tuple[str, ...],
            ) -> RegistrationStatusResult:
                return RegistrationStatusResult(
                    "read",
                    2,
                    "sha256:" + ("7" * 64),
                    tuple(
                        RegistrationApplicationStatus(
                            application_id,
                            "active",
                            "listed",
                            "urn:fixture",
                            True,
                            True,
                        )
                        for application_id in application_ids
                    ),
                )

        unavailable = LocalFixtureStatusOperator(  # type: ignore[arg-type]
            Integration(),
            lambda _application_id: False,
        ).status("staging", "fixture-public")
        available = LocalFixtureStatusOperator(  # type: ignore[arg-type]
            Integration(),
            lambda _application_id: True,
        ).status("staging", "fixture-public")

        self.assertFalse(unavailable.applications[0].route_ready)
        self.assertTrue(available.applications[0].route_ready)

    def test_multi_attachment_status_preserves_each_target_posture(self) -> None:
        class Integration:
            @staticmethod
            def status_applications(
                environment: str,
                application_ids: tuple[str, ...],
            ) -> RegistrationStatusResult:
                del environment
                return RegistrationStatusResult(
                    "read",
                    4,
                    "sha256:" + ("8" * 64),
                    (
                        RegistrationApplicationStatus(
                            application_ids[0],
                            "active",
                            "unlisted",
                            "urn:web",
                            True,
                            True,
                            (
                                RegistrationAttachmentStatus(
                                    "api",
                                    "urn:api",
                                    True,
                                    True,
                                ),
                                RegistrationAttachmentStatus(
                                    "web",
                                    "urn:web",
                                    True,
                                    True,
                                ),
                            ),
                        ),
                    ),
                )

        result = LocalFixtureStatusOperator(  # type: ignore[arg-type]
            Integration(),
            lambda application_id: application_id == "fixture-multi-attachment",
        ).status("staging", "fixture-multi-attachment")

        self.assertEqual(result.outcome, "read")
        self.assertEqual(result.applications[0].catalogue_visibility, "unlisted")
        self.assertTrue(result.applications[0].route_ready)
        self.assertEqual(
            [
                (item.attachment_id, item.target_exists, item.target_ready)
                for item in result.applications[0].attachments
            ],
            [("api", True, True), ("web", True, True)],
        )


class LocalFixtureOperatorTest(unittest.TestCase):
    def test_passes_explicit_bundle_to_fixture_owner_lifecycle(self) -> None:
        class Git:
            def inspect(self) -> GitSnapshot:
                return GitSnapshot(
                    "comfforts/apps-platform",
                    SOURCE,
                    "feat/cross-project-fixtures",
                    True,
                    "c" * 40,
                    "c" * 40,
                    "origin/feat/cross-project-fixtures",
                    SOURCE,
                    True,
                )

        class Platform:
            def read_platform(self, environment: str) -> PlatformIntegrationState:
                return PlatformIntegrationState(
                    environment,
                    "deployed",
                    "sha256:" + ("1" * 64),
                    PLATFORM_SOURCE,
                    "sha256:" + ("2" * 64),
                    "sha256:" + ("3" * 64),
                    2,
                    "apps-staging.comfforts.com",
                    None,
                    EDGE_CALLER,
                    "unqualified",
                    "candidate",
                )

        class Lifecycle:
            request: FixtureDeployRequest | None = None

            def deploy(self, request: FixtureDeployRequest) -> FixtureDeployResult:
                self.request = request
                return FixtureDeployResult(
                    "deployed",
                    request.application_id,
                    None,
                    None,
                    "/private/application-handoff-request.v1.json",
                )

        lifecycle = Lifecycle()
        result = LocalFixtureOperator(
            Git(), Platform(), lifecycle, source_authority="candidate"
        ).deploy(
            "staging",
            "fixture-public",
            "unlisted",
            _bundle(),
            "/private/platform-integration-bundle.v1.json",
        )

        self.assertEqual(result.outcome, "deployed")
        assert lifecycle.request is not None
        self.assertEqual(lifecycle.request.integration_bundle, _bundle())
        self.assertEqual(lifecycle.request.catalogue_visibility, "unlisted")


if __name__ == "__main__":
    unittest.main()
