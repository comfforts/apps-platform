"""Deterministic fixture Terraform rendering without hand-authored manifests."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import stat
import tempfile
import unittest

from infrastructure.backend import (
    PhasePlanRequest,
    backend_declarations,
    render_backend_declaration,
)
from infrastructure.operator import StageContext
from infrastructure.operator.deployment import (
    DeploymentExecutor,
    TerraformPlanArtifact,
)
from infrastructure.operator.local import _fixture_working_root
from infrastructure.operator.local_deployment import LocalDeploymentInputError
from infrastructure.operator.local_fixture_deployment import (
    FixtureConfigurationRenderer,
    LocalFixtureDeploymentCommands,
)
from tests.environment import FIXTURES_PROJECT_ID
from infrastructure.operator.integration import AttachmentTargetReadback


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_REVISION = "a" * 40
SPECIFICATION_DIGEST = "sha256:" + ("b" * 64)
IMAGE_REFERENCE = (
    f"us-west1-docker.pkg.dev/{FIXTURES_PROJECT_ID}/"
    "app-platform-images/fixture@sha256:"
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
)
EDGE_CALLER = (
    "serviceAccount:app-platform-edge-caller@"
    "comfforts-platform-non-prod.iam.gserviceaccount.com"
)


def _bundle(
    application_id: str,
    access_mode: str,
    identity_delivery: str | None = None,
    source_authority: str = "accepted",
    contract_version: int = 3,
) -> dict[str, object]:
    selected_delivery = identity_delivery or (
        "none" if access_mode == "public" else "required"
    )
    identity_enabled = selected_delivery in {"optional", "required"}
    origin = "https://apps-staging.comfforts.com"
    return {
        "contract_version": contract_version,
        "document_kind": "platform-integration-bundle",
        "environment": "staging",
        "application_id": application_id,
        "access_mode": access_mode,
        "identity_delivery": selected_delivery,
        "route_intent": f"/{application_id}",
        "generation": 7,
        "profile_digest": "sha256:" + ("1" * 64),
        "platform_source_authority": source_authority,
        "platform_source_revision": "b" * 40,
        "specification_digest": "sha256:" + ("2" * 64),
        "deployment_progress_digest": "sha256:" + ("3" * 64),
        "endpoints": {
            "external_origin": origin,
            "issuer": f"{origin}/_platform" if identity_enabled else None,
            "jwks_uri": f"{origin}/.well-known/jwks.json" if identity_enabled else None,
            "oauth_redirect_uri": (
                f"{origin}/_platform/auth/callback" if identity_enabled else None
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
            "network_reference": (
                "projects/comfforts-platform-non-prod/global/networks/"
                "app-platform-shared"
            ),
            "subnetwork_reference": (
                "projects/comfforts-platform-non-prod/regions/us-west1/"
                "subnetworks/app-platform-applications-us-west1"
            ),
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


def _context(application_id: str, access_mode: str) -> StageContext:
    return StageContext(
        environment="staging",
        source_revision=SOURCE_REVISION,
        specification_digest=SPECIFICATION_DIGEST,
        stage={
            "stage_id": application_id,
            "actions": ["create", "read", "update"],
            "resource_types": [
                "google_service_account",
                "google_cloud_run_v2_service",
                "google_cloud_run_v2_service_iam_member",
            ],
            "consumes": ["fixture-image-reference", "platform-integration-bundle"],
            "produces": [
                (
                    "attachment-references"
                    if application_id == "fixture-multi-attachment"
                    else "attachment-reference"
                )
            ],
            "manual_checkpoint": "none",
            "readback": "provider-verified",
        },
        inputs=(
            ("fixture-image-reference", IMAGE_REFERENCE),
            (
                "platform-integration-bundle",
                json.dumps(_bundle(application_id, access_mode), sort_keys=True),
            ),
        ),
    )


def _request(root: Path, application_id: str) -> PhasePlanRequest:
    declaration = next(
        value
        for value in backend_declarations("staging")
        if value.phase == application_id
    )
    rendered = render_backend_declaration(
        declaration,
        root,
        f"{application_id}/backend.tf",
    )
    return PhasePlanRequest(
        environment="staging",
        source_revision=SOURCE_REVISION,
        phase=application_id,
        terraform_root=declaration.terraform_root,
        state_owner=declaration.state_owner,
        owner_id=declaration.owner_id,
        project_id=declaration.project_id,
        backend_path=rendered.path,
        backend_digest=rendered.digest,
        backend_bucket=declaration.bucket,
        backend_prefix=declaration.prefix,
    )


class FixtureConfigurationRendererTest(unittest.TestCase):
    def test_fixture_workspace_isolated_from_predecessor_project_backend(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            state_root = Path(temporary_directory) / "operator"
            predecessor = state_root / "work/fixtures/fixture-public/backend.tf"
            predecessor.parent.mkdir(mode=0o700, parents=True)
            predecessor.write_text(
                'terraform {\n  backend "gcs" {\n'
                '    bucket = "legacy-platform-fixture-state"\n'
                '    prefix = "fixtures/fixture-public"\n'
                "  }\n}\n",
                encoding="utf-8",
            )
            predecessor.chmod(0o600)

            working_root = _fixture_working_root(
                state_root,
                FIXTURES_PROJECT_ID,
            )
            declaration = next(
                item
                for item in backend_declarations("staging")
                if item.phase == "fixture-public"
            )
            rendered = render_backend_declaration(
                declaration,
                working_root,
                "fixture-public/backend.tf",
            )

            self.assertEqual(
                working_root,
                state_root.resolve() / "work/fixtures" / FIXTURES_PROJECT_ID,
            )
            self.assertIn(
                f'bucket = "{FIXTURES_PROJECT_ID}-state"',
                rendered.path.read_text(encoding="utf-8"),
            )
            self.assertIn(
                'bucket = "legacy-platform-fixture-state"',
                predecessor.read_text(encoding="utf-8"),
            )

    def test_renders_complete_private_inputs_for_all_four_roots(self) -> None:
        profiles = (
            ("fixture-public", "public", None),
            (
                "fixture-authenticated",
                "authenticated",
                "urn:comfforts:app-platform:audience:fixture-authenticated",
            ),
            (
                "fixture-restricted",
                "restricted",
                "urn:comfforts:app-platform:audience:fixture-restricted",
            ),
            (
                "fixture-multi-attachment",
                "authenticated",
                "urn:comfforts:app-platform:audience:fixture-multi-attachment",
            ),
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            renderer = FixtureConfigurationRenderer(PROJECT_ROOT, working_root)
            rendered = []
            for application_id, access_mode, audience in profiles:
                value = renderer.render(
                    _context(application_id, access_mode),
                    _request(working_root, application_id),
                )
                rendered.append(value)
                variables = json.loads(value.variable_file.read_bytes())
                configuration = variables["fixture_configuration"]
                self.assertEqual(configuration["application_id"], application_id)
                self.assertEqual(configuration["admission_mode"], access_mode)
                self.assertEqual(configuration["assertion_audience"], audience)
                self.assertEqual(configuration["image_digest"], IMAGE_REFERENCE)
                self.assertEqual(
                    configuration["labels"]["environment"],
                    (
                        "staging"
                        if application_id == "fixture-multi-attachment"
                        else "qualification"
                    ),
                )
                self.assertFalse(variables["destruction_enabled"])
                self.assertEqual(
                    variables["platform_reference"]["state_owner"],
                    "platform",
                )
                self.assertEqual(
                    stat.S_IMODE(value.variable_file.stat().st_mode),
                    0o600,
                )
                module_root = (
                    value.terraform_root / "../../modules/fixture-application"
                ).resolve()
                self.assertTrue(module_root.is_dir())
                self.assertTrue((module_root / "main.tf").is_file())

        self.assertEqual(len({value.terraform_root for value in rendered}), 4)
        self.assertEqual(len({value.configuration_digest for value in rendered}), 4)

    def test_single_target_fixture_retains_explicit_version_2_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            renderer = FixtureConfigurationRenderer(PROJECT_ROOT, working_root)
            context = _context("fixture-public", "public")
            inputs = dict(context.inputs)
            inputs["platform-integration-bundle"] = json.dumps(
                _bundle("fixture-public", "public", contract_version=2),
                sort_keys=True,
            )

            rendered = renderer.render(
                replace(context, inputs=tuple(inputs.items())),
                _request(working_root, "fixture-public"),
            )
            self.assertTrue(rendered.variable_file.is_file())

    def test_multi_attachment_fixture_rejects_version_2_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            renderer = FixtureConfigurationRenderer(PROJECT_ROOT, working_root)
            context = _context("fixture-multi-attachment", "authenticated")
            inputs = dict(context.inputs)
            inputs["platform-integration-bundle"] = json.dumps(
                _bundle(
                    "fixture-multi-attachment",
                    "authenticated",
                    contract_version=2,
                ),
                sort_keys=True,
            )

            with self.assertRaisesRegex(
                LocalDeploymentInputError,
                "INTEGRATION_BUNDLE_MISMATCH",
            ):
                renderer.render(
                    replace(context, inputs=tuple(inputs.items())),
                    _request(working_root, "fixture-multi-attachment"),
                )

    def test_multi_attachment_candidate_uses_qualification_target_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            renderer = FixtureConfigurationRenderer(PROJECT_ROOT, working_root)
            context = _context("fixture-multi-attachment", "authenticated")
            inputs = dict(context.inputs)
            inputs["platform-integration-bundle"] = json.dumps(
                _bundle(
                    "fixture-multi-attachment",
                    "authenticated",
                    source_authority="candidate",
                ),
                sort_keys=True,
            )

            rendered = renderer.render(
                replace(context, inputs=tuple(inputs.items())),
                _request(working_root, "fixture-multi-attachment"),
            )
            variables = json.loads(rendered.variable_file.read_bytes())

        self.assertEqual(
            variables["fixture_configuration"]["labels"]["environment"],
            "qualification",
        )

    def test_rejects_cross_owner_bundle_before_writing_variables(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            renderer = FixtureConfigurationRenderer(PROJECT_ROOT, working_root)
            context = _context("fixture-public", "public")
            inputs = dict(context.inputs)
            inputs["platform-integration-bundle"] = json.dumps(
                _bundle("fixture-authenticated", "authenticated"),
                sort_keys=True,
            )
            context = replace(context, inputs=tuple(inputs.items()))

            with self.assertRaisesRegex(
                LocalDeploymentInputError,
                "INTEGRATION_BUNDLE_MISMATCH",
            ):
                renderer.render(context, _request(working_root, "fixture-public"))

            self.assertFalse(
                (working_root / "fixture-public" / "terraform.tfvars.json").exists()
            )


@dataclass
class FakeTerminal:
    confirmed: bool = True
    messages: list[str] = field(default_factory=list)

    def ask(self, prompt: str) -> str:
        del prompt
        raise AssertionError("fixture Terraform does not prompt for values")

    def confirm(self, prompt: str) -> bool:
        self.messages.append(prompt)
        return self.confirmed

    def confirm_exact(self, prompt: str, expected: str) -> bool:
        del prompt, expected
        raise AssertionError("fixture create/update uses y/N plan confirmation")

    def write(self, message: str) -> None:
        self.messages.append(message)

    def pause(self, prompt: str) -> None:
        del prompt
        raise AssertionError("fixture Terraform has no manual checkpoint")


@dataclass
class FakeTerraform:
    applied: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    prohibited_resource: bool = False
    plan_count: int = 0
    destroyed: bool = False
    planned_destroy: dict[int, bool] = field(default_factory=dict)

    def create_plan(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        variable_file: Path,
        *,
        bootstrap_remote: bool = False,
        destroy: bool = False,
    ) -> TerraformPlanArtifact:
        if bootstrap_remote:
            raise AssertionError("fixture roots never use bootstrap migration")
        if stat.S_IMODE(variable_file.stat().st_mode) != 0o600:
            raise AssertionError("fixture variables are not private")
        self.plan_count += 1
        saved_plan = terraform_root / f"saved-{self.plan_count}.tfplan"
        saved_plan.write_bytes(b"exact fixture plan")
        saved_plan.chmod(0o600)
        resource_type = (
            "google_storage_bucket"
            if self.prohibited_resource
            else "google_cloud_run_v2_service"
        )
        artifact = TerraformPlanArtifact(
            saved_plan,
            {
                "environment": request.environment,
                "source_revision": request.source_revision,
                "state_owner": request.state_owner,
                "owner_id": request.owner_id,
                "terraform_root": request.terraform_root,
                "phase": request.phase,
                "provider": {
                    "source": "registry.terraform.io/hashicorp/google",
                    "service": "google",
                    "project_id": request.project_id,
                    "configuration": "explicit",
                },
                "changes": [
                    {
                        "address": f"module.fixture.{resource_type}.runtime",
                        "resource_type": resource_type,
                        "provider_source": (
                            "registry.terraform.io/hashicorp/google"
                        ),
                        "actions": ["delete" if destroy else "create"],
                    }
                ],
            },
        )
        self.planned_destroy[id(request)] = destroy
        return artifact

    def apply_plan(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        saved_plan: Path,
    ) -> None:
        del terraform_root
        if saved_plan.read_bytes() != b"exact fixture plan":
            raise AssertionError("a different plan was applied")
        self.applied.append(request.phase)
        if self.planned_destroy.get(id(request), False):
            self.destroyed = True

    def read_output(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        output_name: str,
    ) -> object:
        multi_attachment = request.owner_id == "fixture-multi-attachment"
        expected_output = (
            "attachment_references" if multi_attachment else "attachment_reference"
        )
        if output_name != expected_output:
            raise AssertionError("unexpected fixture output")
        variables = json.loads(
            (terraform_root / "terraform.tfvars.json").read_bytes()
        )
        configuration = variables["fixture_configuration"]
        self.outputs.append(request.phase)
        def reference(attachment_id: str, service_name: str) -> dict[str, object]:
            return {
                "reference_kind": "attachment",
                "state_owner": "application",
                "owner_id": request.owner_id,
                "application_id": request.owner_id,
                "attachment_id": attachment_id,
                "adapter_kind": "gcp-cloud-run-v1",
                "resource_reference": (
                    "urn:comfforts:app-platform:gcp:cloud-run:123456789012:"
                    f"us-west1:{service_name}"
                ),
                "audience": configuration["assertion_audience"],
            }

        if multi_attachment:
            return {
                "api": reference("api", "fixture-multi-attachment-api"),
                "web": reference("web", "fixture-multi-attachment-web"),
            }
        return {
            "reference_kind": "attachment",
            "state_owner": "application",
            "owner_id": request.owner_id,
            "application_id": request.owner_id,
            "attachment_id": "primary",
            "adapter_kind": "gcp-cloud-run-v1",
            "resource_reference": (
                "urn:comfforts:app-platform:gcp:cloud-run:123456789012:"
                f"us-west1:{request.owner_id}"
            ),
            "audience": configuration["assertion_audience"],
        }

    def state_empty(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
    ) -> bool:
        del request, terraform_root
        return self.destroyed


@dataclass
class FakeTargetReader:
    terraform: FakeTerraform

    def read_target(
        self,
        environment: str,
        resource_reference: str,
    ) -> AttachmentTargetReadback:
        del environment
        application_id = resource_reference.rsplit(":", maxsplit=1)[1]
        return AttachmentTargetReadback(
            exists=not self.terraform.destroyed,
            ready=not self.terraform.destroyed,
            owner_application_id=application_id,
            adapter_kind="gcp-cloud-run-v1",
            resource_reference=resource_reference,
            ingress_mode="shared_edge_only",
            caller_grant=EDGE_CALLER,
            audience=(
                "urn:comfforts:app-platform:audience:fixture-authenticated"
            ),
        )


class FixtureExactPlanExecutionTest(unittest.TestCase):
    def _execute(
        self,
        temporary_directory: str,
        *,
        terminal: FakeTerminal | None = None,
        terraform: FakeTerraform | None = None,
    ):
        working_root = Path(temporary_directory) / "private"
        working_root.mkdir(mode=0o700)
        renderer = FixtureConfigurationRenderer(PROJECT_ROOT, working_root)
        selected_terminal = terminal or FakeTerminal()
        selected_terraform = terraform or FakeTerraform()
        commands = LocalFixtureDeploymentCommands(renderer, selected_terraform)
        executor = DeploymentExecutor(
            working_root,
            selected_terminal,
            commands,  # type: ignore[arg-type]
        )
        result = executor.execute(_context("fixture-authenticated", "authenticated"))
        return result, selected_terminal, selected_terraform

    def test_checks_confirms_applies_and_reads_back_one_exact_fixture_plan(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            result, terminal, terraform = self._execute(temporary_directory)

        self.assertEqual(result.outcome, "succeeded")
        self.assertEqual(terraform.applied, ["fixture-authenticated"])
        self.assertEqual(terraform.outputs, ["fixture-authenticated"])
        self.assertEqual(result.outputs[0][0], "attachment-reference")
        self.assertTrue(any(message.startswith("PLAN\n{") for message in terminal.messages))
        self.assertTrue(any("Apply the reviewed" in message for message in terminal.messages))

    def test_multi_attachment_root_reads_one_complete_two_target_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            working_root.mkdir(mode=0o700)
            terminal = FakeTerminal()
            terraform = FakeTerraform()
            commands = LocalFixtureDeploymentCommands(
                FixtureConfigurationRenderer(PROJECT_ROOT, working_root),
                terraform,
            )
            executor = DeploymentExecutor(working_root, terminal, commands)  # type: ignore[arg-type]

            result = executor.execute(
                _context("fixture-multi-attachment", "authenticated")
            )

        self.assertEqual(result.outcome, "succeeded")
        self.assertEqual(result.outputs[0][0], "attachment-references")
        references = json.loads(result.outputs[0][1])
        self.assertEqual(tuple(references), ("api", "web"))
        self.assertEqual(references["api"]["attachment_id"], "api")
        self.assertEqual(references["web"]["attachment_id"], "web")
        self.assertEqual(references["api"]["audience"], references["web"]["audience"])

    def test_policy_refusal_or_operator_cancellation_never_applies(self) -> None:
        cases = (
            (FakeTerminal(), FakeTerraform(prohibited_resource=True), "failed"),
            (FakeTerminal(confirmed=False), FakeTerraform(), "cancelled"),
        )
        for terminal, terraform, outcome in cases:
            with self.subTest(outcome=outcome):
                with tempfile.TemporaryDirectory() as temporary_directory:
                    result, _, _ = self._execute(
                        temporary_directory,
                        terminal=terminal,
                        terraform=terraform,
                    )
                self.assertEqual(result.outcome, outcome)
                self.assertEqual(terraform.applied, [])
                self.assertEqual(terraform.outputs, [])

    def test_backend_conflict_is_a_precise_operator_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            backend = working_root / "fixture-authenticated/backend.tf"
            backend.parent.mkdir(mode=0o700, parents=True)
            backend.write_text(
                'terraform { backend "gcs" {} }\n',
                encoding="utf-8",
            )
            backend.chmod(0o600)
            terminal = FakeTerminal()
            terraform = FakeTerraform()
            executor = DeploymentExecutor(
                working_root,
                terminal,
                LocalFixtureDeploymentCommands(
                    FixtureConfigurationRenderer(PROJECT_ROOT, working_root),
                    terraform,
                ),  # type: ignore[arg-type]
            )

            result = executor.execute(
                _context("fixture-authenticated", "authenticated")
            )

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(
            result.blockers,
            ("TERRAFORM_BACKEND_DECLARATION_CONFLICT",),
        )
        self.assertEqual(terraform.applied, [])

    def test_unlock_then_destroy_uses_separate_exact_plans_and_empty_readback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            working_root.mkdir(mode=0o700)
            terminal = FakeTerminal()
            terraform = FakeTerraform()
            commands = LocalFixtureDeploymentCommands(
                FixtureConfigurationRenderer(PROJECT_ROOT, working_root),
                terraform,
                FakeTargetReader(terraform),
            )
            executor = DeploymentExecutor(working_root, terminal, commands)  # type: ignore[arg-type]
            unlock_context = _context(
                "fixture-authenticated",
                "authenticated",
            )
            unlock_context = replace(
                unlock_context,
                stage={
                    **unlock_context.stage,
                    "actions": ["read", "update"],
                    "destruction_enabled": True,
                },
            )
            destroy_context = replace(
                unlock_context,
                stage={
                    **unlock_context.stage,
                    "actions": ["delete", "read"],
                    "produces": ["fixture-destroyed"],
                },
            )

            unlocked = executor.execute(unlock_context)
            destroyed = executor.execute(destroy_context)

        self.assertEqual(unlocked.outcome, "succeeded")
        self.assertEqual(destroyed.outcome, "succeeded")
        self.assertEqual(destroyed.outputs, (("fixture-destroyed", "fixture-authenticated"),))
        self.assertEqual(terraform.applied, ["fixture-authenticated"] * 2)
        self.assertTrue(terraform.destroyed)

    def test_multi_attachment_destroy_requires_both_targets_to_be_absent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            working_root = Path(temporary_directory) / "private"
            working_root.mkdir(mode=0o700)
            terminal = FakeTerminal()
            terraform = FakeTerraform()
            commands = LocalFixtureDeploymentCommands(
                FixtureConfigurationRenderer(PROJECT_ROOT, working_root),
                terraform,
                FakeTargetReader(terraform),
            )
            executor = DeploymentExecutor(working_root, terminal, commands)  # type: ignore[arg-type]
            base = _context("fixture-multi-attachment", "authenticated")
            unlock = replace(
                base,
                stage={
                    **base.stage,
                    "actions": ["read", "update"],
                    "destruction_enabled": True,
                },
            )
            destroy = replace(
                unlock,
                stage={
                    **unlock.stage,
                    "actions": ["delete", "read"],
                    "produces": ["fixture-destroyed"],
                },
            )

            unlocked = executor.execute(unlock)
            destroyed = executor.execute(destroy)

        self.assertEqual(unlocked.outcome, "succeeded")
        self.assertEqual(destroyed.outcome, "succeeded")
        self.assertEqual(
            destroyed.outputs,
            (("fixture-destroyed", "fixture-multi-attachment"),),
        )


if __name__ == "__main__":
    unittest.main()
