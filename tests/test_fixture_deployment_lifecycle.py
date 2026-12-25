"""Focused Fixture Application handoff behavior."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from infrastructure.operator._interfaces import GitSnapshot, OperatorInterrupted, StageExecution
from infrastructure.operator.fixture_lifecycle import (
    FixtureApplicationDeployRequest,
    FixtureApplicationDeployment,
    FixtureApplicationStatus,
    FixtureDeployRequest,
    FixtureDeploymentRecord,
    FixtureDeployResult,
    FixtureDestroyRequest,
    FixtureDestroyReadback,
    FixtureImageReadback,
    FixtureImageRequest,
    FixtureStatusResult,
    FixtureSuiteLifecycle,
)
from tests.environment import FIXTURES_PROJECT_ID
from infrastructure.operator.integration import PlatformIntegrationState
from infrastructure.operator.integration import (
    IntegrationBundleResult,
    RegistrationAttachmentStatus,
    RegistrationApplicationStatus,
    RegistrationStatusResult,
)
from infrastructure.operator.local_fixture_lifecycle import (
    LocalFixtureLifecycleCommands,
    LocalFixtureOperator,
    LocalFixtureStatusOperator,
)
from infrastructure.operator.local import LocalFilesystem
from infrastructure.operator.local_application_handoff import LocalApplicationHandoffStore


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


def _bundle(
    application_id: str = "fixture-public",
    contract_version: int = 3,
) -> dict[str, object]:
    multi_attachment = application_id == "fixture-multi-attachment"
    access_mode = {
        "fixture-authenticated": "authenticated",
        "fixture-multi-attachment": "authenticated",
        "fixture-public": "public",
        "fixture-restricted": "restricted",
    }[application_id]
    identity_delivery = "none" if access_mode == "public" else "required"
    identity_enabled = identity_delivery != "none"
    return {
        "contract_version": contract_version,
        "document_kind": "platform-integration-bundle",
        "environment": "staging",
        "application_id": application_id,
        "access_mode": access_mode,
        "identity_delivery": identity_delivery,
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
                f"urn:comfforts:app-platform:audience:{application_id}"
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
                if contract_version == 3
                else {}
            ),
        },
        "qualification_status": "unqualified",
    }


def _request(
    bundle: dict[str, object] | None = None,
    application_id: str = "fixture-public",
) -> FixtureDeployRequest:
    version = int(bundle["contract_version"]) if bundle is not None else 3
    return FixtureDeployRequest(
        environment="staging",
        application_id=application_id,
        fixture_source_revision=SOURCE,
        expected_platform_source_revision=PLATFORM_SOURCE,
        expected_platform_generation=2,
        catalogue_visibility=(
            "unlisted"
            if application_id
            in {"fixture-authenticated", "fixture-multi-attachment"}
            else "listed"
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
        self.builds = 0
        self.deployments = 0

    def build_image(self, request: FixtureImageRequest) -> FixtureImageReadback:
        self.builds += 1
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

    def test_all_fixture_profiles_accept_version_3_bundles(self) -> None:
        for application_id in (
            "fixture-multi-attachment",
            "fixture-public",
            "fixture-authenticated",
            "fixture-restricted",
        ):
            with self.subTest(application_id=application_id):
                result = FixtureSuiteLifecycle(Commands()).deploy(
                    _request(_bundle(application_id), application_id)
                )

                self.assertEqual(result.outcome, "deployed")
                self.assertEqual(result.blockers, ())

    def test_retention_review_is_after_image_readback_and_before_terraform(self) -> None:
        """Skip can continue, interruption stops before planning, and image mismatch stays blocking."""

        image = f"us-west1-docker.pkg.dev/{FIXTURES_PROJECT_ID}/app-platform-images/fixture@sha256:" + "4" * 64
        for case in ("skipped", "interrupted", "mismatch"):
            with self.subTest(case=case), TemporaryDirectory() as directory:
                events = []
                reviewed = []

                class ImageProvider:
                    """Exercise the actual image verification boundary with a fake provider."""

                    def publish_fixture_image(self, source_revision):
                        """Return the digest after publication or verified reuse."""

                        events.append("publish")
                        return image

                    def read_fixture_image(self, source_revision):
                        """Read back the verified digest or a mismatched version."""

                        events.append("readback")
                        return image if case != "mismatch" else image[:-1] + "5"

                class Terraform:
                    """Record when the fixture's Terraform stage begins."""

                    def execute(self, context):
                        """Return the exact fixture attachment without a Terraform call."""

                        events.append("terraform")
                        if context.specification_digest != reviewed[0]:
                            raise AssertionError("Terraform stage differs from reviewed fixture operation")
                        output = {"resource_reference": "urn:comfforts:app-platform:gcp:cloud-run:123456789012:us-west1:fixture-public"}
                        return StageExecution("succeeded", (("attachment-reference", json.dumps(output)),))

                def review(request, specification_digest):
                    """Record the exact authority, digest, and ordering of the review."""

                    events.append("preview")
                    self.assertEqual(request.source_authority, "candidate")
                    self.assertEqual(request.image.reference, image)
                    reviewed.append(specification_digest)
                    if case == "interrupted":
                        raise OperatorInterrupted

                store = LocalApplicationHandoffStore(LocalFilesystem(Path.cwd(), Path(directory)))
                commands = LocalFixtureLifecycleCommands(
                    object(), ImageProvider(), Terraform(), handoff_store=store, retention_review=review,
                )
                result = FixtureSuiteLifecycle(commands).deploy(_request(_bundle()))
                if case == "skipped":
                    self.assertEqual(result.outcome, "deployed")
                    self.assertEqual(events, ["publish", "readback", "preview", "terraform"])
                    self.assertIsNotNone(store.latest_deployment_request("staging", "fixture-public"))
                elif case == "interrupted":
                    self.assertEqual(result.outcome, "interrupted")
                    self.assertEqual(events, ["publish", "readback", "preview"])
                    self.assertIsNone(store.latest_deployment_request("staging", "fixture-public"))
                else:
                    self.assertEqual(result.blockers, ("FIXTURE_IMAGE_READBACK_MISMATCH",))
                    self.assertEqual(events, ["publish", "readback"])

    def test_closed_fixture_catalogue_visibility_fails_before_deployment(self) -> None:
        commands = Commands()
        request = _request(
            _bundle("fixture-authenticated"),
            "fixture-authenticated",
        )

        result = FixtureSuiteLifecycle(commands).deploy(
            replace(request, catalogue_visibility="listed")
        )

        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(
            result.blockers,
            ("FIXTURE_CATALOGUE_VISIBILITY_MISMATCH",),
        )
        self.assertEqual(commands.builds, 0)
        self.assertEqual(commands.deployments, 0)

    def test_single_target_fixture_retains_explicit_version_2_compatibility(self) -> None:
        result = FixtureSuiteLifecycle(Commands()).deploy(
            _request(_bundle("fixture-public", 2), "fixture-public")
        )

        self.assertEqual(result.outcome, "deployed")

    def test_multi_attachment_fixture_rejects_version_2(self) -> None:
        result = FixtureSuiteLifecycle(Commands()).deploy(
            _request(
                _bundle("fixture-multi-attachment", 2),
                "fixture-multi-attachment",
            )
        )

        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(result.blockers, ("INTEGRATION_BUNDLE_MISMATCH",))

    def test_fixture_destruction_regenerates_version_3_for_every_profile(self) -> None:
        class Integration:
            def __init__(self, application_id: str) -> None:
                self.application_id = application_id
                self.output_versions: list[int] = []
                self.status_reads = 0

            def status_applications(self, environment, application_ids):  # type: ignore[no-untyped-def]
                self.status_reads += 1
                target_exists = self.status_reads < 3
                return RegistrationStatusResult(
                    "read",
                    9,
                    "sha256:" + ("9" * 64),
                    (
                        RegistrationApplicationStatus(
                            self.application_id,
                            "suspended",
                            "unlisted",
                            f"service/{self.application_id}",
                            target_exists,
                            False,
                        ),
                    ),
                )

            def outputs(self, request):  # type: ignore[no-untyped-def]
                self.output_versions.append(request.handoff_version)
                return IntegrationBundleResult(
                    "generated",
                    _bundle(self.application_id, request.handoff_version),
                    "sha256:" + ("8" * 64),
                )

        class ImageProvider:
            @staticmethod
            def read_fixture_image(source_revision):  # type: ignore[no-untyped-def]
                return "fixture@sha256:" + ("4" * 64)

        class Executor:
            @staticmethod
            def execute(context):  # type: ignore[no-untyped-def]
                outputs = (
                    (("fixture-destroyed", context.stage["stage_id"]),)
                    if context.stage["actions"] == ["delete", "read"]
                    else ()
                )
                return StageExecution("succeeded", outputs)

        class Terminal:
            @staticmethod
            def confirm_exact(prompt, expected):  # type: ignore[no-untyped-def]
                return True

        for application_id in (
            "fixture-multi-attachment",
            "fixture-public",
            "fixture-authenticated",
            "fixture-restricted",
        ):
            with self.subTest(application_id=application_id):
                integration = Integration(application_id)
                commands = LocalFixtureLifecycleCommands(  # type: ignore[arg-type]
                    integration,
                    ImageProvider(),
                    Executor(),
                    terminal=Terminal(),
                )

                result = commands.destroy_application(
                    FixtureDestroyRequest(
                        "staging",
                        application_id,
                        SOURCE,
                        SOURCE,
                        PLATFORM_SOURCE,
                        9,
                        "sha256:" + ("9" * 64),
                    )
                )

                self.assertEqual(result.outcome, "destroyed")
                self.assertEqual(integration.output_versions, [3])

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
