"""AP-M9-W6 exact multi-stage deployment through deterministic command fakes."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tempfile
import unittest

from contracts.lifecycle import canonical_lifecycle_bytes, lifecycle_digest
from infrastructure.operator import (
    GitSnapshot,
    LifecycleOperator,
    OperatorAdapters,
    OperatorInterrupted,
    StageContext,
)
from infrastructure.operator.artifact_retention import ArtifactRetentionCheckpoint, ImageCleanupResult, RetentionPreview
from infrastructure.operator.deployment import (
    ActionProposal,
    CheckpointVerification,
    DeploymentCommandError,
    DeploymentExecutor,
    ExactTerraformPlan,
    ManualCheckpoint,
    StageReadback,
    TerraformPlanArtifact,
    TerraformReadback,
)
from infrastructure.operator.local import LocalFilesystem
from infrastructure.operator.registry_coordination import RegistryCoordinationError, RegistryLock, StagingRegistryCoordinator
from tests.test_registry_coordination import _EDGE, _FIXTURE, _MemoryStore
from tests.test_operator_lifecycle import (
    FakeDiscovery,
    FakeGit,
    FakeTerraform,
    FixedClock,
)
from tests.test_source_authority import candidate as candidate_source_snapshot


SOURCE_REVISION = "4" * 40
SPECIFICATION_DIGEST = "sha256:" + "5" * 64
GOOGLE_PROVIDER = "registry.terraform.io/hashicorp/google"
RESOURCE_TYPES = {
    "bootstrap": "google_storage_bucket",
    "platform-foundation": "google_storage_bucket",
    "shared-edge": "google_compute_global_address",
}
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _context(stage_id: str, produces: tuple[str, ...]) -> StageContext:
    return StageContext(
        environment="staging",
        source_revision=SOURCE_REVISION,
        specification_digest=SPECIFICATION_DIGEST,
        stage={
            "stage_id": stage_id,
            "actions": ["create", "read"],
            "resource_types": ["test-resource"],
            "consumes": [],
            "produces": list(produces),
            "manual_checkpoint": {
                "external-dns": "external-dns",
                "oauth-configuration": "provider-console",
            }.get(stage_id, "none"),
            "readback": "provider-verified",
        },
        inputs=(),
    )


@dataclass
class FakeTerminal:
    typed_approvals: list[bool] = field(default_factory=lambda: [True])
    approvals: list[bool] = field(default_factory=lambda: [True])
    confirmations: list[tuple[str, str]] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    pauses: list[str] = field(default_factory=list)
    answers: list[str] = field(
        default_factory=lambda: ["verified-client-id.apps.googleusercontent.com"]
    )
    questions: list[str] = field(default_factory=list)

    def ask(self, prompt: str) -> str:
        self.questions.append(prompt)
        return self.answers.pop(0)

    def confirm(self, prompt: str) -> bool:
        self.confirmations.append((prompt, "yes"))
        return self.approvals.pop(0)

    def confirm_exact(self, prompt: str, expected: str) -> bool:
        self.confirmations.append((prompt, expected))
        return self.typed_approvals.pop(0)

    def write(self, message: str) -> None:
        self.messages.append(message)

    def pause(self, prompt: str) -> None:
        self.pauses.append(prompt)


@dataclass
class FakeWaiter:
    delays: list[int] = field(default_factory=list)

    def wait(self, seconds: int) -> None:
        self.delays.append(seconds)


@dataclass
class FakeCheckpointPageLauncher:
    opened: list[str] = field(default_factory=list)

    def open(self, url: str) -> bool:
        self.opened.append(url)
        return True


@dataclass
class FakeCommands:
    working_root: Path
    actions: tuple[str, ...] = ("create",)
    wrong_project: bool = False
    readback_matches: bool = True
    apply_error: str | DeploymentCommandError | None = None
    planned: list[object] = field(default_factory=list)
    applied: list[tuple[object, ExactTerraformPlan]] = field(default_factory=list)
    readbacks: list[object] = field(default_factory=list)
    stage_readback_matches: bool = True
    prepared_actions: list[StageContext] = field(default_factory=list)
    executed_actions: list[object] = field(default_factory=list)
    action_readbacks: list[StageContext] = field(default_factory=list)
    manual_preparations: list[StageContext] = field(default_factory=list)
    manual_verifications: list[
        tuple[StageContext, int, tuple[tuple[str, str], ...]]
    ] = field(default_factory=list)
    checkpoint_outcomes: list[str] = field(default_factory=lambda: ["succeeded"])
    terraform_readiness: list[bool] = field(default_factory=list)
    plan_errors: list[str | DeploymentCommandError] = field(default_factory=list)
    recovered_taints: list[str] = field(default_factory=list)
    readback_error: str | None = None
    published_image_digest: str = "sha256:" + "a" * 64

    def create_terraform_plan(
        self,
        context: StageContext,
        request: object,
    ) -> TerraformPlanArtifact:
        del context
        self.planned.append(request)
        if self.plan_errors:
            error = self.plan_errors.pop(0)
            if isinstance(error, DeploymentCommandError):
                raise error
            raise DeploymentCommandError(error)
        phase = str(getattr(request, "phase"))
        path = self.working_root / f"{phase}-{len(self.planned):04d}.tfplan"
        path.write_bytes(b"private saved plan")
        path.chmod(0o600)
        return TerraformPlanArtifact(
            saved_plan_path=path,
            observation={
                "environment": getattr(request, "environment"),
                "source_revision": getattr(request, "source_revision"),
                "state_owner": getattr(request, "state_owner"),
                "owner_id": getattr(request, "owner_id"),
                "terraform_root": getattr(request, "terraform_root"),
                "phase": phase,
                "provider": {
                    "source": GOOGLE_PROVIDER,
                    "service": "google",
                    "project_id": (
                        "wrong-project"
                        if self.wrong_project
                        else getattr(request, "project_id")
                    ),
                    "configuration": "explicit",
                },
                "changes": [
                    {
                        "address": f"module.subject.{RESOURCE_TYPES[phase]}.subject",
                        "resource_type": RESOURCE_TYPES[phase],
                        "provider_source": GOOGLE_PROVIDER,
                        "actions": list(self.actions),
                    }
                ]
                if self.actions
                else [],
            },
        )

    def signing_key_ring_recovery_identity(
        self,
        context: StageContext,
        request: object,
    ) -> str:
        del context, request
        return (
            "projects/comfforts-platform-non-prod/locations/us-west1/keyRings/"
            "app-platform"
        )

    def clear_signing_key_ring_taint(
        self,
        context: StageContext,
        request: object,
        identity: str,
    ) -> None:
        del context, request
        self.recovered_taints.append(identity)

    def apply_terraform_plan(
        self,
        request: object,
        plan: ExactTerraformPlan,
    ) -> None:
        self.applied.append((request, plan))
        if self.apply_error is not None:
            if isinstance(self.apply_error, DeploymentCommandError):
                raise self.apply_error
            raise DeploymentCommandError(self.apply_error)

    def readback_terraform(self, request: object) -> TerraformReadback:
        self.readbacks.append(request)
        if self.readback_error is not None:
            raise DeploymentCommandError(self.readback_error)
        stage_id = str(getattr(request, "stage_id"))
        outputs = {
            "bootstrap": (
                ("backend-reference", "verified-backend"),
            ),
            "foundation": (
                ("foundation-reference", "verified-foundation"),
                ("oauth-secret-container", "verified-secret-container"),
            ),
            "shared-edge": (
                ("edge-reference", "verified-edge"),
                ("hostname", "apps-staging.comfforts.com"),
                ("reserved-address", "192.0.2.10"),
            ),
            "tls-readiness": (
                ("certificate-reference", "verified-certificate"),
            ),
        }[stage_id]
        ready = self.terraform_readiness.pop(0) if self.terraform_readiness else True
        return TerraformReadback(
            matched=self.readback_matches,
            outputs=outputs,
            blockers=(
                ()
                if self.readback_matches and ready
                else ("CERTIFICATE_READINESS_PENDING",)
                if self.readback_matches
                else ("TERRAFORM_READBACK_MISMATCH",)
            ),
            ready=ready,
        )

    def read_stage(self, context: StageContext) -> StageReadback:
        stage_id = str(context.stage["stage_id"])
        outputs = {
            "preflight": (),
            "readback": (),
        }[stage_id]
        return StageReadback(
            matched=self.stage_readback_matches,
            outputs=outputs,
            blockers=() if self.stage_readback_matches else ("STAGE_READBACK_MISMATCH",),
        )

    def prepare_action(self, context: StageContext) -> ActionProposal:
        self.prepared_actions.append(context)
        if context.stage["stage_id"] == "bootstrap-services":
            return ActionProposal(
                action="enable-bootstrap-provider-services",
                summary={
                    "services": [
                        "serviceusage.googleapis.com",
                        "storage.googleapis.com",
                        "cloudresourcemanager.googleapis.com",
                    ]
                },
            )
        if context.stage["stage_id"] == "generation-publish":
            return ActionProposal(
                action="publish-initial-registration-generation",
                summary={
                    "generation": 1,
                    "generation_digest": "sha256:" + "b" * 64,
                },
            )
        if context.stage["stage_id"] == "runtime-activation":
            return ActionProposal(
                action="activate-source-bound-shared-edge-runtime",
                summary={
                    "generation": 2,
                    "revision_name": "app-platform-edge-g2-current",
                },
            )
        return ActionProposal(
            action="publish-immutable-image",
            summary={
                "image": "us-west1-docker.pkg.dev/example/edge@sha256:" + "a" * 64,
                "identity": "ap-stg-platform-apply@example.iam.gserviceaccount.com",
            },
        )

    def execute_action(self, context: StageContext, action: object) -> None:
        self.executed_actions.append(action)

    def readback_action(self, context: StageContext) -> StageReadback:
        self.action_readbacks.append(context)
        if context.stage["stage_id"] == "bootstrap-services":
            return StageReadback(
                matched=True,
                outputs=(),
            )
        if context.stage["stage_id"] == "generation-publish":
            return StageReadback(
                matched=True,
                outputs=(("registration-generation-reference", "verified-generation"),),
            )
        if context.stage["stage_id"] == "runtime-activation":
            return StageReadback(
                matched=True,
                outputs=(("active-runtime-binding", "verified-runtime"),),
            )
        return StageReadback(
            matched=True,
            outputs=(("shared-edge-image-digest", self.published_image_digest),),
        )

    def prepare_manual_checkpoint(self, context: StageContext) -> ManualCheckpoint:
        self.manual_preparations.append(context)
        stage_id = str(context.stage["stage_id"])
        if stage_id == "oauth-configuration":
            return ManualCheckpoint(
                checkpoint="provider-console",
                instructions=(
                    ("project_id", "comfforts-platform-non-prod"),
                    (
                        "branding_console_url",
                        "https://console.cloud.google.com/auth/branding?"
                        "project=comfforts-platform-non-prod",
                    ),
                    (
                        "clients_console_url",
                        "https://console.cloud.google.com/auth/clients?"
                        "project=comfforts-platform-non-prod",
                    ),
                    (
                        "oauth_store_console_url",
                        "https://console.cloud.google.com/security/secret-manager/"
                        "secret/app-platform-edge-oauth/versions?"
                        "project=comfforts-platform-non-prod",
                    ),
                    ("application_name", "Comfforts Apps Staging"),
                    ("application_type", "Web application"),
                    ("audience", "External"),
                    ("publishing_status", "Testing"),
                    ("support_email", "operator@example.com"),
                    ("homepage_url", "https://apps-staging.comfforts.com"),
                    ("authorized_domain", "comfforts.com"),
                    ("authorized_origin", "https://apps-staging.comfforts.com"),
                    ("redirect_uri", "https://apps-staging.comfforts.com/oauth/callback"),
                    (
                        "oauth_store_target",
                        "projects/example/secrets/oauth-client",
                    ),
                ),
            )
        return ManualCheckpoint(
            checkpoint="external-dns",
            instructions=(
                ("provider", "Squarespace"),
                ("dns_console_url", "https://account.squarespace.com/domains"),
                ("dns_zone", "comfforts.com"),
                ("record_type", "A"),
                ("record_name", "apps-staging"),
                ("hostname", dict(context.inputs)["shared-edge.hostname"]),
                ("address", dict(context.inputs)["shared-edge.reserved-address"]),
                ("record_status", "reconcile"),
                ("ttl_seconds", "300"),
            ),
        )

    def verify_manual_checkpoint(
        self,
        context: StageContext,
        attempt: int,
        supplied_inputs: tuple[tuple[str, str], ...],
    ) -> CheckpointVerification:
        self.manual_verifications.append((context, attempt, supplied_inputs))
        outcome = (
            self.checkpoint_outcomes.pop(0)
            if self.checkpoint_outcomes
            else "succeeded"
        )
        if outcome == "waiting":
            return CheckpointVerification(
                outcome="waiting",
                blockers=("DNS_PROPAGATION_PENDING",),
            )
        if outcome == "failed":
            return CheckpointVerification(
                outcome="failed",
                blockers=("CHECKPOINT_READBACK_MISMATCH",),
            )
        stage_id = str(context.stage["stage_id"])
        if stage_id == "oauth-configuration":
            supplied = dict(supplied_inputs)
            return CheckpointVerification(
                outcome="succeeded",
                outputs=(
                    ("oauth-client-id", supplied["oauth-client-id"]),
                    ("oauth-secret-version", "projects/example/secrets/oauth-client/versions/1"),
                ),
                acknowledgement="operator-attested",
            )
        return CheckpointVerification(
            outcome="succeeded",
            outputs=(),
            acknowledgement="provider-verified",
        )


class PlatformDeploymentTest(unittest.TestCase):
    def _executor(
        self,
        root: Path,
        *,
        terminal: FakeTerminal | None = None,
        commands: FakeCommands | None = None,
        waiter: FakeWaiter | None = None,
    ) -> tuple[DeploymentExecutor, FakeTerminal, FakeCommands]:
        root.mkdir(mode=0o700)
        selected_terminal = terminal or FakeTerminal()
        selected_commands = commands or FakeCommands(root)
        return (
            DeploymentExecutor(
                root,
                selected_terminal,
                selected_commands,
                waiter=waiter,
            ),
            selected_terminal,
            selected_commands,
        )

    def _lifecycle_operator(
        self,
        state_root: Path,
        terminal: FakeTerminal,
        executor: DeploymentExecutor,
        *,
        git: FakeGit | None = None,
        artifact_retention: ArtifactRetentionCheckpoint | None = None,
        source_authority: str = "accepted",
    ) -> LifecycleOperator:
        """Build the complete deployment state machine using injected deterministic adapters."""

        return LifecycleOperator(
            OperatorAdapters(
                git=git or FakeGit(),
                github=FakeDiscovery(
                    "github",
                    (("repository", "comfforts/apps-platform"),),
                ),
                gcp=FakeDiscovery(
                    "gcp",
                    (
                        ("project_id", "comfforts-platform-non-prod"),
                        ("project_number", "455651441682"),
                        ("region", "us-west1"),
                    ),
                ),
                terraform=FakeTerraform(),
                dns=FakeDiscovery(
                    "dns",
                    (
                        ("provider_class", "squarespace-v1"),
                        ("hostname", "apps-staging.comfforts.com"),
                    ),
                ),
                terminal=terminal,
                filesystem=LocalFilesystem(PROJECT_ROOT, state_root),
                clock=FixedClock(),
                executor=executor,
                artifact_retention=artifact_retention,
            ),
            source_authority=source_authority,
        )

    def test_exact_private_plan_is_policy_checked_confirmed_applied_and_read_back(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executor, terminal, commands = self._executor(Path(directory) / "work")

            result = executor.execute(
                _context("foundation", ("foundation-reference", "oauth-secret-container"))
            )

        self.assertEqual(result.outcome, "succeeded")
        self.assertRegex(result.plan_digest or "", r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(result.outputs[0], ("foundation-reference", "verified-foundation"))
        self.assertEqual(len(commands.planned), 1)
        self.assertEqual(len(commands.applied), 1)
        self.assertEqual(len(commands.readbacks), 1)
        applied_request, applied_plan = commands.applied[0]
        self.assertIs(applied_request, commands.planned[0])
        self.assertRegex(applied_plan.saved_plan_digest, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(applied_plan.policy_digest, result.plan_digest)
        self.assertEqual(
            terminal.confirmations[0][1],
            "yes",
        )
        displayed = "\n".join(terminal.messages)
        self.assertIn(result.plan_digest or "", displayed)
        self.assertIn('"phase": "platform-foundation"', displayed)
        self.assertNotIn("private saved plan", displayed)
        self.assertNotIn(str(applied_plan.saved_plan_path), displayed)

    def test_no_change_plan_skips_confirmation_and_apply_but_requires_readback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root, actions=())
            terminal = FakeTerminal([])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context("bootstrap", ("backend-reference",))
            )

        self.assertEqual(result.outcome, "succeeded")
        self.assertEqual(terminal.confirmations, [])
        self.assertEqual(commands.applied, [])
        self.assertEqual(len(commands.readbacks), 1)

    def test_deployment_check_plans_and_reads_without_confirmation_or_apply(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root)
            terminal = FakeTerminal([])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.check(
                _context("bootstrap", ("backend-reference",))
            )

            self.assertEqual(result.outcome, "would-change")
            self.assertRegex(result.plan_digest or "", r"^sha256:[0-9a-f]{64}$")
            self.assertEqual(result.outputs, (("backend-reference", "verified-backend"),))
            self.assertEqual(commands.applied, [])
            self.assertEqual(terminal.confirmations, [])
            self.assertEqual(len(commands.readbacks), 1)
            self.assertEqual(list(root.glob("*.tfplan")), [])

    def test_deployment_check_preserves_specific_readback_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                actions=(),
                readback_error="TERRAFORM_OUTPUT_PHASE_MISMATCH",
            )
            executor = DeploymentExecutor(root, FakeTerminal([]), commands)

            result = executor.check(
                _context(
                    "shared-edge",
                    ("edge-reference", "hostname", "reserved-address"),
                )
            )

        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(
            result.blockers,
            ("TERRAFORM_OUTPUT_PHASE_MISMATCH",),
        )

    def test_deployment_check_classifies_foundation_readback_drift_as_reconciliation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                actions=(),
                readback_error="FOUNDATION_READBACK_INVALID",
            )
            executor = DeploymentExecutor(root, FakeTerminal([]), commands)

            result = executor.check(
                _context(
                    "foundation",
                    ("foundation-reference", "oauth-secret-container"),
                )
            )

        self.assertEqual(result.outcome, "would-change")
        self.assertEqual(result.blockers, ("FOUNDATION_READBACK_INVALID",))

    def test_deployment_check_passes_matching_runtime_activation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root)
            executor = DeploymentExecutor(root, FakeTerminal([]), commands)

            result = executor.check(
                _context("runtime-activation", ("active-runtime-binding",))
            )

        self.assertEqual(result.outcome, "pass")
        self.assertEqual(
            result.outputs,
            (("active-runtime-binding", "verified-runtime"),),
        )

    def test_state_forget_is_a_real_apply_change(self) -> None:
        self.assertTrue(
            DeploymentExecutor._requires_apply(
                {"changes": [{"actions": ["forget"]}]}
            )
        )

    def test_policy_refusal_never_confirms_applies_or_reads_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root, wrong_project=True)
            terminal = FakeTerminal([])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context(
                    "shared-edge",
                    ("edge-reference", "hostname", "reserved-address"),
                )
            )

        self.assertEqual(result.outcome, "failed")
        self.assertIn("PROJECT_MISMATCH", result.blockers)
        self.assertEqual(terminal.confirmations, [])
        self.assertEqual(commands.applied, [])
        self.assertEqual(commands.readbacks, [])

    def test_policy_refusal_displays_only_safe_resource_details(self) -> None:
        class ProhibitedResourceCommands(FakeCommands):
            def create_terraform_plan(
                self,
                context: StageContext,
                request: object,
            ) -> TerraformPlanArtifact:
                artifact = super().create_terraform_plan(context, request)
                change = artifact.observation["changes"][0]  # type: ignore[index]
                change["resource_type"] = "google_dns_record_set"
                change["address"] = "module.unexpected.google_dns_record_set.edge"
                return artifact

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = ProhibitedResourceCommands(root)
            terminal = FakeTerminal([])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context(
                    "shared-edge",
                    ("edge-reference", "hostname", "reserved-address"),
                )
            )

        displayed = "\n".join(terminal.messages)
        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.blockers, ("RESOURCE_PROHIBITED",))
        self.assertIn("PLAN POLICY ERROR\n[", displayed)
        self.assertIn('"resource_type": "google_dns_record_set"', displayed)
        self.assertIn(
            '"address": "module.unexpected.google_dns_record_set.edge"',
            displayed,
        )
        self.assertIn('"actions": [', displayed)
        self.assertNotIn("private saved plan", displayed)
        self.assertEqual(terminal.confirmations, [])
        self.assertEqual(commands.applied, [])
        self.assertEqual(commands.readbacks, [])

    def test_declined_confirmation_cancels_without_apply_or_readback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root)
            terminal = FakeTerminal(approvals=[False])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context("foundation", ("foundation-reference", "oauth-secret-container"))
            )

        self.assertEqual(result.outcome, "cancelled")
        self.assertEqual(result.blockers, ("PLAN_NOT_CONFIRMED",))
        self.assertEqual(commands.applied, [])
        self.assertEqual(commands.readbacks, [])

    def test_protected_signing_key_ring_taint_is_confirmed_repaired_and_replanned(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                plan_errors=["TERRAFORM_PROTECTED_SIGNING_KEY_RING_TAINTED"],
            )
            terminal = FakeTerminal(approvals=[True, True])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context(
                    "foundation",
                    ("foundation-reference", "oauth-secret-container"),
                )
            )

        self.assertEqual(result.outcome, "succeeded")
        self.assertEqual(len(commands.planned), 2)
        self.assertEqual(len(commands.recovered_taints), 1)
        self.assertEqual(len(commands.applied), 1)
        self.assertIn("Clear only its Terraform taint marker", terminal.confirmations[0][0])
        self.assertIn(commands.recovered_taints[0], "\n".join(terminal.messages))

    def test_declined_signing_key_ring_recovery_preserves_tainted_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                plan_errors=["TERRAFORM_PROTECTED_SIGNING_KEY_RING_TAINTED"],
            )
            terminal = FakeTerminal(approvals=[False])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context(
                    "foundation",
                    ("foundation-reference", "oauth-secret-container"),
                )
            )

        self.assertEqual(result.outcome, "cancelled")
        self.assertEqual(
            result.blockers,
            ("TERRAFORM_PROTECTED_RESOURCE_RECOVERY_NOT_CONFIRMED",),
        )
        self.assertEqual(commands.recovered_taints, [])
        self.assertEqual(commands.applied, [])

    def test_apply_failure_and_readback_discrepancy_stop_the_stage(self) -> None:
        cases = {
            "apply": (
                DeploymentCommandError(
                    "TERRAFORM_APPLY_INVALID_ARGUMENT",
                    diagnostic={
                        "diagnostic_digest": "sha256:" + "b" * 64,
                        "diagnostic_path": (
                            "/private/operator/diagnostics/staging/"
                            "failure/stderr.log"
                        ),
                        "http_status": 400,
                        "operation": "creating Budget",
                        "resource_address": (
                            "module.platform_controls.google_billing_budget."
                            "qualification[0]"
                        ),
                    },
                ),
                True,
                "TERRAFORM_APPLY_INVALID_ARGUMENT",
            ),
            "readback": (None, False, "TERRAFORM_READBACK_MISMATCH"),
        }
        for label, (apply_error, matches, blocker) in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "work"
                root.mkdir(mode=0o700)
                commands = FakeCommands(
                    root,
                    apply_error=apply_error,
                    readback_matches=matches,
                )
                terminal = FakeTerminal()
                executor = DeploymentExecutor(root, terminal, commands)

                result = executor.execute(
                    _context("foundation", ("foundation-reference", "oauth-secret-container"))
                )

                self.assertEqual(result.outcome, "failed")
                self.assertIn(blocker, result.blockers)
                if label == "apply":
                    displayed = "\n".join(terminal.messages)
                    self.assertIn("TERRAFORM APPLY ERROR\n{", displayed)
                    self.assertIn('"http_status": 400', displayed)
                    self.assertIn(
                        '"resource_address": '
                        '"module.platform_controls.google_billing_budget.'
                        'qualification[0]"',
                        displayed,
                    )
                    self.assertIn(
                        "Private Terraform diagnostics may contain sensitive",
                        displayed,
                    )

    def test_plan_failure_reports_safe_operator_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                plan_errors=["TERRAFORM_STATE_LOCKED"],
            )
            terminal = FakeTerminal([])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context(
                    "foundation",
                    ("foundation-reference", "oauth-secret-container"),
                )
            )

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.blockers, ("TERRAFORM_STATE_LOCKED",))
        self.assertIn(
            "Terraform plan blocker TERRAFORM_STATE_LOCKED:",
            "\n".join(terminal.messages),
        )

    def test_plan_failure_reports_private_diagnostic_reference_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                plan_errors=[
                    DeploymentCommandError(
                        "TERRAFORM_PLAN_FAILED_UNKNOWN",
                        diagnostic={
                            "diagnostic_digest": "sha256:" + "a" * 64,
                            "diagnostic_path": (
                                "/private/operator/diagnostics/staging/"
                                "failure/stderr.log"
                            ),
                        },
                    )
                ],
            )
            terminal = FakeTerminal([])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context(
                    "foundation",
                    ("foundation-reference", "oauth-secret-container"),
                )
            )

        displayed = "\n".join(terminal.messages)
        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.blockers, ("TERRAFORM_PLAN_FAILED_UNKNOWN",))
        self.assertIn("TERRAFORM PLAN ERROR\n{", displayed)
        self.assertIn('"diagnostic_digest": "sha256:', displayed)
        self.assertIn('"diagnostic_path": "/private/operator/', displayed)
        self.assertIn(
            "Private Terraform diagnostics may contain sensitive",
            displayed,
        )

    def test_saved_plan_must_be_private_and_bounded(self) -> None:
        class UnsafeCommands(FakeCommands):
            def create_terraform_plan(
                self,
                context: StageContext,
                request: object,
            ) -> TerraformPlanArtifact:
                artifact = super().create_terraform_plan(context, request)
                os.chmod(artifact.saved_plan_path, 0o644)
                return artifact

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = UnsafeCommands(root)
            executor = DeploymentExecutor(root, FakeTerminal([]), commands)

            result = executor.execute(
                _context("bootstrap", ("backend-reference",))
            )

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.blockers, ("SAVED_PLAN_NOT_PRIVATE",))
        self.assertEqual(commands.applied, [])

    def test_production_refuses_before_any_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root)
            executor = DeploymentExecutor(root, FakeTerminal([]), commands)
            context = _context(
                "bootstrap",
                ("backend-reference",),
            )
            context = StageContext(
                environment="production",
                source_revision=context.source_revision,
                specification_digest=context.specification_digest,
                stage=context.stage,
                inputs=context.inputs,
            )

            result = executor.execute(context)

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.blockers, ("OWNERSHIP_TRANSFER_REQUIRED",))
        self.assertEqual(commands.planned, [])
        self.assertEqual(commands.applied, [])
        self.assertEqual(commands.readbacks, [])

    def test_terminal_receives_only_canonical_redacted_plan_summary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executor, terminal, _ = self._executor(Path(directory) / "work")

            executor.execute(
                _context("foundation", ("foundation-reference", "oauth-secret-container"))
            )

        self.assertTrue(terminal.messages[0].startswith("PLAN\n{\n  \"changes\":"))
        summary = json.loads(terminal.messages[0].removeprefix("PLAN\n"))
        self.assertEqual(summary["phase"], "platform-foundation")
        self.assertNotIn("before", summary)
        self.assertNotIn("after", summary)

    def test_read_only_preflight_and_final_readback_close_only_on_exact_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executor, _, commands = self._executor(Path(directory) / "work")

            preflight = executor.execute(
                _context("preflight", ())
            )
            final = executor.execute(
                _context("readback", ())
            )

        self.assertEqual(preflight.outcome, "succeeded")
        self.assertEqual(final.outcome, "succeeded")
        commands.stage_readback_matches = False

    def test_image_publication_uses_digest_bound_action_confirmation_and_readback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executor, terminal, commands = self._executor(Path(directory) / "work")

            result = executor.execute(
                _context("image-publish", ("shared-edge-image-digest",))
            )

        self.assertEqual(result.outcome, "succeeded")
        self.assertRegex(result.plan_digest or "", r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(len(commands.executed_actions), 1)
        self.assertEqual(len(commands.action_readbacks), 1)
        self.assertEqual(
            terminal.confirmations[0][1],
            "yes",
        )
        self.assertTrue(
            terminal.messages[0].startswith("ACTION\n{\n  \"action\":")
        )
        self.assertIn("publish-immutable-image", "\n".join(terminal.messages))

    def test_bootstrap_service_readback_displays_verified_services(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executor, terminal, _ = self._executor(Path(directory) / "work")

            result = executor.execute(_context("bootstrap-services", ()))

        self.assertEqual(result.outcome, "succeeded")
        readback = next(
            message for message in terminal.messages if message.startswith("READBACK\n")
        )
        self.assertEqual(
            json.loads(readback.removeprefix("READBACK\n")),
            {
                "services": [
                    {
                        "name": "serviceusage.googleapis.com",
                        "state": "enabled",
                    },
                    {"name": "storage.googleapis.com", "state": "enabled"},
                    {
                        "name": "cloudresourcemanager.googleapis.com",
                        "state": "enabled",
                    },
                ],
                "stage": "bootstrap-services",
            },
        )

    def test_oauth_checkpoint_displays_exact_values_pauses_and_never_receives_a_secret(self) -> None:
        """Declining reuse opens the three existing setup checkpoints in order."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            terminal = FakeTerminal(approvals=[False])
            commands = FakeCommands(root)
            launcher = FakeCheckpointPageLauncher()
            executor = DeploymentExecutor(
                root,
                terminal,
                commands,
                checkpoint_page_launcher=launcher,
            )

            result = executor.execute(
                _context(
                    "oauth-configuration",
                    ("oauth-client-id", "oauth-secret-version"),
                )
            )

        self.assertEqual(result.outcome, "succeeded")
        self.assertEqual(result.manual_acknowledgement, "operator-attested")
        self.assertEqual(
            terminal.confirmations,
            [("Reuse the existing OAuth branding, Web client, and Secret Manager version? [y/N] ", "yes")],
        )
        self.assertEqual(len(terminal.pauses), 3)
        self.assertIn("step 1 of 3", terminal.pauses[0])
        self.assertIn("step 2 of 3", terminal.pauses[1])
        self.assertIn("step 3 of 3", terminal.pauses[2])
        transcript = "\n".join([*terminal.messages, *terminal.pauses])
        checkpoint = next(
            message for message in terminal.messages if message.startswith("CHECKPOINT\n")
        )
        self.assertEqual(
            json.loads(checkpoint.removeprefix("CHECKPOINT\n"))["checkpoint"],
            "provider-console",
        )
        self.assertIn("OAUTH STEP 1 OF 3: Review application branding", transcript)
        self.assertIn("OAUTH STEP 2 OF 3: Review the Web OAuth client", transcript)
        self.assertIn(
            "OAUTH STEP 3 OF 3: Verify the OAuth client secret in Secret Manager",
            transcript,
        )
        self.assertIn("Application type: Web application", transcript)
        self.assertIn("Audience: External", transcript)
        self.assertIn("Publishing status for staging: Testing", transcript)
        self.assertIn("add every Google account that will test staging", transcript)
        self.assertIn("Consumer Google and Google Workspace accounts", transcript)
        self.assertIn("exactly one ENABLED version", transcript)
        self.assertIn("Do not create a second secret", transcript)
        self.assertIn("accepts only the client ID", transcript)
        self.assertIn("Comfforts Apps Staging", transcript)
        self.assertIn("existing Secret Manager target", transcript)
        self.assertNotIn("client_secret", transcript)
        self.assertEqual(len(launcher.opened), 3)
        self.assertIn("/auth/branding?", launcher.opened[0])
        self.assertIn("/auth/clients?", launcher.opened[1])
        self.assertIn("/security/secret-manager/", launcher.opened[2])
        self.assertEqual(
            terminal.questions,
            ["Paste the OAuth client ID (never the client secret): "],
        )
        self.assertEqual(
            commands.manual_verifications[0][2],
            (("oauth-client-id", "verified-client-id.apps.googleusercontent.com"),),
        )
        self.assertEqual(len(commands.manual_verifications), 1)

    def test_oauth_reuse_skips_setup_pages_and_still_checks_readback(self) -> None:
        """Reuse closes only after normal OAuth readback, without browser or setup pauses."""

        for outcome in ("succeeded", "failed"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "work"
                root.mkdir(mode=0o700)
                terminal = FakeTerminal(approvals=[True])
                commands = FakeCommands(root, checkpoint_outcomes=[outcome])
                launcher = FakeCheckpointPageLauncher()
                executor = DeploymentExecutor(
                    root, terminal, commands, checkpoint_page_launcher=launcher,
                )
                context = _context("oauth-configuration", ("oauth-client-id", "oauth-secret-version"))

                result = executor.execute(context)

                self.assertEqual(result.outcome, outcome)
                self.assertEqual(launcher.opened, [])
                self.assertEqual(terminal.pauses, [])
                self.assertEqual(
                    terminal.questions,
                    ["Paste the existing OAuth client ID (never the client secret): "],
                )
                self.assertEqual(
                    commands.manual_verifications,
                    [(context, 1, (("oauth-client-id", "verified-client-id.apps.googleusercontent.com"),))],
                )
                if outcome == "succeeded":
                    self.assertEqual(result.manual_acknowledgement, "operator-attested")
                else:
                    self.assertEqual(result.blockers, ("CHECKPOINT_READBACK_MISMATCH",))

    def test_dns_checkpoint_polls_authoritative_and_recursive_readback_with_a_bound(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                checkpoint_outcomes=["waiting", "waiting", "succeeded"],
            )
            terminal = FakeTerminal()
            waiter = FakeWaiter()
            launcher = FakeCheckpointPageLauncher()
            executor = DeploymentExecutor(
                root,
                terminal,
                commands,
                waiter=waiter,
                checkpoint_page_launcher=launcher,
            )
            context = _context("external-dns", ())
            context = StageContext(
                environment=context.environment,
                source_revision=context.source_revision,
                specification_digest=context.specification_digest,
                stage=context.stage,
                inputs=(
                    ("shared-edge.hostname", "apps-staging.comfforts.com"),
                    ("shared-edge.reserved-address", "192.0.2.10"),
                ),
            )

            result = executor.execute(context)

        self.assertEqual(result.outcome, "succeeded")
        self.assertEqual(result.manual_acknowledgement, "provider-verified")
        self.assertEqual(waiter.delays, [10, 10])
        self.assertEqual(
            [attempt for _, attempt, _ in commands.manual_verifications],
            [1, 2, 3],
        )
        transcript = "\n".join(terminal.messages)
        self.assertIn("MANUAL ACTION REQUIRED: Reconcile the external DNS record", transcript)
        self.assertIn("Open Squarespace DNS management", transcript)
        self.assertIn("Add or update only this record", transcript)
        self.assertIn("EXTERNAL DNS VERIFIED", transcript)
        self.assertEqual(launcher.opened, ["https://account.squarespace.com/domains"])
        self.assertIn("apps-staging.comfforts.com", transcript)
        self.assertIn("192.0.2.10", transcript)

    def test_dns_poll_exhaustion_is_truthful_waiting_not_success(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root, checkpoint_outcomes=["waiting"] * 12)
            executor = DeploymentExecutor(
                root,
                FakeTerminal(),
                commands,
                waiter=FakeWaiter(),
            )
            context = _context("external-dns", ())
            context = StageContext(
                environment=context.environment,
                source_revision=context.source_revision,
                specification_digest=context.specification_digest,
                stage=context.stage,
                inputs=(
                    ("shared-edge.hostname", "apps-staging.comfforts.com"),
                    ("shared-edge.reserved-address", "192.0.2.10"),
                ),
            )

            result = executor.execute(context)

        self.assertEqual(result.outcome, "waiting")
        self.assertIn("CHECKPOINT_POLL_EXHAUSTED", result.blockers)
        self.assertEqual(len(commands.manual_verifications), 12)

    def test_dns_checkpoint_reports_existing_verified_record_without_creation_language(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root)
            terminal = FakeTerminal()
            launcher = FakeCheckpointPageLauncher()
            executor = DeploymentExecutor(
                root,
                terminal,
                commands,
                checkpoint_page_launcher=launcher,
            )
            context = _context("external-dns", ())
            context = StageContext(
                environment=context.environment,
                source_revision=context.source_revision,
                specification_digest=context.specification_digest,
                stage=context.stage,
                inputs=(
                    ("shared-edge.hostname", "apps-staging.comfforts.com"),
                    ("shared-edge.reserved-address", "192.0.2.10"),
                ),
            )
            original = commands.prepare_manual_checkpoint

            def prepared(selected: StageContext) -> ManualCheckpoint:
                checkpoint = original(selected)
                return ManualCheckpoint(
                    checkpoint.checkpoint,
                    tuple(
                        (name, "verified" if name == "record_status" else value)
                        for name, value in checkpoint.instructions
                    ),
                )

            commands.prepare_manual_checkpoint = prepared  # type: ignore[method-assign]

            result = executor.execute(context)

        transcript = "\n".join(terminal.messages)
        self.assertEqual(result.outcome, "succeeded")
        self.assertIn("EXTERNAL DNS RECORD ALREADY VERIFIED", transcript)
        self.assertNotIn("Create the external DNS record", transcript)
        self.assertIn("No DNS change is required", transcript)

    def test_tls_readiness_is_bounded_and_closes_only_after_provider_readback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(
                root,
                terraform_readiness=[False, False, True],
            )
            waiter = FakeWaiter()
            terminal = FakeTerminal()
            executor = DeploymentExecutor(
                root,
                terminal,
                commands,
                waiter=waiter,
            )

            result = executor.execute(
                _context("tls-readiness", ("certificate-reference",))
            )

        self.assertEqual(result.outcome, "succeeded")
        self.assertEqual(waiter.delays, [30, 30])
        self.assertEqual(len(commands.readbacks), 3)
        self.assertIn(
            "Managed certificate is still provisioning (attempt 1 of 120)",
            "\n".join(terminal.messages),
        )

    def test_tls_readiness_waits_for_one_hour_before_returning_waiting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = FakeCommands(root, terraform_readiness=[False] * 120)
            waiter = FakeWaiter()
            terminal = FakeTerminal()
            executor = DeploymentExecutor(root, terminal, commands, waiter=waiter)

            result = executor.execute(
                _context("tls-readiness", ("certificate-reference",))
            )

        self.assertEqual(result.outcome, "waiting")
        self.assertEqual(len(commands.readbacks), 120)
        self.assertEqual(waiter.delays, [30] * 119)
        self.assertIn("TERRAFORM_READINESS_PENDING", result.blockers)
        self.assertIn(
            "Certificate is still provisioning after 60 minutes",
            "\n".join(terminal.messages),
        )

    def test_prohibited_checkpoint_or_action_material_is_never_displayed(self) -> None:
        class UnsafeActionCommands(FakeCommands):
            def prepare_action(self, context: StageContext) -> ActionProposal:
                return ActionProposal(
                    action="publish-immutable-image",
                    summary={"credential": "must-not-appear"},
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir(mode=0o700)
            commands = UnsafeActionCommands(root)
            terminal = FakeTerminal([])
            executor = DeploymentExecutor(root, terminal, commands)

            result = executor.execute(
                _context("image-publish", ("shared-edge-image-digest",))
            )

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.blockers, ("PROHIBITED_ACTION_MATERIAL",))
        self.assertEqual(terminal.messages, [])
        self.assertEqual(terminal.confirmations, [])

    def test_complete_first_deployment_transcript_and_no_change_are_truthful(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            working_root = base / "work"
            working_root.mkdir(mode=0o700)
            state_root = base / "state"
            terminal = FakeTerminal(
                approvals=[True] * 6 + [False] + [True] * 3,
            )
            commands = FakeCommands(working_root)
            executor = DeploymentExecutor(
                working_root,
                terminal,
                commands,
                waiter=FakeWaiter(),
            )
            operator = self._lifecycle_operator(
                state_root,
                terminal,
                executor,
            )
            prepared = operator.prepare("staging")
            assert prepared.specification_digest is not None

            deployed = operator.execute("staging", prepared.specification_digest)
            call_counts = (
                len(commands.planned),
                len(commands.executed_actions),
                len(commands.manual_preparations),
            )
            unchanged = operator.execute("staging", prepared.specification_digest)

        self.assertEqual(deployed.outcome, "succeeded")
        assert deployed.progress is not None
        self.assertEqual(
            [entry["stage_id"] for entry in deployed.progress["completed"]],
            [
                "preflight",
                "bootstrap-services",
                "bootstrap",
                "foundation",
                "image-publish",
                "generation-publish",
                "oauth-configuration",
                "shared-edge",
                "runtime-activation",
                "external-dns",
                "tls-readiness",
                "readback",
            ],
        )
        self.assertEqual(call_counts, (4, 4, 2))
        self.assertEqual(unchanged.outcome, "unchanged")
        self.assertEqual(
            (
                len(commands.planned),
                len(commands.executed_actions),
                len(commands.manual_preparations),
            ),
            call_counts,
        )
        transcript = "\n".join(
            [
                *(prompt for prompt, _ in terminal.confirmations),
                *terminal.messages,
                *terminal.pauses,
            ]
        )
        self.assertIn("Comfforts Apps Staging", transcript)
        self.assertIn("apps-staging.comfforts.com", transcript)
        self.assertNotIn("oauth_client_secret", transcript)

    def test_first_platform_deploy_acquires_the_lock_between_bootstrap_and_foundation(self) -> None:
        """Bootstrap can create the bucket, but protected stages need its shared lease."""

        for pending in (False, True):
            with self.subTest(pending=pending), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                store = _MemoryStore()
                coordinator = StagingRegistryCoordinator(store, (_EDGE, _FIXTURE))
                if pending:
                    with coordinator.acquire("cleanup", _FIXTURE) as lease:
                        lease.arm_restoration()

                observed = []

                class Commands(FakeCommands):
                    """Record which lease was present for each fake Terraform apply."""

                    def apply_terraform_plan(self, request, plan):
                        observed.append((request.phase, store.read().lock.operation))
                        super().apply_terraform_plan(request, plan)

                work = root / "work"
                terminal = FakeTerminal(approvals=[True] * 10)
                executor, _, _ = self._executor(work, terminal=terminal, commands=Commands(work))
                operator = self._lifecycle_operator(root / "state", terminal, executor)
                prepared = operator.prepare("staging")
                assert prepared.specification_digest is not None
                with coordinator.protect_workflow(_EDGE, deferred=True):
                    if pending:
                        with self.assertRaisesRegex(RegistryCoordinationError, "^RETENTION_LOCK_RESTORATION_PENDING$"):
                            operator.execute("staging", prepared.specification_digest)
                        self.assertEqual([phase for phase, _ in observed], ["bootstrap"])
                    else:
                        self.assertEqual(operator.execute("staging", prepared.specification_digest).outcome, "succeeded")
                        self.assertEqual(observed[0], ("bootstrap", None))
                        self.assertTrue(all(operation == "protected-change" for _, operation in observed[1:]))
                        self.assertEqual(store.read().lock.operation, "protected-change")
                if not pending:
                    self.assertEqual(store.read().lock, RegistryLock())

    def test_platform_deploy_stops_after_publication_when_registry_recovery_is_pending(self) -> None:
        """Keep the image checkpoint resumable and skip every later provider mutation."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            terminal = FakeTerminal(approvals=[True] * 9)
            executor, _, commands = self._executor(root / "work", terminal=terminal)

            class Checkpoint:
                def review(self, request, read_history):
                    self_request = read_history()
                    assert self_request.progress_digest is not None and request.image_reference is not None
                    return RetentionPreview(
                        request.image_reference.split("@")[0],
                        cleanup=ImageCleanupResult("restoration-pending", "RETENTION_CLEANUP_RESTORATION_PENDING"),
                    )

            operator = self._lifecycle_operator(root / "state", terminal, executor, artifact_retention=Checkpoint())
            prepared = operator.prepare("staging")
            self.assertIsNotNone(prepared.specification_digest)
            result = operator.execute("staging", prepared.specification_digest)
        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(result.blockers, ("RETENTION_CLEANUP_RESTORATION_PENDING",))
        self.assertEqual([context.stage["stage_id"] for context in commands.action_readbacks][-1], "image-publish")
        self.assertEqual(result.progress["active_stage"], "generation-publish")

    def test_retention_checkpoint_runs_after_closed_image_on_deploy_resume_and_reuse(self) -> None:
        """Interrupt before generation publication, then review again without publishing twice."""

        observed = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            working_root = root / "work"
            terminal = FakeTerminal(approvals=[True] * 10)
            executor, _, commands = self._executor(working_root, terminal=terminal)

            class Checkpoint:
                """Observe persisted image-stage ordering and interrupt the first review."""

                def review(self, request, read_history):
                    """Verify the persisted closed image and record read-only call ordering."""

                    path = root / "state/environments/staging/current-progress.v1.json"
                    progress = json.loads(path.read_bytes())
                    completed = tuple(item["stage_id"] for item in progress["completed"])
                    observed.append((request, completed, read_history(), len(commands.executed_actions)))
                    if len(observed) == 1:
                        raise OperatorInterrupted

            operator = self._lifecycle_operator(root / "state", terminal, executor, artifact_retention=Checkpoint())
            prepared = operator.prepare("staging")
            self.assertIsNotNone(prepared.specification_digest)
            interrupted = operator.execute("staging", prepared.specification_digest)
            standalone = operator.read_retention_deployment_history("staging")
            publication = operator.read_image_publication_history("staging")
            resumed = operator.execute("staging", prepared.specification_digest)
            unchanged = operator.execute("staging", prepared.specification_digest)

        self.assertEqual((interrupted.outcome, resumed.outcome, unchanged.outcome), ("interrupted", "succeeded", "unchanged"))
        self.assertEqual(resumed.progress_digest, unchanged.progress_digest)
        self.assertEqual(len(observed), 3)
        self.assertEqual(observed[0][0], observed[1][0])
        self.assertEqual(observed[1][0], observed[2][0])
        self.assertEqual(observed[0][1][-1], "image-publish")
        self.assertIsNotNone(standalone.in_flight_image)
        self.assertEqual(publication, (standalone.in_flight_image,))
        self.assertEqual(standalone.in_flight_image.image_reference, observed[0][0].image_reference)
        self.assertEqual(standalone.progress_digest, observed[0][2].progress_digest)
        self.assertEqual(observed[1][1], observed[0][1])
        self.assertFalse(observed[1][2].runtime_expected)
        self.assertTrue(observed[2][2].runtime_expected)
        self.assertEqual(observed[0][3], observed[1][3])
        self.assertEqual([context.stage["stage_id"] for context in commands.action_readbacks].count("image-publish"), 1)

    def test_terminal_candidate_history_does_not_pin_images_for_recovery(self) -> None:
        """A completed Candidate counts as prior runtime, while recovery follows Accepted Source."""

        class CandidateGit(FakeGit):
            """Provide the admitted staging Candidate fixture."""

            def inspect(self) -> GitSnapshot:
                """Return a clean Candidate revision distinct from main."""

                return candidate_source_snapshot()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            candidate_terminal = FakeTerminal(approvals=[True] * 10)
            candidate_executor, _, _ = self._executor(root / "candidate", terminal=candidate_terminal)
            candidate = self._lifecycle_operator(
                state, candidate_terminal, candidate_executor, git=CandidateGit(), source_authority="candidate",
            )
            prepared = candidate.prepare("staging")
            self.assertIsNotNone(prepared.specification_digest)
            self.assertEqual(candidate.execute("staging", prepared.specification_digest).outcome, "succeeded")
            candidate_history = candidate.read_retention_deployment_history("staging")
            candidate_publications = candidate.read_image_publication_history("staging")
            self.assertTrue(candidate_history.runtime_expected)
            self.assertIsNone(candidate_history.recovery_image)
            self.assertIsNone(candidate_history.in_flight_image)

            accepted_terminal = FakeTerminal(approvals=[True] * 10)
            accepted_executor, _, _ = self._executor(root / "accepted", terminal=accepted_terminal)
            main = candidate_source_snapshot().main_revision
            accepted = self._lifecycle_operator(
                state, accepted_terminal, accepted_executor, git=FakeGit(revision=main),
            )
            prepared = accepted.prepare("staging")
            self.assertIsNotNone(prepared.specification_digest)
            self.assertEqual(accepted.execute("staging", prepared.specification_digest).outcome, "succeeded")
            history = accepted.read_retention_deployment_history("staging")
            self.assertTrue(history.runtime_expected)
            self.assertIsNotNone(history.recovery_image)
            self.assertEqual(history.recovery_image.source_authority, "accepted")
            self.assertEqual(history.recovery_image.source_revision, main)
            self.assertEqual(len(candidate_publications), 1)
            self.assertEqual(candidate_publications[0].source_authority, "candidate")
            self.assertEqual(
                accepted.read_image_publication_history("staging"),
                (history.recovery_image, candidate_publications[0]),
            )

    def test_retention_keeps_two_distinct_qualified_accepted_releases(self) -> None:
        """Match archived qualification to successful deployments before selecting two digests."""

        vector = PROJECT_ROOT / "contracts/lifecycle/test-vectors/valid/qualification-evidence.staging.synthetic.v1.json"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            filesystem = LocalFilesystem(PROJECT_ROOT, state)
            for order, (revision, image, qualification) in enumerate((
                ("a" * 40, "sha256:" + "1" * 64, "passing"),
                ("b" * 40, "sha256:" + "2" * 64, "passing"),
                ("c" * 40, "sha256:" + "2" * 64, "passing"),
                ("d" * 40, "sha256:" + "3" * 64, "different-progress"),
                ("e" * 40, "sha256:" + "4" * 64, "unqualified"),
            ), start=1):
                terminal = FakeTerminal(approvals=[True] * 10)
                work = root / f"work-{order}"
                commands = FakeCommands(work, published_image_digest=image)
                executor, _, _ = self._executor(work, terminal=terminal, commands=commands)
                operator = self._lifecycle_operator(state, terminal, executor, git=FakeGit(revision=revision))
                prepared = operator.prepare("staging")
                assert prepared.specification_digest is not None and prepared.specification is not None
                deployed = operator.execute("staging", prepared.specification_digest)
                self.assertEqual(deployed.outcome, "succeeded")
                final = state / f"environments/staging/progress/{prepared.specification_digest[7:]}.final.v1.json"
                os.utime(final, (order, order))
                if qualification == "unqualified":
                    continue

                evidence = json.loads(vector.read_bytes())
                evidence.update(
                    source_revision=revision,
                    profile_digest=prepared.specification["profile_digest"],
                    specification_digest=prepared.specification_digest,
                    deployment_progress_digest=deployed.progress_digest if qualification == "passing" else "sha256:" + "0" * 64,
                )
                for component in evidence["component_revisions"]:
                    if component["name"] == "shared-edge-image":
                        component["digest"] = image
                evidence_digest = lifecycle_digest(evidence, "qualification-evidence")
                filesystem.write_state(
                    f"environments/staging/qualification/evidence/{evidence_digest[7:]}.v1.json",
                    canonical_lifecycle_bytes(evidence, "qualification-evidence") + b"\n",
                    replace=False,
                )

            history = operator.read_retention_deployment_history("staging")
            self.assertEqual(
                [(release.source_revision, release.image_reference) for release in history.qualified_release_images],
                [("c" * 40, "sha256:" + "2" * 64), ("a" * 40, "sha256:" + "1" * 64)],
            )
            self.assertIsNotNone(history.recovery_image)
            self.assertEqual(history.recovery_image.source_revision, "e" * 40)

    def test_interruption_resumes_without_repeating_any_closed_mutation(self) -> None:
        @dataclass
        class InterruptOnceTerminal(FakeTerminal):
            interrupt_once: bool = True

            def pause(self, prompt: str) -> None:
                super().pause(prompt)
                if self.interrupt_once:
                    self.interrupt_once = False
                    raise OperatorInterrupted()

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            working_root = base / "work"
            working_root.mkdir(mode=0o700)
            terminal = InterruptOnceTerminal(
                approvals=[True] * 6 + [False, False] + [True] * 3,
            )
            commands = FakeCommands(working_root)
            executor = DeploymentExecutor(
                working_root,
                terminal,
                commands,
                waiter=FakeWaiter(),
            )
            operator = self._lifecycle_operator(
                base / "state",
                terminal,
                executor,
            )
            prepared = operator.prepare("staging")
            assert prepared.specification_digest is not None

            interrupted = operator.execute("staging", prepared.specification_digest)
            closed_plan_count = len(commands.planned)
            closed_action_count = len(commands.executed_actions)
            resumed = operator.execute("staging", prepared.specification_digest)
            last_closed_stage = operator.status("staging").environment_status[
                "last_closed_stage"
            ]

        self.assertEqual(interrupted.outcome, "interrupted")
        self.assertEqual(closed_plan_count, 2)
        self.assertEqual(closed_action_count, 3)
        self.assertEqual(resumed.outcome, "succeeded")
        self.assertEqual(len(commands.planned), 4)
        self.assertEqual(len(commands.executed_actions), 4)
        self.assertEqual(last_closed_stage, "readback")


if __name__ == "__main__":
    unittest.main()
