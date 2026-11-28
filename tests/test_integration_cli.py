"""Focused command-line coverage for handoff ownership boundaries."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from contracts.lifecycle import versioned_lifecycle_digest
from infrastructure.operator.cli import main
from infrastructure.operator.fixture_lifecycle import (
    FixtureApplicationStatus,
    FixtureDeployResult,
    FixtureStatusResult,
)
from infrastructure.operator.integration import (
    IntegrationBundleRequest,
    IntegrationBundleResult,
    RegistrationIntent,
    RegistrationLifecycleResult,
)
from infrastructure.operator.local_application_handoff import (
    ApplicationHandoffCheckResult,
    ApplicationHandoffPublication,
)
from infrastructure.operator.project_connections import ProjectLifecycleResult
from tests.environment import FIXTURES_PROJECT_ID


PROJECT_ROOT = Path(__file__).resolve().parents[1]
VECTORS = PROJECT_ROOT / "contracts/lifecycle/test-vectors/valid"


def _integration_bundle(version: int = 2) -> dict[str, object]:
    filename = (
        "platform-integration-bundle.staging.synthetic.v3.json"
        if version == 3
        else "platform-integration-bundle.staging.synthetic.v2.json"
    )
    return json.loads(
        (VECTORS / filename).read_text()
    )


class Integration:
    def __init__(self) -> None:
        self.output_requests: list[IntegrationBundleRequest] = []
        self.registrations: list[tuple[object, object, RegistrationIntent]] = []

    def outputs(self, request: IntegrationBundleRequest) -> IntegrationBundleResult:
        self.output_requests.append(request)
        bundle = _integration_bundle(request.handoff_version)
        return IntegrationBundleResult(
            "generated",
            bundle,
            versioned_lifecycle_digest(bundle, "platform-integration-bundle"),
        )

    def register(
        self,
        integration_bundle: dict[str, object],
        attachment_bundle: dict[str, object],
        intent: RegistrationIntent,
    ) -> RegistrationLifecycleResult:
        self.registrations.append((integration_bundle, attachment_bundle, intent))
        return RegistrationLifecycleResult(
            "activated", 3, "sha256:" + ("7" * 64)
        )


class Fixture:
    def __init__(self) -> None:
        self.deploy_arguments: tuple[object, ...] | None = None

    def deploy(
        self,
        environment: str,
        application_id: str,
        catalogue_visibility: str,
        integration_bundle: dict[str, object],
        integration_bundle_path: str,
    ) -> FixtureDeployResult:
        self.deploy_arguments = (
            environment,
            application_id,
            catalogue_visibility,
            integration_bundle,
            integration_bundle_path,
        )
        return FixtureDeployResult(
            "deployed",
            application_id,
            f"us-west1-docker.pkg.dev/{FIXTURES_PROJECT_ID}/"
            "app-platform-images/fixture@sha256:" + ("1" * 64),
            "sha256:" + ("2" * 64),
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
            3,
            "sha256:" + ("7" * 64),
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


class Handoff:
    def __init__(self) -> None:
        self.arguments: tuple[object, object] | None = None

    def prepare(self, integration_bundle, handoff_request):  # type: ignore[no-untyped-def]
        self.arguments = (integration_bundle, handoff_request)
        return ApplicationHandoffPublication(
            "prepared",
            "fixture-multi-attachment",
            "sha256:" + ("1" * 64),
            "/private/application-handoff-request.v1.json",
            "sha256:" + ("2" * 64),
            "/private/platform-integration-bundle.v3.json",
            "sha256:" + ("3" * 64),
            "/private/application-attachment-bundle.v3.json",
            "sha256:" + ("4" * 64),
            "/private/registration-intent.v3.json",
        )

    def check(self, integration_bundle, handoff_request):  # type: ignore[no-untyped-def]
        self.arguments = (integration_bundle, handoff_request)
        return ApplicationHandoffCheckResult(
            "ready",
            "fixture-multi-attachment",
            3,
            ("web", "api"),
        )


class Projects:
    def bootstrap_fixture(
        self,
        environment: str,
        project_id: str,
    ) -> ProjectLifecycleResult:
        return ProjectLifecycleResult(
            "bootstrapped", project_id, "123456789012"
        )

    def connect(self, environment: str, project_id: str) -> ProjectLifecycleResult:
        return ProjectLifecycleResult(
            "connected",
            project_id,
            "123456789012",
            "/private/connection.v1.json",
        )


class IntegrationCliTest(unittest.TestCase):
    def test_outputs_persists_application_project_scoped_bundle(self) -> None:
        integration = Integration()
        with tempfile.TemporaryDirectory() as temporary:
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "outputs",
                        "--environment", "staging",
                        "--state-directory", temporary,
                        "--application-id", "fixture-authenticated",
                        "--application-project-id", FIXTURES_PROJECT_ID,
                        "--access-mode", "authenticated",
                        "--identity-delivery", "required",
                        "--route-intent", "/fixture-authenticated",
                        "--platform-source-revision", "a" * 40,
                        "--platform-generation", "1",
                    ],
                    integration_factory=lambda _path, _authority: integration,
                )
            result = json.loads(output.getvalue())
            self.assertEqual(code, 0)
            self.assertTrue(Path(result["bundle_path"]).is_file())
            self.assertEqual(
                integration.output_requests[0].application_project_id,
                FIXTURES_PROJECT_ID,
            )

    def test_outputs_requires_an_explicit_v3_selection_for_plural_handoffs(self) -> None:
        integration = Integration()
        with tempfile.TemporaryDirectory() as temporary:
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "outputs",
                        "--environment", "staging",
                        "--state-directory", temporary,
                        "--application-id", "fixture-multi-attachment",
                        "--application-project-id", FIXTURES_PROJECT_ID,
                        "--access-mode", "authenticated",
                        "--identity-delivery", "required",
                        "--handoff-version", "3",
                        "--route-intent", "/fixture-multi-attachment",
                        "--platform-source-revision", "a" * 40,
                        "--platform-generation", "1",
                    ],
                    integration_factory=lambda _path, _authority: integration,
                )
            result = json.loads(output.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(integration.output_requests[0].handoff_version, 3)
        self.assertTrue(result["bundle_path"].endswith(".v3.json"))

    def test_fixture_deploy_consumes_existing_bundle_and_stops_at_request(self) -> None:
        fixture = Fixture()
        bundle_path = VECTORS / "platform-integration-bundle.staging.synthetic.v2.json"
        output = io.StringIO()
        diagnostics = io.StringIO()
        with redirect_stdout(output), redirect_stderr(diagnostics):
            code = main(
                [
                    "fixture-deploy",
                    "--environment", "staging",
                    "--application-id", "fixture-authenticated",
                    "--catalogue-visibility", "listed",
                    "--integration-bundle", str(bundle_path),
                ],
                fixture_factory=lambda _path, _authority: fixture,
            )
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(
            result["handoff_request_path"],
            "/private/application-handoff-request.v1.json",
        )
        self.assertIn("no handoff family or route is active", diagnostics.getvalue())
        assert fixture.deploy_arguments is not None
        self.assertEqual(fixture.deploy_arguments[1], "fixture-authenticated")
        self.assertEqual(fixture.deploy_arguments[2], "listed")

    def test_application_handoff_compiles_existing_bundle_and_request(self) -> None:
        handoff = Handoff()
        output = io.StringIO()
        diagnostics = io.StringIO()
        with redirect_stdout(output), redirect_stderr(diagnostics):
            code = main(
                [
                    "application-handoff",
                    "--environment", "staging",
                    "--integration-bundle",
                    str(
                        VECTORS
                        / "platform-integration-bundle.staging.synthetic.v3.json"
                    ),
                    "--application-handoff-request",
                    str(
                        VECTORS
                        / "application-handoff-request.staging.multi.synthetic.v1.json"
                    ),
                ],
                application_handoff_factory=lambda _path, _authority: handoff,
            )
        result = json.loads(output.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(result["outcome"], "prepared")
        self.assertEqual(
            result["attachment_bundle_path"],
            "/private/application-attachment-bundle.v3.json",
        )
        self.assertIn("No provider or route was changed", diagnostics.getvalue())
        self.assertIsNotNone(handoff.arguments)

    def test_application_handoff_check_compiles_without_publication(self) -> None:
        handoff = Handoff()
        output = io.StringIO()
        diagnostics = io.StringIO()
        with redirect_stdout(output), redirect_stderr(diagnostics):
            code = main(
                [
                    "application-handoff-check",
                    "--environment", "staging",
                    "--integration-bundle",
                    str(
                        VECTORS
                        / "platform-integration-bundle.staging.synthetic.v3.json"
                    ),
                    "--application-handoff-request",
                    str(
                        VECTORS
                        / "application-handoff-request.staging.multi.synthetic.v1.json"
                    ),
                ],
                application_handoff_factory=lambda _path, _authority: handoff,
            )
        result = json.loads(output.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(result["outcome"], "ready")
        self.assertEqual(result["attachment_ids"], ["web", "api"])
        self.assertNotIn("attachment_bundle_path", result)
        self.assertIn("without publishing files", diagnostics.getvalue())

    def test_application_handoff_rejects_invocation_authority_mismatch(self) -> None:
        for operation in ("application-handoff-check", "application-handoff"):
            with self.subTest(operation=operation):
                handoff = Handoff()
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(io.StringIO()):
                    code = main(
                        [
                            operation,
                            "--environment", "staging",
                            "--source-authority", "candidate",
                            "--integration-bundle",
                            str(
                                VECTORS
                                / "platform-integration-bundle.staging.synthetic.v3.json"
                            ),
                            "--application-handoff-request",
                            str(
                                VECTORS
                                / "application-handoff-request.staging.multi.synthetic.v1.json"
                            ),
                        ],
                        application_handoff_factory=(
                            lambda _path, _authority: handoff
                        ),
                    )
                result = json.loads(output.getvalue())

                self.assertEqual(code, 2)
                self.assertEqual(
                    result["blockers"],
                    ["APPLICATION_HANDOFF_INPUT_INVALID"],
                )
                self.assertIsNone(handoff.arguments)

    def test_platform_register_is_the_only_route_activation_command(self) -> None:
        integration = Integration()
        with tempfile.TemporaryDirectory() as temporary:
            intent = Path(temporary) / "intent.json"
            intent.write_bytes(
                (
                    VECTORS
                    / "registration-intent.staging.synthetic.v2.json"
                ).read_bytes()
            )
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "register",
                        "--environment", "staging",
                        "--state-directory", temporary,
                        "--integration-bundle",
                        str(
                            VECTORS
                            / "platform-integration-bundle.staging.synthetic.v2.json"
                        ),
                        "--attachment-bundle",
                        str(
                            VECTORS
                            / "application-attachment-bundle.staging.synthetic.v2.json"
                        ),
                        "--registration-intent", str(intent),
                    ],
                    integration_factory=lambda _path, _authority: integration,
                )
        self.assertEqual(code, 0)
        self.assertEqual(len(integration.registrations), 1)

    def test_platform_register_accepts_one_complete_v3_handoff_family(self) -> None:
        integration = Integration()
        with tempfile.TemporaryDirectory() as temporary:
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "register",
                        "--environment", "staging",
                        "--state-directory", temporary,
                        "--integration-bundle",
                        str(
                            VECTORS
                            / "platform-integration-bundle.staging.synthetic.v3.json"
                        ),
                        "--attachment-bundle",
                        str(
                            VECTORS
                            / "application-attachment-bundle.staging.multi.synthetic.v3.json"
                        ),
                        "--registration-intent",
                        str(
                            VECTORS
                            / "registration-intent.staging.multi.synthetic.v3.json"
                        ),
                    ],
                    integration_factory=lambda _path, _authority: integration,
                )

        self.assertEqual(code, 0)
        self.assertEqual(len(integration.registrations), 1)
        intent = integration.registrations[0][2]
        self.assertEqual(intent.contract_version, 3)
        self.assertEqual(
            [binding.attachment_id for binding in intent.additional_attachment_bindings],
            ["api"],
        )

    def test_platform_register_rejects_mixed_handoff_versions(self) -> None:
        integration = Integration()
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(
                [
                    "register",
                    "--environment", "staging",
                    "--integration-bundle",
                    str(
                        VECTORS
                        / "platform-integration-bundle.staging.synthetic.v1.json"
                    ),
                    "--attachment-bundle",
                    str(
                        VECTORS
                        / "application-attachment-bundle.staging.synthetic.v1.json"
                    ),
                    "--registration-intent",
                    str(VECTORS / "registration-intent.staging.synthetic.v2.json"),
                ],
                integration_factory=lambda _path, _authority: integration,
            )

        result = json.loads(output.getvalue())
        self.assertEqual(code, 2)
        self.assertIn("INTEGRATION_INPUT_INVALID", result["blockers"])
        self.assertEqual(integration.registrations, [])

    def test_status_reports_target_and_route_readiness_separately(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(
                ["fixture-status", "--environment", "staging", "--application-id", "fixture-public"],
                fixture_status_factory=lambda _path, _authority: Fixture(),
            )
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(result["applications"][0]["target_ready"])
        self.assertTrue(result["applications"][0]["route_ready"])
        self.assertEqual(
            result["applications"][0]["catalogue_visibility"],
            "listed",
        )

    def test_project_bootstrap_and_connection_are_explicit_commands(self) -> None:
        for operation, extra, outcome in (
            (
                "fixture-project-bootstrap",
                ["--application-project-id", FIXTURES_PROJECT_ID],
                "bootstrapped",
            ),
            (
                "platform-connect-project",
                ["--application-project-id", FIXTURES_PROJECT_ID],
                "connected",
            ),
        ):
            with self.subTest(operation=operation):
                output = io.StringIO()
                with redirect_stdout(output):
                    code = main(
                        [operation, "--environment", "staging", *extra],
                        project_factory=lambda _path, _authority: Projects(),
                    )
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output.getvalue())["outcome"], outcome)


if __name__ == "__main__":
    unittest.main()
