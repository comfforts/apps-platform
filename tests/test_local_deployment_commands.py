"""Real deployment composition through deterministic provider and command fakes."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import tempfile
import unittest

from infrastructure.backend import (
    PhasePlanRequest,
    backend_declarations,
    render_backend_declaration,
)
from infrastructure.operator import StageContext
from infrastructure.operator.deployment import (
    DeploymentCommandError,
    ExactAction,
    ExactTerraformPlan,
    TerraformPlanArtifact,
    TerraformReadbackRequest,
)
from infrastructure.operator.deployment_dns import DnsReadback
from infrastructure.operator.deployment_provider import (
    CertificateReadback,
    DeploymentProviderError,
    MemberDirectoryIamReadback,
)
from infrastructure.operator.local_deployment import (
    DeploymentConfigurationRenderer,
    InitialGeneration,
    OperatorSessionFacts,
    initial_generation,
)
from infrastructure.operator.local_deployment_commands import LocalDeploymentCommands
from infrastructure.operator.local_generation import (
    ProviderGenerationActivation,
    ProviderGenerationBinding,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE = "a" * 40
SPECIFICATION = "sha256:" + "b" * 64


def _context(
    stage_id: str,
    produces: tuple[str, ...],
    inputs: tuple[tuple[str, str], ...] = (),
    *,
    source_authority: str = "accepted",
) -> StageContext:
    """Provide one test stage and its reviewed deployment authority."""

    return StageContext(
        environment="staging",
        source_revision=SOURCE,
        specification_digest=SPECIFICATION,
        stage={
            "stage_id": stage_id,
            "actions": ["create", "read"],
            "resource_types": ["test"],
            "consumes": [],
            "produces": list(produces),
            "manual_checkpoint": {
                "oauth-configuration": "provider-console",
                "external-dns": "external-dns",
            }.get(stage_id, "none"),
            "readback": "provider-verified",
        },
        inputs=inputs,
        source_authority=source_authority,
    )


def _request(root: Path, phase: str) -> PhasePlanRequest:
    declaration = next(
        item for item in backend_declarations("staging") if item.phase == phase
    )
    rendered = render_backend_declaration(
        declaration,
        root,
        f"{phase}/backend.tf",
    )
    return PhasePlanRequest(
        environment="staging",
        source_revision=SOURCE,
        phase=phase,
        terraform_root=declaration.terraform_root,
        state_owner=declaration.state_owner,
        owner_id=declaration.owner_id,
        project_id=declaration.project_id,
        backend_path=rendered.path,
        backend_digest=rendered.digest,
        backend_bucket=declaration.bucket,
        backend_prefix=declaration.prefix,
    )


@dataclass
class FakeTerraform:
    applied: list[str] = field(default_factory=list)
    migrated: int = 0
    recovered_taints: list[str] = field(default_factory=list)
    refresh_only_plans: list[bool] = field(default_factory=list)
    read_outputs: list[str] = field(default_factory=list)
    state_addresses: tuple[str, ...] = ()
    foundation_nat_name: str | None = "app-platform-applications-us-west1-nat"
    foundation_egress_ready: bool = True

    def create_plan(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        variable_file: Path,
        *,
        bootstrap_remote: bool = False,
        refresh_only: bool = False,
    ) -> TerraformPlanArtifact:
        if request.phase == "bootstrap":
            self.assertEqualForFake(
                request.backend_path.exists(),
                bootstrap_remote,
            )
        self.assert_private(variable_file)
        variables = json.loads(variable_file.read_text(encoding="utf-8"))
        if (
            request.phase == "shared-edge"
            and (
                "module.shared_edge[0].google_compute_managed_ssl_certificate."
                "edge[0]"
            )
            in self.state_addresses
            and not variables["platform_configuration"]["shared_edge"]["tls_enabled"]
        ):
            raise DeploymentCommandError(
                "TERRAFORM_PROTECTED_RESOURCE_DELETE_PROPOSED"
            )
        self.refresh_only_plans.append(refresh_only)
        plan = terraform_root / "saved.tfplan"
        plan.write_bytes(b"saved plan")
        plan.chmod(0o600)
        return TerraformPlanArtifact(
            plan,
            {
                "environment": "staging",
                "source_revision": SOURCE,
                "state_owner": "platform",
                "owner_id": "app-platform",
                "terraform_root": request.terraform_root,
                "phase": request.phase,
                "planning_mode": "refresh-only" if refresh_only else "normal",
                "provider": {
                    "source": "registry.terraform.io/hashicorp/google",
                    "service": "google",
                    "project_id": "comfforts-platform-non-prod",
                    "configuration": "explicit",
                },
                "changes": [],
            },
        )

    def platform_state_addresses(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
    ) -> tuple[str, ...]:
        del terraform_root
        if request.phase not in {"platform-foundation", "shared-edge"}:
            raise AssertionError("state projection is only expected for platform phases")
        return self.state_addresses

    @staticmethod
    def assertEqualForFake(observed: object, expected: object) -> None:
        if observed != expected:
            raise AssertionError(f"{observed!r} != {expected!r}")

    @staticmethod
    def assert_private(path: Path) -> None:
        if path.stat().st_mode & 0o077:
            raise AssertionError("variables are not private")

    def apply_plan(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        saved_plan: Path,
    ) -> None:
        del terraform_root, saved_plan
        self.applied.append(request.phase)

    def migrate_bootstrap_state(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
    ) -> None:
        del terraform_root
        if request.phase != "bootstrap":
            raise AssertionError("wrong migration")
        self.migrated += 1

    def clear_signing_key_ring_taint(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
    ) -> None:
        del terraform_root
        self.recovered_taints.append(request.phase)

    def read_output(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        output_name: str,
    ) -> object:
        del request
        self.read_outputs.append(output_name)
        if output_name == "bootstrap_phase_output":
            return {
                "contract_version": 1,
                "output_kind": "bootstrap",
                "environment": "staging",
                "project_id": "comfforts-platform-non-prod",
                "region": "us-west1",
                "state_owner": "platform",
                "owner_id": "app-platform",
                "lineages": {"bootstrap": {"prefix": "bootstrap"}},
            }
        if output_name == "foundation_phase_output":
            foundation = {
                "configuration_bucket": (
                    "comfforts-ap-stg-455651441682-configuration"
                ),
                "oauth_secret_id": (
                    "projects/comfforts-platform-non-prod/secrets/"
                    "app-platform-edge-oauth"
                ),
                "member_directory": {
                    "database_name": "app-platform-members",
                    "database_reference": (
                        "projects/comfforts-platform-non-prod/databases/"
                        "app-platform-members"
                    ),
                    "directory_collection_name": (
                        "platform-member-directory-v1"
                    ),
                    "member_collection_name": "platform-members-v1",
                    "document_contract_version": 1,
                    "member_reference_scheme": "pmr1-sha256",
                    "required_composite_indexes": [],
                    "runtime_principal": (
                        "serviceAccount:app-platform-edge-runtime@"
                        "comfforts-platform-non-prod.iam.gserviceaccount.com"
                    ),
                    "runtime_role": (
                        "projects/comfforts-platform-non-prod/roles/"
                        "appPlatformMemberReader"
                    ),
                    "runtime_permissions": ["datastore.entities.get"],
                    "runtime_condition": (
                        "resource.name == 'projects/"
                        "comfforts-platform-non-prod/databases/"
                        "app-platform-members'"
                    ),
                    "runtime_can_enumerate": False,
                    "runtime_can_mutate": False,
                    "terraform_manages_members": False,
                },
            }
            if self.foundation_egress_ready:
                foundation.update(
                    {
                        "application_egress_mode": "all-traffic",
                        "application_router_name": (
                            "app-platform-applications-us-west1-router"
                        ),
                        "application_nat_name": self.foundation_nat_name,
                    }
                )
            return {
                "contract_version": 1,
                "output_kind": "platform-foundation",
                "environment": "staging",
                "state_owner": "platform",
                "owner_id": "app-platform",
                "project_id": "comfforts-platform-non-prod",
                "project_number": "455651441682",
                "region": "us-west1",
                "hostname": "apps-staging.comfforts.com",
                "foundation": foundation,
                "controls": {},
            }
        variables = json.loads(
            (terraform_root / "terraform.tfvars.json").read_text(encoding="utf-8")
        )
        tls = variables["platform_configuration"]["shared_edge"]["tls_enabled"]
        return {
            "contract_version": 1,
            "output_kind": "shared-edge",
            "environment": "staging",
            "state_owner": "platform",
            "owner_id": "app-platform",
            "project_id": "comfforts-platform-non-prod",
            "region": "us-west1",
            "edge": {
                "candidate_revision": "app-platform-edge-g1-testbinding",
                "hostname": "apps-staging.comfforts.com",
                "reserved_address": "34.120.10.20",
                "service_name": "app-platform-edge",
                "tls_enabled": tls,
            },
        }


@dataclass
class FakeProvider:
    services: bool = False
    image: str | None = None
    generation_reference: str | None = None
    certificate_ready: bool = True
    backend: bool = False
    initial_generation_publications: int = 0
    member_iam_valid: bool = True

    def enable_bootstrap_services(self) -> None:
        self.services = True

    def bootstrap_services_ready(self) -> bool:
        return self.services

    def bootstrap_backend_ready(self) -> bool:
        return self.backend

    def publish_initial_generation(self, generation: InitialGeneration) -> str:
        self.initial_generation_publications += 1
        if self.generation_reference is None:
            self.generation_reference = generation.reference(42)
        return self.generation_reference

    def read_initial_generation(self) -> str:
        if self.generation_reference is None:
            raise AssertionError("generation missing")
        return self.generation_reference

    def publish_shared_edge_image(self, source_revision: str) -> str:
        del source_revision
        self.image = (
            "us-west1-docker.pkg.dev/comfforts-platform-non-prod/"
            "app-platform-images/shared-edge@sha256:" + "d" * 64
        )
        return self.image

    def read_shared_edge_image(self, source_revision: str) -> str | None:
        del source_revision
        return self.image

    def signing_key_ring_identity(self) -> str:
        return (
            "projects/comfforts-platform-non-prod/locations/us-west1/keyRings/"
            "app-platform"
        )

    def active_signing_key_version(self) -> str:
        return (
            "projects/comfforts-platform-non-prod/locations/us-west1/keyRings/"
            "app-platform/cryptoKeys/edge-signing/cryptoKeyVersions/1"
        )

    def oauth_secret_version(self) -> str:
        return (
            "projects/comfforts-platform-non-prod/secrets/"
            "app-platform-edge-oauth/versions/1"
        )

    def member_directory_iam_readback(self) -> MemberDirectoryIamReadback:
        if not self.member_iam_valid:
            raise DeploymentProviderError(
                "MEMBER_DIRECTORY_IAM_READBACK_MISMATCH"
            )
        return MemberDirectoryIamReadback(
            runtime_principal=(
                "serviceAccount:app-platform-edge-runtime@"
                "comfforts-platform-non-prod.iam.gserviceaccount.com"
            ),
            session_role="roles/datastore.user",
            session_condition=(
                "resource.name == 'projects/comfforts-platform-non-prod/"
                "databases/(default)'"
            ),
            member_role=(
                "projects/comfforts-platform-non-prod/roles/"
                "appPlatformMemberReader"
            ),
            member_permissions=("datastore.entities.get",),
            member_condition=(
                "resource.name == 'projects/comfforts-platform-non-prod/"
                "databases/app-platform-members'"
            ),
        )

    def certificate_readback(self) -> CertificateReadback:
        return CertificateReadback(
            "https://compute.googleapis.com/projects/example/certificates/edge",
            "ACTIVE" if self.certificate_ready else "PROVISIONING",
            "ACTIVE" if self.certificate_ready else "PROVISIONING",
        )


@dataclass
class FakeDns:
    ready: bool = True
    addresses: list[str] = field(default_factory=list)

    def read(self, expected_address: str) -> DnsReadback:
        self.addresses.append(expected_address)
        return DnsReadback(
            self.ready,
            "sha256:" + "e" * 64 if self.ready else None,
        )


@dataclass
class FakeRuntimeProvider:
    binding: ProviderGenerationBinding
    candidates: dict[str, ProviderGenerationBinding] = field(default_factory=dict)
    activations: list[tuple[str, str, str, str]] = field(default_factory=list)

    def shared_edge_exists(self, environment: str) -> bool:
        return environment == self.binding.environment

    def read_revision_binding(
        self,
        environment: str,
        revision_name: str,
    ) -> ProviderGenerationBinding:
        binding = self.candidates[revision_name]
        if binding.environment != environment:
            raise RuntimeError("candidate environment mismatch")
        return binding

    def activate(
        self,
        environment: str,
        revision_name: str,
        generation_digest: str,
        authority: str,
    ) -> ProviderGenerationActivation:
        self.activations.append(
            (environment, revision_name, generation_digest, authority)
        )
        self.binding = self.read_revision_binding(environment, revision_name)
        return ProviderGenerationActivation(
            True,
            revision_name,
            generation_digest,
        )

    def read_active_binding(self, environment: str) -> ProviderGenerationBinding:
        if environment != self.binding.environment:
            raise RuntimeError("active environment mismatch")
        return self.binding


@dataclass
class FakeRuntimeRecorder:
    bindings: list[ProviderGenerationBinding] = field(default_factory=list)

    def record_active_runtime(self, binding: ProviderGenerationBinding) -> None:
        self.bindings.append(binding)


class LocalDeploymentCommandsTest(unittest.TestCase):
    def _commands(
        self,
        directory: str,
        *,
        runtime_provider: FakeRuntimeProvider | None = None,
        runtime_recorder: FakeRuntimeRecorder | None = None,
    ) -> tuple[LocalDeploymentCommands, FakeTerraform, FakeProvider, FakeDns, Path]:
        work = Path(directory) / "work"
        work.mkdir(mode=0o700)
        session = OperatorSessionFacts(
            active_account="operator@example.com",
            billing_account_reference="billingAccounts/ABCDEF-123456-789ABC",
            operator_issuer="https://accounts.google.com",
            operator_subject="123456789012345678901",
        )
        terraform = FakeTerraform()
        provider = FakeProvider()
        dns = FakeDns()
        return (
            LocalDeploymentCommands(
                DeploymentConfigurationRenderer(PROJECT_ROOT, work, session),
                terraform,
                provider,
                dns,
                session,
                runtime_provider=runtime_provider,
                runtime_recorder=runtime_recorder,
            ),
            terraform,
            provider,
            dns,
            work,
        )

    def test_redeploy_activates_current_source_with_active_generation(self) -> None:
        """Activate only the reviewed source context and retain the current generation."""

        old_binding = ProviderGenerationBinding(
            environment="staging",
            revision_name="app-platform-edge-g2-old",
            platform_source_revision="c" * 40,
            image_reference=(
                "us-west1-docker.pkg.dev/comfforts-platform-non-prod/"
                "app-platform-images/shared-edge@sha256:" + "c" * 64
            ),
            generation=2,
            generation_digest="sha256:" + "2" * 64,
            content_digest="sha256:" + "3" * 64,
            object_name=(
                "environments/staging/generations/2/"
                "compiled-shared-edge.v1.json"
            ),
            object_generation=84,
        )
        new_image = (
            "us-west1-docker.pkg.dev/comfforts-platform-non-prod/"
            "app-platform-images/shared-edge@sha256:" + "d" * 64
        )
        candidate_name = "app-platform-edge-g2-current"
        candidate = ProviderGenerationBinding(
            environment="staging",
            revision_name=candidate_name,
            platform_source_revision=SOURCE,
            image_reference=new_image,
            generation=old_binding.generation,
            generation_digest=old_binding.generation_digest,
            content_digest=old_binding.content_digest,
            object_name=old_binding.object_name,
            object_generation=old_binding.object_generation,
            source_authority="candidate",
        )
        runtime = FakeRuntimeProvider(
            old_binding,
            {candidate_name: candidate},
        )
        recorder = FakeRuntimeRecorder()
        with tempfile.TemporaryDirectory() as directory:
            commands, _, provider, _, _ = self._commands(
                directory,
                runtime_provider=runtime,
                runtime_recorder=recorder,
            )
            provider.generation_reference = initial_generation(SOURCE).reference(42)
            generation_context = _context(
                "generation-publish",
                ("registration-generation-reference",),
            )
            generation_proposal = commands.prepare_action(generation_context)
            commands.execute_action(
                generation_context,
                ExactAction(
                    generation_proposal.action,
                    "sha256:" + "e" * 64,
                    generation_proposal.summary,
                ),
            )
            generation_readback = commands.readback_action(generation_context)
            generation_reference = dict(generation_readback.outputs)[
                "registration-generation-reference"
            ]
            edge_reference = json.dumps(
                {
                    "contract_version": 1,
                    "environment": "staging",
                    "output_kind": "shared-edge",
                    "project_id": "comfforts-platform-non-prod",
                    "region": "us-west1",
                    "state_owner": "platform",
                    "owner_id": "app-platform",
                    "edge": {
                        "candidate_revision": candidate_name,
                        "hostname": "apps-staging.comfforts.com",
                        "reserved_address": "34.120.10.20",
                        "service_name": "app-platform-edge",
                        "tls_enabled": True,
                    },
                },
                sort_keys=True,
            )
            activation_context = _context(
                "runtime-activation",
                ("active-runtime-binding",),
                (
                    ("image-publish.shared-edge-image-digest", new_image),
                    (
                        "generation-publish.registration-generation-reference",
                        generation_reference,
                    ),
                    ("shared-edge.edge-reference", edge_reference),
                ),
                source_authority="candidate",
            )
            proposal = commands.prepare_action(activation_context)
            self.assertEqual(proposal.summary["source_authority"], "candidate")
            action = ExactAction(
                proposal.action,
                "sha256:" + "f" * 64,
                proposal.summary,
            )
            for source_authority in (None, "accepted"):
                runtime.candidates[candidate_name] = replace(
                    candidate, source_authority=source_authority
                )
                with self.subTest(source_authority=source_authority):
                    with self.assertRaisesRegex(
                        DeploymentCommandError, "RUNTIME_ACTIVATION_CANDIDATE_MISMATCH"
                    ):
                        commands.execute_action(activation_context, action)
            self.assertFalse(runtime.activations)
            runtime.candidates[candidate_name] = candidate
            commands.execute_action(activation_context, action)
            activation_readback = commands.readback_action(activation_context)

        self.assertEqual(json.loads(generation_reference)["generation"], 2)
        self.assertEqual(
            generation_proposal.action,
            "preserve-active-registration-generation",
        )
        self.assertEqual(provider.initial_generation_publications, 0)
        self.assertEqual(
            runtime.activations,
            [
                (
                    "staging",
                    candidate_name,
                    old_binding.generation_digest,
                    "apply",
                )
            ],
        )
        self.assertTrue(activation_readback.matched)
        self.assertEqual(
            json.loads(dict(activation_readback.outputs)["active-runtime-binding"])[
                "source_authority"
            ],
            "candidate",
        )
        self.assertEqual(runtime.binding, candidate)
        self.assertEqual(recorder.bindings, [candidate])

    @staticmethod
    def _readback(
        commands: LocalDeploymentCommands,
        context: StageContext,
        phase: str,
    ):
        return commands.readback_terraform(
            TerraformReadbackRequest(
                stage_id=str(context.stage["stage_id"]),
                phase=phase,
                environment="staging",
                source_revision=SOURCE,
                specification_digest=SPECIFICATION,
                inputs=context.inputs,
            )
        )

    def test_bootstrap_plan_apply_migrates_and_reads_remote_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, _, _, work = self._commands(directory)
            context = _context("bootstrap", ("backend-reference",))
            request = _request(work, "bootstrap")
            artifact = commands.create_terraform_plan(context, request)
            commands.apply_terraform_plan(
                request,
                ExactTerraformPlan(artifact.saved_plan_path, "sha256:x", "sha256:y", {}),
            )
            result = self._readback(commands, context, "bootstrap")

        self.assertTrue(result.matched)
        self.assertEqual(terraform.applied, ["bootstrap"])
        self.assertEqual(terraform.migrated, 1)
        self.assertEqual(result.outputs[0][0], "backend-reference")

    def test_existing_bootstrap_uses_remote_state_without_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, provider, _, work = self._commands(directory)
            provider.backend = True
            context = _context("bootstrap", ("backend-reference",))
            request = _request(work, "bootstrap")
            artifact = commands.create_terraform_plan(context, request)
            commands.apply_terraform_plan(
                request,
                ExactTerraformPlan(artifact.saved_plan_path, "sha256:x", "sha256:y", {}),
            )

        self.assertEqual(terraform.applied, ["bootstrap"])
        self.assertEqual(terraform.migrated, 0)

    def test_foundation_and_edge_readbacks_feed_later_stages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, _, _, work = self._commands(directory)
            foundation = _context(
                "foundation",
                ("foundation-reference", "oauth-secret-container"),
            )
            commands.create_terraform_plan(
                foundation,
                _request(work, "platform-foundation"),
            )
            foundation_result = self._readback(
                commands,
                foundation,
                "platform-foundation",
            )
            reference = dict(foundation_result.outputs)["foundation-reference"]
            generation = initial_generation(SOURCE)
            edge_inputs = (
                ("foundation.foundation-reference", reference),
                (
                    "image-publish.shared-edge-image-digest",
                    "us-west1-docker.pkg.dev/comfforts-platform-non-prod/"
                    "app-platform-images/shared-edge@sha256:" + "d" * 64,
                ),
                (
                    "oauth-configuration.oauth-client-id",
                    "123-client.apps.googleusercontent.com",
                ),
                (
                    "oauth-configuration.oauth-secret-version",
                    "projects/comfforts-platform-non-prod/secrets/"
                    "app-platform-edge-oauth/versions/1",
                ),
                (
                    "generation-publish.registration-generation-reference",
                    generation.reference(42),
                ),
            )
            edge = _context(
                "shared-edge",
                ("edge-reference", "hostname", "reserved-address"),
                edge_inputs,
            )
            commands.create_terraform_plan(edge, _request(work, "shared-edge"))
            edge_result = self._readback(commands, edge, "shared-edge")
            tls = _context(
                "tls-readiness",
                ("certificate-reference",),
                (*edge_inputs, ("shared-edge.edge-reference", "verified-edge")),
            )
            commands.create_terraform_plan(tls, _request(work, "shared-edge"))
            variables = json.loads(
                (work / "shared-edge/terraform.tfvars.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertTrue(foundation_result.matched)
        foundation_reference = json.loads(reference)
        self.assertIn("signing_key_version", foundation_reference)
        self.assertEqual(
            foundation_reference["foundation"]["application_egress_mode"],
            "all-traffic",
        )
        self.assertEqual(
            foundation_reference["foundation"]["application_nat_name"],
            "app-platform-applications-us-west1-nat",
        )
        self.assertEqual(
            dict(edge_result.outputs)["reserved-address"],
            "34.120.10.20",
        )
        self.assertEqual(
            dict(edge_result.outputs)["hostname"],
            "apps-staging.comfforts.com",
        )
        self.assertEqual(
            terraform.read_outputs,
            [
                "foundation_phase_output",
                "shared_edge_phase_output",
                "foundation_phase_output",
            ],
        )
        self.assertTrue(
            variables["platform_configuration"]["shared_edge"]["tls_enabled"]
        )

    def test_foundation_readback_rejects_missing_application_nat(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, _, _, work = self._commands(directory)
            terraform.foundation_nat_name = None
            foundation = _context(
                "foundation",
                ("foundation-reference", "oauth-secret-container"),
            )
            commands.create_terraform_plan(
                foundation,
                _request(work, "platform-foundation"),
            )

            with self.assertRaisesRegex(
                DeploymentCommandError,
                "FOUNDATION_READBACK_INVALID",
            ):
                self._readback(commands, foundation, "platform-foundation")

    def test_shared_edge_readback_rejects_member_directory_iam_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, _, provider, _, work = self._commands(directory)
            provider.member_iam_valid = False
            foundation = _context(
                "foundation",
                ("foundation-reference", "oauth-secret-container"),
            )
            commands.create_terraform_plan(
                foundation,
                _request(work, "platform-foundation"),
            )
            foundation_result = self._readback(
                commands,
                foundation,
                "platform-foundation",
            )
            generation = initial_generation(SOURCE)
            edge_inputs = (
                (
                    "foundation.foundation-reference",
                    dict(foundation_result.outputs)["foundation-reference"],
                ),
                (
                    "image-publish.shared-edge-image-digest",
                    "us-west1-docker.pkg.dev/comfforts-platform-non-prod/"
                    "app-platform-images/shared-edge@sha256:" + "d" * 64,
                ),
                (
                    "oauth-configuration.oauth-client-id",
                    "123-client.apps.googleusercontent.com",
                ),
                (
                    "oauth-configuration.oauth-secret-version",
                    "projects/comfforts-platform-non-prod/secrets/"
                    "app-platform-edge-oauth/versions/1",
                ),
                (
                    "generation-publish.registration-generation-reference",
                    generation.reference(42),
                ),
            )
            edge = _context(
                "shared-edge",
                ("edge-reference", "hostname", "reserved-address"),
                edge_inputs,
            )
            commands.create_terraform_plan(
                edge,
                _request(work, "shared-edge"),
            )

            with self.assertRaisesRegex(
                DeploymentCommandError,
                "MEMBER_DIRECTORY_IAM_READBACK_MISMATCH",
            ):
                self._readback(commands, edge, "shared-edge")

    def test_renderer_blocker_is_not_hidden_as_plan_command_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, _, _, _, work = self._commands(directory)
            context = _context(
                "tls-readiness",
                ("certificate-reference",),
                (("shared-edge.edge-reference", "verified-edge"),),
            )

            with self.assertRaises(DeploymentCommandError) as raised:
                commands.create_terraform_plan(
                    context,
                    _request(work, "shared-edge"),
                )

        self.assertEqual(str(raised.exception), "SHARED_EDGE_INPUT_INCOMPLETE")

    def test_foundation_preserves_existing_shared_edge_with_refresh_only_plan(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, _, _, work = self._commands(directory)
            terraform.state_addresses = (
                "module.platform_foundation.google_storage_bucket.configuration",
                "module.shared_edge[0].google_compute_global_address.edge",
            )
            terraform.foundation_egress_ready = False
            foundation = _context(
                "foundation",
                ("foundation-reference", "oauth-secret-container"),
            )

            artifact = commands.create_terraform_plan(
                foundation,
                _request(work, "platform-foundation"),
            )
            readback = self._readback(
                commands,
                foundation,
                "platform-foundation",
            )

        self.assertEqual(terraform.refresh_only_plans, [True])
        self.assertEqual(artifact.observation["planning_mode"], "refresh-only")
        self.assertTrue(readback.matched)
        reference = json.loads(dict(readback.outputs)["foundation-reference"])
        self.assertNotIn(
            "application_egress_mode",
            reference["foundation"],
        )

    def test_shared_edge_readback_requires_egress_after_refresh_only_foundation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, _, _, work = self._commands(directory)
            terraform.state_addresses = (
                "module.shared_edge[0].google_compute_global_address.edge",
            )
            terraform.foundation_egress_ready = False
            foundation = _context(
                "foundation",
                ("foundation-reference", "oauth-secret-container"),
            )
            commands.create_terraform_plan(
                foundation,
                _request(work, "platform-foundation"),
            )
            foundation_result = self._readback(
                commands,
                foundation,
                "platform-foundation",
            )
            edge_inputs = (
                (
                    "foundation.foundation-reference",
                    dict(foundation_result.outputs)["foundation-reference"],
                ),
                (
                    "image-publish.shared-edge-image-digest",
                    "us-west1-docker.pkg.dev/comfforts-platform-non-prod/"
                    "app-platform-images/shared-edge@sha256:" + "d" * 64,
                ),
                (
                    "oauth-configuration.oauth-client-id",
                    "123-client.apps.googleusercontent.com",
                ),
                (
                    "oauth-configuration.oauth-secret-version",
                    "projects/comfforts-platform-non-prod/secrets/"
                    "app-platform-edge-oauth/versions/1",
                ),
                (
                    "generation-publish.registration-generation-reference",
                    initial_generation(SOURCE).reference(42),
                ),
            )
            edge = _context(
                "shared-edge",
                ("edge-reference", "hostname", "reserved-address"),
                edge_inputs,
            )
            commands.create_terraform_plan(edge, _request(work, "shared-edge"))

            with self.assertRaisesRegex(
                DeploymentCommandError,
                "FOUNDATION_READBACK_INVALID",
            ):
                self._readback(commands, edge, "shared-edge")

    def test_shared_edge_redeployment_preserves_existing_tls_resources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, _, _, work = self._commands(directory)
            terraform.state_addresses = (
                "module.shared_edge[0].google_compute_managed_ssl_certificate."
                "edge[0]",
                "module.shared_edge[0].google_compute_target_https_proxy.edge[0]",
                "module.shared_edge[0].google_compute_global_forwarding_rule.https[0]",
            )
            foundation = _context(
                "foundation",
                ("foundation-reference", "oauth-secret-container"),
            )
            commands.create_terraform_plan(
                foundation,
                _request(work, "platform-foundation"),
            )
            foundation_result = self._readback(
                commands,
                foundation,
                "platform-foundation",
            )
            edge_inputs = (
                (
                    "foundation.foundation-reference",
                    dict(foundation_result.outputs)["foundation-reference"],
                ),
                (
                    "image-publish.shared-edge-image-digest",
                    "us-west1-docker.pkg.dev/comfforts-platform-non-prod/"
                    "app-platform-images/shared-edge@sha256:" + "d" * 64,
                ),
                (
                    "oauth-configuration.oauth-client-id",
                    "123-client.apps.googleusercontent.com",
                ),
                (
                    "oauth-configuration.oauth-secret-version",
                    "projects/comfforts-platform-non-prod/secrets/"
                    "app-platform-edge-oauth/versions/1",
                ),
                (
                    "generation-publish.registration-generation-reference",
                    initial_generation(SOURCE).reference(42),
                ),
            )
            edge = _context(
                "shared-edge",
                ("edge-reference", "hostname", "reserved-address"),
                edge_inputs,
            )

            commands.create_terraform_plan(edge, _request(work, "shared-edge"))
            result = self._readback(commands, edge, "shared-edge")
            variables = json.loads(
                (work / "shared-edge/terraform.tfvars.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertTrue(result.matched)
        self.assertTrue(
            variables["platform_configuration"]["shared_edge"]["tls_enabled"]
        )

    def test_signing_key_ring_recovery_verifies_live_identity_before_untaint(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, terraform, _, _, work = self._commands(directory)
            context = _context(
                "foundation",
                ("foundation-reference", "oauth-secret-container"),
            )
            request = _request(work, "platform-foundation")
            commands.create_terraform_plan(context, request)

            identity = commands.signing_key_ring_recovery_identity(context, request)
            commands.clear_signing_key_ring_taint(context, request, identity)

        self.assertEqual(
            identity,
            "projects/comfforts-platform-non-prod/locations/us-west1/keyRings/"
            "app-platform",
        )
        self.assertEqual(terraform.recovered_taints, ["platform-foundation"])

    def test_actions_are_exact_idempotent_and_read_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, _, provider, _, _ = self._commands(directory)
            cases = (
                ("bootstrap-services", ()),
                ("image-publish", ("shared-edge-image-digest",)),
                ("generation-publish", ("registration-generation-reference",)),
            )
            outputs = []
            for stage_id, produces in cases:
                context = _context(stage_id, produces)
                proposal = commands.prepare_action(context)
                commands.execute_action(
                    context,
                    ExactAction(proposal.action, "sha256:" + "f" * 64, proposal.summary),
                )
                outputs.append(commands.readback_action(context))

        self.assertTrue(provider.services)
        self.assertIsNotNone(provider.image)
        self.assertIsNotNone(provider.generation_reference)
        self.assertTrue(all(result.matched for result in outputs))

    def test_oauth_prompts_only_non_secret_input_and_reads_secret_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, _, _, _, _ = self._commands(directory)
            context = _context(
                "oauth-configuration",
                ("oauth-client-id", "oauth-secret-version"),
            )
            checkpoint = commands.prepare_manual_checkpoint(context)
            result = commands.verify_manual_checkpoint(
                context,
                1,
                (("oauth-client-id", "123-client.apps.googleusercontent.com"),),
            )

        transcript = json.dumps(checkpoint.instructions)
        self.assertIn("Comfforts Apps Staging", transcript)
        self.assertIn("Web application", transcript)
        self.assertIn(("audience", "External"), checkpoint.instructions)
        self.assertIn(("publishing_status", "Testing"), checkpoint.instructions)
        self.assertIn("comfforts-platform-non-prod", transcript)
        self.assertIn("comfforts.com", transcript)
        self.assertIn("console.cloud.google.com/auth/branding", transcript)
        self.assertIn("console.cloud.google.com/auth/clients", transcript)
        self.assertIn("console.cloud.google.com/security/secret-manager", transcript)
        self.assertIn("/_platform/auth/callback", transcript)
        self.assertNotIn("client_secret", transcript)
        self.assertEqual(result.outcome, "succeeded")
        self.assertTrue(dict(result.outputs)["oauth-secret-version"].endswith("/1"))

    def test_dns_checkpoint_waits_then_returns_provider_attestation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, _, _, dns, _ = self._commands(directory)
            context = _context(
                "external-dns",
                (),
                (
                    ("shared-edge.hostname", "apps-staging.comfforts.com"),
                    ("shared-edge.reserved-address", "34.120.10.20"),
                ),
            )
            dns.ready = False
            checkpoint = commands.prepare_manual_checkpoint(context)
            waiting = commands.verify_manual_checkpoint(context, 1, ())
            dns.ready = True
            verified = commands.verify_manual_checkpoint(context, 2, ())

        self.assertIn(("ttl_seconds", "1800"), checkpoint.instructions)
        self.assertIn(("record_status", "reconcile"), checkpoint.instructions)
        self.assertIn(
            ("dns_console_url", "https://account.squarespace.com/domains"),
            checkpoint.instructions,
        )
        self.assertEqual(waiting.outcome, "waiting")
        self.assertEqual(verified.outcome, "succeeded")
        self.assertEqual(
            dns.addresses,
            ["34.120.10.20", "34.120.10.20", "34.120.10.20"],
        )

    def test_dns_checkpoint_recognizes_an_existing_verified_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            commands, _, _, dns, _ = self._commands(directory)
            context = _context(
                "external-dns",
                (),
                (
                    ("shared-edge.hostname", "apps-staging.comfforts.com"),
                    ("shared-edge.reserved-address", "34.120.10.20"),
                ),
            )

            checkpoint = commands.prepare_manual_checkpoint(context)

        self.assertIn(("record_status", "verified"), checkpoint.instructions)
        self.assertEqual(dns.addresses, ["34.120.10.20"])


if __name__ == "__main__":
    unittest.main()
