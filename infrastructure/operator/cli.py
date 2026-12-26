"""Thin command-line shell over the AP-M9 lifecycle module."""

from __future__ import annotations

import argparse
from contextlib import AbstractContextManager, ExitStack
import json
from pathlib import Path
import sys
from typing import Callable, Sequence

from contracts.lifecycle import (
    canonical_lifecycle_bytes,
    canonical_versioned_lifecycle_bytes,
    load_lifecycle_document,
    load_versioned_lifecycle_document,
    validate_versioned_lifecycle_relationships,
)
from infrastructure.operator.application_integration_check import (
    ApplicationIntegrationCheck,
    ApplicationIntegrationCheckRequest,
)
from infrastructure.operator._core import LifecycleOperator
from infrastructure.operator._interfaces import OperatorInterrupted
from infrastructure.operator.artifact_retention import RETENTION_PACKAGES, RetentionPreview
from infrastructure.operator.destruction import DestructionLifecycle
from infrastructure.operator.fixture_qualification import (
    FixtureQualificationLifecycle,
)
from infrastructure.operator.integration import (
    ApplicationIntegrationLifecycle,
    IntegrationBundleRequest,
    LifecycleChangeRequest,
    RegistrationAttachmentBinding,
    RegistrationIntent,
)
from infrastructure.operator.local import (
    LocalFilesystem,
    build_local_application_handoff,
    build_local_application_integration_check,
    build_local_destruction,
    build_local_deployment_check,
    build_local_fixture_operator,
    build_local_fixture_qualification,
    build_local_fixture_status_operator,
    build_local_integration,
    build_local_member_lifecycle,
    build_local_operator,
    build_local_project_lifecycle,
    build_local_qualification,
    protect_local_registry_references,
    recover_local_image_retention,
    review_local_image_retention,
)
from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
from infrastructure.operator.local_generation_status import LocalGenerationStatus
from infrastructure.operator.output import print_result as _print
from infrastructure.operator.member_lifecycle import PlatformMemberLifecycle
from infrastructure.operator.qualification import QualificationLifecycle
from infrastructure.operator.registry_coordination import (
    ProtectedReferenceWorkflow,
    RegistryCoordinationError,
    RegistryRecoveryResult,
    active_protected_reference_workflow,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE_DIRECTORY = PROJECT_ROOT / ".platform-operator"
_PROTECTED_REFERENCE_PACKAGES = {
    "application-handoff": "shared-edge",
    "cancel": "shared-edge",
    "deploy": "shared-edge",
    "destroy": "shared-edge",
    "detach": "shared-edge",
    "fixture-deploy": "fixture",
    "fixture-destroy": "fixture",
    "fixture-project-bootstrap": "fixture",
    "fixture-qualify": "fixture",
    "platform-connect-project": "fixture",
    "qualify": "shared-edge",
    "register": "shared-edge",
    "retire": "shared-edge",
}
_DEFERRED_REFERENCE_LOCK = {"cancel", "deploy", "fixture-project-bootstrap"}
_ReferenceWorkflowFactory = Callable[[Path, Path, str, bool], AbstractContextManager[ProtectedReferenceWorkflow]]
_APPLICATION_INTEGRATION_CHECK_GUIDANCE = {
    "APPLICATION_PROJECT_CONNECTION_MISMATCH": (
        "the application project is not attached to the exact platform Shared VPC "
        "and subnet grants; inspect and rerun platform-connect-project"
    ),
    "APPLICATION_PROJECT_NOT_FOUND": (
        "the named application project or its numeric identity could not be read"
    ),
    "APPLICATION_PROJECT_SERVICES_INCOMPLETE": (
        "the application project must enable Cloud Resource Manager, Compute, IAM, "
        "Cloud Run, and Service Usage before handoff"
    ),
    "PLATFORM_DEPLOYMENT_CHECK_INCOMPLETE": (
        "the platform readiness check is incomplete or blocked; inspect its stage "
        "results and diagnostics before application handoff"
    ),
    "APPLICATION_IDENTITY_PROJECTION_INVALID": (
        "the application-scoped bundle does not project the requested access mode, "
        "platform identity endpoints, client identifier, and application audience"
    ),
    "PLATFORM_RECONCILIATION_REQUIRED": (
        "the current platform Terraform plan would change; review and run "
        "platform-deploy before publishing the application bundle"
    ),
}


def _parser() -> argparse.ArgumentParser:
    """Define the closed operator command and argument surface."""

    parser = argparse.ArgumentParser(prog="apps-platform-operator")
    parser.add_argument(
        "operation",
        choices=(
            "application-handoff-check",
            "application-handoff",
            "application-integration-check",
            "cancel",
            "deploy",
            "deploy-check",
            "image-retention",
            "image-retention-recover",
            "detach",
            "outputs",
            "preflight",
            "prepare",
            "qualify",
            "register",
            "retire",
            "status",
            "fixture-project-bootstrap",
            "platform-connect-project",
            "destroy",
            "fixture-deploy",
            "fixture-qualify",
            "fixture-status",
            "fixture-destroy",
            "generation-status",
            "platform-member-status",
            "platform-member-identify",
            "platform-member-bootstrap-owner",
            "platform-member-add",
            "platform-member-suspend",
            "platform-member-reactivate",
            "platform-member-remove",
        ),
        help="platform lifecycle operation",
    )
    parser.add_argument(
        "--environment",
        required=True,
        choices=("production", "staging"),
    )
    parser.add_argument(
        "--state-directory",
        type=Path,
        default=DEFAULT_STATE_DIRECTORY,
        help="private ignored directory for generated lifecycle state",
    )
    parser.add_argument(
        "--source-authority",
        choices=("accepted", "candidate"),
        default="accepted",
        help="accepted main or a clean pushed staging candidate",
    )
    parser.add_argument(
        "--retention-package",
        choices=RETENTION_PACKAGES,
        help="review one staging image package (omit for both)",
    )
    parser.add_argument(
        "--preflight-mode",
        choices=("development", "operational"),
        default="operational",
        help="enforce source admission or report it as a development diagnostic",
    )
    parser.add_argument(
        "--specification-digest",
        help=(
            "optional explicit current approved deployment specification digest; "
            "default deploy discovers and reuses one automatically"
        ),
    )
    parser.add_argument("--application-id")
    parser.add_argument("--application-project-id")
    parser.add_argument(
        "--access-mode",
        choices=("authenticated", "public", "restricted"),
    )
    parser.add_argument(
        "--identity-delivery",
        choices=("none", "optional", "required"),
    )
    parser.add_argument(
        "--handoff-version",
        choices=(2, 3),
        default=2,
        type=int,
        help="explicit application-handoff contract version; defaults to V2",
    )
    parser.add_argument(
        "--catalogue-visibility",
        choices=("listed", "unlisted"),
    )
    parser.add_argument("--route-intent")
    parser.add_argument("--platform-source-revision")
    parser.add_argument("--platform-generation", type=int)
    parser.add_argument("--generation-digest")
    parser.add_argument("--integration-bundle", type=Path)
    parser.add_argument("--application-handoff-request", type=Path)
    parser.add_argument("--attachment-bundle", type=Path)
    parser.add_argument("--registration-intent", type=Path)
    parser.add_argument("--member-reference")
    parser.add_argument(
        "--owner-member-reference",
        help=(
            "reviewed opaque active owner reference used to prove qualification "
            "restores the owner-only member baseline"
        ),
    )
    return parser


def _default_factory(
    state_directory: Path,
    source_authority: str,
) -> LifecycleOperator:
    """Construct the verified local lifecycle operator without running an action."""

    return build_local_operator(
        PROJECT_ROOT,
        state_directory,
        source_authority,
        arm_checker=True,
    )


def _default_preflight_factory(
    state_directory: Path,
    source_authority: str,
) -> LifecycleOperator:
    """Construct the read-only local preflight operator."""

    return build_local_operator(
        PROJECT_ROOT,
        state_directory,
        source_authority,
        arm_executor=False,
    )


def _default_deployment_check_factory(
    state_directory: Path,
    source_authority: str,
) -> LifecycleOperator:
    """Construct the read-only local deployment checker."""

    return build_local_deployment_check(
        PROJECT_ROOT,
        state_directory,
        source_authority,
    )


def _default_integration_factory(
    state_directory: Path,
    source_authority: str,
) -> ApplicationIntegrationLifecycle:
    """Construct the application integration lifecycle and its provider seams."""

    return build_local_integration(PROJECT_ROOT, state_directory, source_authority)


def _default_application_integration_check_factory(
    state_directory: Path,
    source_authority: str,
) -> ApplicationIntegrationCheck:
    """Construct the provider-backed application integration checker."""

    return build_local_application_integration_check(
        PROJECT_ROOT,
        state_directory,
        source_authority,
    )


def _default_application_handoff_factory(  # type: ignore[no-untyped-def]
    state_directory: Path,
    _source_authority: str,
):
    """Construct the credential-free application handoff compiler."""

    return build_local_application_handoff(PROJECT_ROOT, state_directory)


def _default_qualification_factory(
    state_directory: Path,
    source_authority: str,
    owner_member_reference: str,
) -> QualificationLifecycle:
    """Construct the qualified local platform-evidence lifecycle."""

    return build_local_qualification(
        PROJECT_ROOT,
        state_directory,
        source_authority,
        owner_member_reference,
    )


def _default_fixture_qualification_factory(
    state_directory: Path,
    source_authority: str,
) -> FixtureQualificationLifecycle:
    """Construct the independent plural-fixture qualification lifecycle."""

    return build_local_fixture_qualification(
        PROJECT_ROOT,
        state_directory,
        source_authority,
    )


def _default_destruction_factory(
    state_directory: Path,
    source_authority: str,
) -> DestructionLifecycle:
    """Construct the separately authorized platform-destruction lifecycle."""

    return build_local_destruction(PROJECT_ROOT, state_directory, source_authority)


def _default_fixture_factory(  # type: ignore[no-untyped-def]
    state_directory: Path,
    source_authority: str,
):
    """Construct the fixture application lifecycle command surface."""

    return build_local_fixture_operator(
        PROJECT_ROOT,
        state_directory,
        source_authority,
    )


def _default_fixture_status_factory(  # type: ignore[no-untyped-def]
    state_directory: Path,
    source_authority: str,
):
    """Construct the fixture's read-only status surface."""

    return build_local_fixture_status_operator(
        PROJECT_ROOT,
        state_directory,
        source_authority,
    )


def _default_generation_status_factory(
    state_directory: Path,
    _source_authority: str,
) -> LocalGenerationStatus:
    """Construct the credential-free private generation status reader."""

    return LocalGenerationStatus(LocalFilesystem(PROJECT_ROOT, state_directory))


def _default_project_factory(  # type: ignore[no-untyped-def]
    state_directory: Path,
    source_authority: str,
):
    """Construct the application-project bootstrap and connection lifecycle."""

    return build_local_project_lifecycle(
        PROJECT_ROOT,
        state_directory,
        source_authority,
    )


def _default_member_factory(
    state_directory: Path,
    source_authority: str,
) -> PlatformMemberLifecycle:
    """Construct the verified local member lifecycle without running an action."""

    return build_local_member_lifecycle(
        PROJECT_ROOT,
        state_directory,
        source_authority,
    )


def _required(arguments: argparse.Namespace, name: str) -> object:
    """Return one non-empty required option or terminate with bounded guidance."""

    value = getattr(arguments, name)
    if value is None or (isinstance(value, str) and not value.strip()):
        option = name.replace("_", "-")
        raise SystemExit(f"{arguments.operation} requires --{option}")
    return value


def _load_input(path: Path, kind: str) -> dict[str, object]:
    """Load one canonical historical-or-current handoff document."""

    loaded = load_versioned_lifecycle_document(path, kind)
    if loaded.violations or loaded.value is None:
        raise ValueError(f"invalid {kind}")
    return loaded.value


def _load_application_handoff_request(path: Path) -> dict[str, object]:
    """Load one canonical application-owned compiler request without mutation."""

    loaded = load_lifecycle_document(path, "application-handoff-request")
    if loaded.violations or loaded.value is None:
        raise ValueError("invalid application handoff request")
    return loaded.value


def _load_application_handoff_inputs(
    arguments: argparse.Namespace,
) -> tuple[dict[str, object], dict[str, object]]:
    """Return canonical compiler inputs bound to one operator invocation.

    This reads the two explicitly named private files and validates their contract,
    environment, and Source Authority bindings. It performs no writes or provider
    access and raises ``ValueError`` for a malformed or mismatched input.
    """

    integration_bundle = _load_input(
        Path(_required(arguments, "integration_bundle")),
        "platform-integration-bundle",
    )
    handoff_request = _load_application_handoff_request(
        Path(_required(arguments, "application_handoff_request"))
    )
    if (
        integration_bundle.get("environment") != arguments.environment
        or handoff_request.get("environment") != arguments.environment
        or integration_bundle.get("platform_source_authority")
        != arguments.source_authority
    ):
        raise ValueError("application handoff invocation binding mismatch")
    return integration_bundle, handoff_request


def _load_registration_intent(path: Path) -> RegistrationIntent:
    """Load one canonical V2 or V3 intent without reading application/provider state."""

    loaded = load_versioned_lifecycle_document(
        path,
        "registration-intent",
        max_bytes=65_536,
    )
    if loaded.violations or loaded.value is None:
        raise ValueError("invalid registration intent")
    value = loaded.value
    return RegistrationIntent.from_document(value)


def _registration_intent_document(intent: RegistrationIntent) -> dict[str, object]:
    """Return the intent's exact closed document for relationship validation."""

    return intent.document()


def _trace_invocation(
    arguments: argparse.Namespace,
    selected_fixture: str | None,
) -> None:
    """Print bounded invocation facts without credentials or provider payloads."""

    print("Operator invocation:", file=sys.stderr)
    print(f"  operation: {arguments.operation}", file=sys.stderr)
    print(f"  environment: {arguments.environment}", file=sys.stderr)
    print(f"  state directory: {arguments.state_directory}", file=sys.stderr)
    if arguments.operation in {"image-retention", "image-retention-recover"}:
        packages = arguments.retention_package or ", ".join(RETENTION_PACKAGES)
        print(f"  retention packages: {packages}", file=sys.stderr)
    else:
        print(f"  source authority: {arguments.source_authority}", file=sys.stderr)
    if arguments.operation == "preflight":
        print(f"  preflight mode: {arguments.preflight_mode}", file=sys.stderr)
    if arguments.operation in {"application-integration-check", "deploy-check"}:
        print("  check mode: working-tree diagnostic", file=sys.stderr)
    print(
        f"  fixture selected: {selected_fixture or 'none'}",
        file=sys.stderr,
    )
    print(file=sys.stderr)


def _retention_preview_report(preview: RetentionPreview) -> dict[str, object]:
    """Report the preview and any separately verified cleanup outcome."""

    cleanup = preview.cleanup
    blocker = preview.blocker or (cleanup.blocker if cleanup else None)
    report = {
        "blockers": [blocker] if blocker else [],
        "outcome": "blocked" if blocker else cleanup.outcome if cleanup else "previewed",
        "package": preview.package,
        "proposed_removals": len(preview.proposed_removals),
    }
    if cleanup:
        report["cleanup"] = {
            "outcome": cleanup.outcome,
            "deleted_digests": list(cleanup.deleted_digests),
            "final_immutable_tags": cleanup.final_immutable_tags,
        }
    return report


def _main(
    argv: Sequence[str] | None = None,
    *,
    operator_factory: Callable[[Path, str], LifecycleOperator] = _default_factory,
    preflight_factory: Callable[
        [Path, str], LifecycleOperator
    ] = _default_preflight_factory,
    deployment_check_factory: Callable[
        [Path, str], LifecycleOperator
    ] = _default_deployment_check_factory,
    retention_review: Callable[
        [Path, Path, str, str | None], dict[str, RetentionPreview]
    ] = review_local_image_retention,
    retention_recovery: Callable[[Path, Path, str], RegistryRecoveryResult] = recover_local_image_retention,
    application_integration_check_factory: Callable[
        [Path, str], ApplicationIntegrationCheck
    ] = _default_application_integration_check_factory,
    application_handoff_factory: Callable[
        [Path, str], object
    ] = _default_application_handoff_factory,
    integration_factory: Callable[
        [Path, str], ApplicationIntegrationLifecycle
    ] = _default_integration_factory,
    qualification_factory: Callable[
        [Path, str, str], QualificationLifecycle
    ] = _default_qualification_factory,
    fixture_qualification_factory: Callable[
        [Path, str], FixtureQualificationLifecycle
    ] = _default_fixture_qualification_factory,
    destruction_factory: Callable[
        [Path, str], DestructionLifecycle
    ] = _default_destruction_factory,
    fixture_factory: Callable[[Path, str], object] = _default_fixture_factory,
    fixture_status_factory: Callable[[Path, str], object] = _default_fixture_status_factory,
    generation_status_factory: Callable[
        [Path, str], LocalGenerationStatus
    ] = _default_generation_status_factory,
    project_factory: Callable[[Path, str], object] = _default_project_factory,
    member_factory: Callable[
        [Path, str], PlatformMemberLifecycle
    ] = _default_member_factory,
    reference_workflow: _ReferenceWorkflowFactory | None = None,
    workflow_stack: ExitStack | None = None,
    emit_result: Callable[[dict[str, object]], None] = _print,
) -> int:
    """Dispatch the selected workflow under staging protection when it can change image references."""

    _print = emit_result
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.operation != "preflight" and arguments.preflight_mode != "operational":
        parser.error("--preflight-mode=development is valid only for preflight")
    if arguments.operation != "image-retention" and arguments.retention_package is not None:
        parser.error("--retention-package is valid only for image-retention")
    selected_fixture = (
        str(_required(arguments, "application_id"))
        if arguments.operation
        in {"fixture-deploy", "fixture-qualify", "fixture-destroy"}
        else None
    )
    _trace_invocation(arguments, selected_fixture)
    if arguments.operation == "image-retention":
        package = arguments.retention_package
        try:
            previews = retention_review(
                PROJECT_ROOT, arguments.state_directory, arguments.environment, package,
            )
        except (KeyboardInterrupt, OperatorInterrupted):
            previews = {
                name: RetentionPreview(name, blocker="RETENTION_PREVIEW_INTERRUPTED")
                for name in (RETENTION_PACKAGES if package is None else (package,))
            }
        blockers = sorted(
            {preview.blocker for preview in previews.values() if preview.blocker}
            | {preview.cleanup.blocker for preview in previews.values() if preview.cleanup and preview.cleanup.blocker}
        )
        if package is None:
            executed = any(preview.cleanup is not None for preview in previews.values())
            result = {
                "blockers": blockers,
                "outcome": "blocked" if blockers else "reviewed" if executed else "previewed",
                "packages": {name: _retention_preview_report(preview) for name, preview in previews.items()},
            }
        else:
            result = _retention_preview_report(previews[package])
        _print({"environment": arguments.environment, **result})
        return 2 if blockers else 0

    if arguments.operation == "image-retention-recover":
        recovery = retention_recovery(PROJECT_ROOT, arguments.state_directory, arguments.environment)
        _print({
            "blockers": [recovery.blocker] if recovery.blocker else [],
            "environment": arguments.environment,
            "outcome": recovery.outcome,
            "package": recovery.package,
            "final_immutable_tags": recovery.immutable_tags,
        })
        return 2 if recovery.blocker else 0

    local_workflow = False
    if arguments.operation in {
        "cancel",
        "deploy",
        "deploy-check",
        "preflight",
        "prepare",
        "status",
    }:
        if arguments.operation == "deploy-check":
            selected_operator_factory = deployment_check_factory
        elif arguments.operation in {"cancel", "preflight", "status"}:
            selected_operator_factory = preflight_factory
        else:
            selected_operator_factory = operator_factory
        local_workflow = (
            selected_operator_factory is _default_factory or selected_operator_factory is _default_preflight_factory
        )
        operator = selected_operator_factory(
            arguments.state_directory,
            arguments.source_authority,
        )
    elif arguments.operation == "application-integration-check":
        try:
            integration_check = application_integration_check_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    elif arguments.operation in {"application-handoff-check", "application-handoff"}:
        local_workflow = application_handoff_factory is _default_application_handoff_factory
        application_handoff = application_handoff_factory(
            arguments.state_directory,
            arguments.source_authority,
        )
    elif arguments.operation in {"detach", "outputs", "register", "retire"}:
        local_workflow = integration_factory is _default_integration_factory
        try:
            integration = integration_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    elif arguments.operation in {
        "fixture-deploy",
        "fixture-destroy",
    }:
        local_workflow = fixture_factory is _default_fixture_factory
        try:
            fixture = fixture_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    elif arguments.operation in {
        "fixture-project-bootstrap",
        "platform-connect-project",
    }:
        local_workflow = project_factory is _default_project_factory
        try:
            projects = project_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    elif arguments.operation == "fixture-status":
        try:
            fixture = fixture_status_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    elif arguments.operation == "generation-status":
        generation_status = generation_status_factory(
            arguments.state_directory,
            arguments.source_authority,
        )
    elif arguments.operation == "qualify":
        local_workflow = qualification_factory is _default_qualification_factory
        try:
            qualification = qualification_factory(
                arguments.state_directory,
                arguments.source_authority,
                str(_required(arguments, "owner_member_reference")),
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    elif arguments.operation == "fixture-qualify":
        local_workflow = fixture_qualification_factory is _default_fixture_qualification_factory
        try:
            fixture_qualification = fixture_qualification_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    elif arguments.operation.startswith("platform-member-"):
        try:
            members = member_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
    else:
        local_workflow = destruction_factory is _default_destruction_factory
        try:
            destruction = destruction_factory(
                arguments.state_directory,
                arguments.source_authority,
            )
        except RuntimeError as error:
            _print(
                {
                    "blockers": [str(error)],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2

    package = _PROTECTED_REFERENCE_PACKAGES.get(arguments.operation)
    if arguments.environment == "staging" and package is not None and (reference_workflow is not None or local_workflow):
        if workflow_stack is None:
            raise RegistryCoordinationError("RETENTION_LOCK_WORKFLOW_UNAVAILABLE")
        protect = reference_workflow or protect_local_registry_references
        workflow_stack.enter_context(protect(
            PROJECT_ROOT, arguments.state_directory, package, arguments.operation in _DEFERRED_REFERENCE_LOCK,
        ))

    if arguments.operation.startswith("platform-member-"):
        try:
            if arguments.operation == "platform-member-status":
                result = members.status(
                    arguments.environment,
                    arguments.member_reference,
                )
            elif arguments.operation == "platform-member-identify":
                result = members.identify(arguments.environment)
            elif arguments.operation == "platform-member-bootstrap-owner":
                result = members.bootstrap_owner(arguments.environment)
            elif arguments.operation == "platform-member-add":
                result = members.add(arguments.environment)
            else:
                reference = str(_required(arguments, "member_reference"))
                if arguments.operation == "platform-member-suspend":
                    result = members.suspend(arguments.environment, reference)
                elif arguments.operation == "platform-member-reactivate":
                    result = members.reactivate(arguments.environment, reference)
                else:
                    result = members.remove(arguments.environment, reference)
        except ValueError:
            _print(
                {
                    "blockers": ["MEMBER_REFERENCE_INVALID"],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                    "source_authority": arguments.source_authority,
                }
            )
            return 2
        _print(
            {
                "blockers": list(result.blockers),
                "directory_state": result.directory_state,
                "environment": arguments.environment,
                "member_lifecycle": result.member_lifecycle,
                "member_reference": result.member_reference,
                "mutation_cursor": result.mutation_cursor,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
            }
        )
        if result.outcome in {
            "added",
            "bootstrapped",
            "identified",
            "read",
            "reactivated",
            "removed",
            "suspended",
            "unchanged",
        }:
            if result.outcome == "identified":
                print(
                    "Platform member reference identified from the verified "
                    "browser visitor.",
                    file=sys.stderr,
                )
                print(file=sys.stderr)
            elif result.outcome != "read":
                print(
                    "Platform member action completed with exact remote readback.",
                    file=sys.stderr,
                )
                print(file=sys.stderr)
            return 0
        return 2

    if arguments.operation == "generation-status":
        result = generation_status.read(arguments.environment)
        _print(
            {
                "blockers": list(result.blockers),
                "current_generation": result.current_generation,
                "current_progress_generation": (
                    result.current_progress_generation
                ),
                "environment": arguments.environment,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
            }
        )
        return 0 if result.outcome == "read" else 2

    if arguments.operation == "preflight":
        result = operator.preflight(
            arguments.environment,
            mode=arguments.preflight_mode,
        )
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "outcome": result.outcome,
                "operational_ready": result.operational_ready,
                "preflight_mode": arguments.preflight_mode,
                "ready": result.ready,
                "source_authority": arguments.source_authority,
                "source_admission_blockers": list(
                    result.source_admission_blockers
                ),
            }
        )
        return 0 if result.ready else 2

    if arguments.operation == "deploy-check":
        result = operator.deploy_check(arguments.environment)
        stages = [
            {
                "blockers": list(stage.blockers),
                "outcome": stage.outcome,
                "plan_digest": stage.plan_digest,
                "stage_id": stage_id,
                "summary": stage.summary,
            }
            for stage_id, stage in result.stages
        ]
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "operational_ready": result.operational_ready,
                "outcome": result.outcome,
                "platform_ready": result.platform_ready,
                "reconciliation_required": result.reconciliation_required,
                "source_admission_blockers": list(
                    result.source_admission_blockers
                ),
                "source_authority": arguments.source_authority,
                "source_revision": result.source_revision,
                "stages": stages,
                "untracked_path_count": result.untracked_path_count,
                "working_tree_digest": result.working_tree_digest,
            }
        )
        if result.outcome == "ready":
            print(
                "Platform readiness check passed without required reconciliation.",
                file=sys.stderr,
            )
            print(
                "This diagnostic grants no source authority and does not prove that "
                "a later apply or manual checkpoint will succeed.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        elif result.outcome == "reconciliation-required":
            print(
                "Platform reconciliation is required; review the named stages and "
                "run platform-deploy.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        elif result.outcome == "incomplete":
            print(
                "Platform readiness is incomplete because a dependent stage could "
                "not yet be checked.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        return 0 if result.outcome == "ready" else 2

    if arguments.operation == "application-integration-check":
        result = integration_check.check(
            ApplicationIntegrationCheckRequest(
                environment=arguments.environment,
                application_id=str(_required(arguments, "application_id")),
                application_project_id=str(
                    _required(arguments, "application_project_id")
                ),
                access_mode=str(_required(arguments, "access_mode")),
                identity_delivery=str(
                    _required(arguments, "identity_delivery")
                ),
                route_intent=str(_required(arguments, "route_intent")),
                platform_source_revision=str(
                    _required(arguments, "platform_source_revision")
                ),
                platform_generation=int(
                    _required(arguments, "platform_generation")
                ),
                handoff_version=arguments.handoff_version,
            )
        )
        _print(
            {
                "access_mode": arguments.access_mode,
                "identity_delivery": arguments.identity_delivery,
                "application_id": arguments.application_id,
                "application_project_id": arguments.application_project_id,
                "blockers": list(result.blockers),
                "bundle_digest": result.bundle_digest,
                "checks": [
                    {"name": name, "outcome": outcome}
                    for name, outcome in result.checks
                ],
                "environment": arguments.environment,
                "outcome": result.outcome,
                "platform_stages": [
                    {
                        "blockers": list(stage.blockers),
                        "outcome": stage.outcome,
                        "plan_digest": stage.plan_digest,
                        "stage_id": stage_id,
                        "summary": stage.summary,
                    }
                    for stage_id, stage in result.platform_stages
                ],
                "ready": result.ready,
                "source_admission_blockers": list(
                    result.source_admission_blockers
                ),
                "source_authority": arguments.source_authority,
            }
        )
        if result.ready:
            print(
                "Application integration check passed. Platform Terraform state, "
                "project connection, required application services, bundle "
                "contract, and access-mode prerequisites are ready.",
                file=sys.stderr,
            )
            print(
                "No bundle, approval, operational lifecycle record, Terraform "
                "state, or cloud resource was created or changed; ephemeral "
                "lock-free plans were deleted.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        else:
            print("Application integration check is blocked:", file=sys.stderr)
            for blocker in result.blockers:
                guidance = _APPLICATION_INTEGRATION_CHECK_GUIDANCE.get(
                    blocker,
                    "inspect the named check, plan stage, and private diagnostic",
                )
                print(f"  - {blocker}: {guidance}.", file=sys.stderr)
            print(file=sys.stderr)
        return 0 if result.ready else 2

    if arguments.operation == "prepare":
        result = operator.prepare(arguments.environment)
        _print(
            {
                "approved": result.approved,
                "blockers": list(result.blockers),
                "complete": result.complete,
                "environment": arguments.environment,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
                "specification_digest": result.specification_digest,
            }
        )
        return 0 if result.outcome in {"prepared", "unchanged"} else 2

    if arguments.operation == "cancel":
        result = operator.cancel(arguments.environment)
        progress = result.progress or {}
        completed = progress.get("completed", [])
        last_closed_stage = (
            completed[-1]["stage_id"]
            if isinstance(completed, list) and completed
            else None
        )
        _print(
            {
                "active_stage": progress.get("active_stage"),
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "last_closed_stage": last_closed_stage,
                "outcome": result.outcome,
                "progress_digest": result.progress_digest,
                "source_authority": arguments.source_authority,
                "source_revision": progress.get("source_revision"),
                "specification_digest": progress.get("specification_digest"),
            }
        )
        return 0 if result.outcome in {"cancelled", "unchanged"} else 2

    if arguments.operation == "fixture-project-bootstrap":
        project_id = str(_required(arguments, "application_project_id"))
        result = projects.bootstrap_fixture(arguments.environment, project_id)
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "outcome": result.outcome,
                "project_id": result.project_id,
                "project_number": result.project_number,
                "source_authority": arguments.source_authority,
            }
        )
        return 0 if result.outcome in {"bootstrapped", "unchanged"} else 2

    if arguments.operation == "platform-connect-project":
        project_id = str(_required(arguments, "application_project_id"))
        result = projects.connect(arguments.environment, project_id)
        _print(
            {
                "blockers": list(result.blockers),
                "connection_path": result.connection_path,
                "environment": arguments.environment,
                "outcome": result.outcome,
                "project_id": result.project_id,
                "project_number": result.project_number,
                "source_authority": arguments.source_authority,
            }
        )
        return 0 if result.outcome == "connected" else 2

    if arguments.operation in {"application-handoff-check", "application-handoff"}:
        try:
            integration_bundle, handoff_request = _load_application_handoff_inputs(
                arguments
            )
        except ValueError:
            _print(
                {
                    "blockers": ["APPLICATION_HANDOFF_INPUT_INVALID"],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
        if arguments.operation == "application-handoff-check":
            checked = application_handoff.check(
                integration_bundle,
                handoff_request,
            )
            _print(
                {
                    "application_id": checked.application_id,
                    "attachment_ids": list(checked.attachment_ids),
                    "blockers": list(checked.blockers),
                    "contract_version": checked.contract_version,
                    "environment": arguments.environment,
                    "outcome": checked.outcome,
                    "source_authority": arguments.source_authority,
                }
            )
            if checked.outcome == "ready":
                print(
                    "Application handoff check passed without publishing files.",
                    file=sys.stderr,
                )
                print(
                    "Run application-handoff with the same exact inputs to publish "
                    "the canonical handoff family.",
                    file=sys.stderr,
                )
                print(file=sys.stderr)
            return 0 if checked.outcome == "ready" else 2
        result = application_handoff.prepare(
            integration_bundle,
            handoff_request,
        )
        _print(
            {
                "application_id": result.application_id,
                "attachment_bundle_digest": result.attachment_bundle_digest,
                "attachment_bundle_path": result.attachment_bundle_path,
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "integration_bundle_digest": result.integration_bundle_digest,
                "integration_bundle_path": result.integration_bundle_path,
                "outcome": result.outcome,
                "registration_intent_digest": result.registration_intent_digest,
                "registration_intent_path": result.registration_intent_path,
                "request_digest": result.request_digest,
                "request_path": result.request_path,
            }
        )
        if result.outcome == "prepared":
            print("Application handoff prepared successfully.", file=sys.stderr)
            print(
                f"  Platform integration bundle: {result.integration_bundle_path}",
                file=sys.stderr,
            )
            print(
                f"  Application attachment bundle: {result.attachment_bundle_path}",
                file=sys.stderr,
            )
            print(
                f"  Registration intent: {result.registration_intent_path}",
                file=sys.stderr,
            )
            print(
                "  No provider or route was changed. Inspect the canonical family, "
                "then run platform-register.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        return 0 if result.outcome == "prepared" else 2

    if arguments.operation == "fixture-deploy":
        catalogue_visibility = str(_required(arguments, "catalogue_visibility"))
        integration_bundle_path = Path(
            _required(arguments, "integration_bundle")
        )
        try:
            integration_bundle = _load_input(
                integration_bundle_path,
                "platform-integration-bundle",
            )
        except ValueError:
            _print(
                {
                    "blockers": ["INTEGRATION_BUNDLE_INVALID"],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
        result = fixture.deploy(
            arguments.environment,
            selected_fixture,
            catalogue_visibility,
            integration_bundle,
            str(integration_bundle_path.resolve()),
        )
        _print(
            {
                "application_id": result.application_id,
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "handoff_request_digest": result.handoff_request_digest,
                "handoff_request_path": result.handoff_request_path,
                "image_reference": result.image_reference,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
            }
        )
        if result.outcome == "deployed":
            print("Fixture application deployed successfully.", file=sys.stderr)
            print(f"  Application: {selected_fixture}", file=sys.stderr)
            print(
                f"  Application handoff request: {result.handoff_request_path}",
                file=sys.stderr,
            )
            print(
                "  The fixture runtime exists in the application project, but no handoff "
                "family or route is active. Inspect the request, then run "
                "application-handoff.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        return 0 if result.outcome == "deployed" else 2

    if arguments.operation == "fixture-status":
        result = fixture.status(
            arguments.environment,
            arguments.application_id,
        )
        _print(
            {
                "applications": [
                    {
                        "application_id": item.application_id,
                        "lifecycle": item.lifecycle,
                        "catalogue_visibility": item.catalogue_visibility,
                        "target_exists": item.target_exists,
                        "target_ready": item.target_ready,
                        "route_ready": item.route_ready,
                        "attachments": [
                            {
                                "attachment_id": attachment.attachment_id,
                                "target_exists": attachment.target_exists,
                                "target_ready": attachment.target_ready,
                            }
                            for attachment in item.attachments
                        ],
                    }
                    for item in result.applications
                ],
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
                "registration_generation": result.registration_generation,
                "registration_generation_digest": (
                    result.registration_generation_digest
                ),
            }
        )
        return 0 if result.outcome == "read" else 2

    if arguments.operation == "fixture-destroy":
        result = fixture.destroy(
            arguments.environment,
            selected_fixture,
        )
        _print(
            {
                "application_id": result.application_id,
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
                "registration_generation": result.registration_generation,
                "registration_generation_digest": (
                    result.registration_generation_digest
                ),
            }
        )
        return 0 if result.outcome == "destroyed" else 2

    if arguments.operation == "deploy":
        readiness = operator.deploy_check(arguments.environment)
        if readiness.outcome == "blocked":
            _print(
                {
                    "blockers": list(readiness.blockers),
                    "environment": arguments.environment,
                    "outcome": "blocked",
                    "source_authority": arguments.source_authority,
                    "specification_digest": None,
                }
            )
            return 2
        if readiness.outcome == "reconciliation-required":
            print(
                "Platform deployment will reconcile the changes identified by "
                "the read-only readiness check.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        elif readiness.outcome == "incomplete":
            print(
                "Some later readiness checks are deferred until earlier deployment "
                "stages produce their inputs; exact stage plans remain mandatory.",
                file=sys.stderr,
            )
            print(file=sys.stderr)
        specification_digest = arguments.specification_digest
        if specification_digest is None:
            prepared = operator.current_approved_specification(
                arguments.environment
            )
            if prepared is None:
                prepared = operator.prepare(arguments.environment)
            specification_digest = prepared.specification_digest
            if (
                prepared.outcome not in {"prepared", "unchanged"}
                or not prepared.approved
                or specification_digest is None
            ):
                _print(
                    {
                        "blockers": list(prepared.blockers),
                        "environment": arguments.environment,
                        "outcome": prepared.outcome,
                        "source_authority": arguments.source_authority,
                        "specification_digest": specification_digest,
                    }
                )
                return 2
        result = operator.execute(
            arguments.environment,
            specification_digest,
        )
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "outcome": result.outcome,
                "progress_digest": result.progress_digest,
                "source_authority": arguments.source_authority,
                "specification_digest": specification_digest,
            }
        )
        return 0 if result.outcome in {"succeeded", "unchanged"} else 2

    if arguments.operation == "fixture-qualify":
        result = fixture_qualification.qualify_current(
            arguments.environment,
            str(_required(arguments, "application_id")),
        )
        _print(
            {
                "application_id": arguments.application_id,
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "outcome": result.outcome,
                "result_digest": result.result_digest,
                "result_path": result.result_path,
                "source_authority": arguments.source_authority,
                "status_path": result.status_path,
            }
        )
        return 0 if result.outcome in {"candidate-qualified", "qualified"} else 2

    if arguments.operation == "qualify":
        result = qualification.qualify_current(arguments.environment)
        evidence_path: str | None = None
        if result.evidence is not None and result.evidence_digest is not None:
            qualification_root = (
                "qualification"
                if arguments.source_authority == "accepted"
                else "qualification/candidates"
            )
            evidence_path = (
                f"environments/{arguments.environment}/{qualification_root}/evidence/"
                f"{result.evidence_digest[7:]}.v1.json"
            )
            filesystem = LocalFilesystem(
                PROJECT_ROOT,
                arguments.state_directory,
            )
            try:
                filesystem.write_state(
                    evidence_path,
                    canonical_lifecycle_bytes(
                        result.evidence,
                        "qualification-evidence",
                    )
                    + b"\n",
                    replace=False,
                )
                pointer = {
                    "evidence_digest": result.evidence_digest,
                    "outcome": result.outcome,
                }
                filesystem.write_state(
                    (
                        f"environments/{arguments.environment}/{qualification_root}/"
                        "current-evidence.v1.json"
                    ),
                    json.dumps(
                        pointer,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                    + b"\n",
                    replace=True,
                )
            except (FileExistsError, ValueError):
                _print(
                    {
                        "blockers": ["QUALIFICATION_EVIDENCE_PUBLICATION_FAILED"],
                        "environment": arguments.environment,
                        "outcome": "blocked",
                    }
                )
                return 2
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "evidence_digest": result.evidence_digest,
                "evidence_path": evidence_path,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
            }
        )
        return 0 if result.outcome in {"candidate-qualified", "qualified"} else 2

    if arguments.operation == "destroy":
        result = destruction.destroy_current(arguments.environment)
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "last_closed_stage": result.last_closed_stage,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
                "specification_digest": result.specification_digest,
            }
        )
        return 0 if result.outcome == "destroyed" else 2

    if arguments.operation == "outputs":
        result = integration.outputs(
            IntegrationBundleRequest(
                environment=arguments.environment,
                application_id=str(_required(arguments, "application_id")),
                access_mode=str(_required(arguments, "access_mode")),
                identity_delivery=str(
                    _required(arguments, "identity_delivery")
                ),
                route_intent=str(_required(arguments, "route_intent")),
                expected_platform_source_revision=str(
                    _required(arguments, "platform_source_revision")
                ),
                expected_generation=int(
                    _required(arguments, "platform_generation")
                ),
                application_project_id=str(
                    _required(arguments, "application_project_id")
                ),
                handoff_version=arguments.handoff_version,
            )
        )
        output_path: str | None = None
        if result.bundle is not None and result.bundle_digest is not None:
            relative_output_path = (
                f"environments/{arguments.environment}/bundles/"
                f"{result.bundle['application_id']}/"
                f"{result.bundle_digest[7:]}.v{result.bundle['contract_version']}.json"
            )
            filesystem = LocalFilesystem(PROJECT_ROOT, arguments.state_directory)
            output_path = str(filesystem.state_path(relative_output_path))
            try:
                filesystem.write_state(
                    relative_output_path,
                    canonical_versioned_lifecycle_bytes(
                        result.bundle,
                        "platform-integration-bundle",
                    )
                    + b"\n",
                    replace=False,
                )
            except FileExistsError:
                _print(
                    {
                        "blockers": ["INTEGRATION_BUNDLE_PUBLICATION_CONFLICT"],
                        "bundle_digest": result.bundle_digest,
                        "bundle_path": output_path,
                        "environment": arguments.environment,
                        "outcome": "blocked",
                    }
                )
                return 2
        _print(
            {
                "blockers": list(result.blockers),
                "bundle_digest": result.bundle_digest,
                "bundle_path": output_path,
                "environment": arguments.environment,
                "outcome": result.outcome,
                "source_authority": arguments.source_authority,
            }
        )
        return 0 if result.outcome == "generated" else 2

    if arguments.operation == "register":
        try:
            integration_bundle = _load_input(
                Path(_required(arguments, "integration_bundle")),
                "platform-integration-bundle",
            )
            attachment_bundle = _load_input(
                Path(_required(arguments, "attachment_bundle")),
                "application-attachment-bundle",
            )
            intent = _load_registration_intent(
                Path(_required(arguments, "registration_intent"))
            )
            if validate_versioned_lifecycle_relationships(
                integration_bundle=integration_bundle,
                attachment_bundle=attachment_bundle,
                registration_intent=_registration_intent_document(intent),
            ):
                raise ValueError("application handoff relationship mismatch")
        except ValueError:
            _print(
                {
                    "blockers": ["INTEGRATION_INPUT_INVALID"],
                    "environment": arguments.environment,
                    "outcome": "blocked",
                }
            )
            return 2
        result = integration.register(
            integration_bundle,
            attachment_bundle,
            intent,
        )
        if (
            result.outcome in {"activated", "unchanged"}
            and result.generation is not None
            and result.generation_digest is not None
        ):
            try:
                handoffs = LocalApplicationHandoffs(
                    LocalFilesystem(PROJECT_ROOT, arguments.state_directory)
                )
                handoff = handoffs.from_bundles(
                    integration_bundle,
                    attachment_bundle,
                    int(result.generation),
                    result.generation_digest,
                )
                if not handoffs.record(handoff):
                    raise ValueError("handoff record readback mismatch")
            except (FileExistsError, ValueError):
                _print(
                    {
                        "blockers": ["APPLICATION_HANDOFF_RECORD_FAILED"],
                        "environment": arguments.environment,
                        "generation": result.generation,
                        "generation_digest": result.generation_digest,
                        "outcome": "blocked",
                    }
                )
                return 2
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "generation": result.generation,
                "generation_digest": result.generation_digest,
                "outcome": result.outcome,
                "target_violations": [
                    {
                        "attachment_id": violation.attachment_id,
                        "code": violation.code,
                    }
                    for violation in result.target_violations
                ],
            }
        )
        return 0 if result.outcome in {"activated", "unchanged"} else 2
    if arguments.operation in {"detach", "retire"}:
        request = LifecycleChangeRequest(
            environment=arguments.environment,
            application_id=str(_required(arguments, "application_id")),
            expected_platform_source_revision=str(
                _required(arguments, "platform_source_revision")
            ),
            expected_generation_digest=str(
                _required(arguments, "generation_digest")
            ),
        )
        result = (
            integration.detach(request)
            if arguments.operation == "detach"
            else integration.retire(request)
        )
        _print(
            {
                "blockers": list(result.blockers),
                "environment": arguments.environment,
                "generation": result.generation,
                "generation_digest": result.generation_digest,
                "outcome": result.outcome,
            }
        )
        return 0 if result.outcome in {"activated", "unchanged"} else 2

    status = operator.status(arguments.environment)
    observed = status.environment_status
    if observed.get("lifecycle_state") != "absent":
        print("Platform status source readback:", file=sys.stderr)
        print(
            f"  current checkout: {observed.get('checkout_source_revision')}",
            file=sys.stderr,
        )
        print(
            "  recorded deployment operation: "
            f"{observed.get('recorded_deployment_source_revision')}",
            file=sys.stderr,
        )
        print(
            f"  active Shared Edge runtime: {observed.get('active_runtime_source_revision')}",
            file=sys.stderr,
        )
        diagnostics = observed.get("source_diagnostics")
        if isinstance(diagnostics, list) and diagnostics:
            print("  source diagnostics:", file=sys.stderr)
            for diagnostic in diagnostics:
                print(f"    - {diagnostic}", file=sys.stderr)
            print(
                "  A revision difference alone is informational. Run "
                "platform-deploy only when platform-owned desired state must "
                "change.",
                file=sys.stderr,
            )
        print(file=sys.stderr)
    _print(status.environment_status)
    return 0 if not status.conflicts else 2


def _option_value(arguments: Sequence[str], option: str, default: str) -> str:
    """Read one raw option for least-data outer exception reporting."""

    try:
        index = arguments.index(option)
        value = arguments[index + 1]
    except (IndexError, ValueError):
        return default
    return value if value else default


def main(
    argv: Sequence[str] | None = None,
    *,
    operator_factory: Callable[[Path, str], LifecycleOperator] = _default_factory,
    preflight_factory: Callable[
        [Path, str], LifecycleOperator
    ] = _default_preflight_factory,
    deployment_check_factory: Callable[
        [Path, str], LifecycleOperator
    ] = _default_deployment_check_factory,
    retention_review: Callable[
        [Path, Path, str, str | None], dict[str, RetentionPreview]
    ] = review_local_image_retention,
    retention_recovery: Callable[[Path, Path, str], RegistryRecoveryResult] = recover_local_image_retention,
    application_integration_check_factory: Callable[
        [Path, str], ApplicationIntegrationCheck
    ] = _default_application_integration_check_factory,
    application_handoff_factory: Callable[
        [Path, str], object
    ] = _default_application_handoff_factory,
    integration_factory: Callable[
        [Path, str], ApplicationIntegrationLifecycle
    ] = _default_integration_factory,
    qualification_factory: Callable[
        [Path, str, str], QualificationLifecycle
    ] = _default_qualification_factory,
    fixture_qualification_factory: Callable[
        [Path, str], FixtureQualificationLifecycle
    ] = _default_fixture_qualification_factory,
    destruction_factory: Callable[
        [Path, str], DestructionLifecycle
    ] = _default_destruction_factory,
    fixture_factory: Callable[[Path, str], object] = _default_fixture_factory,
    fixture_status_factory: Callable[[Path, str], object] = _default_fixture_status_factory,
    generation_status_factory: Callable[
        [Path, str], LocalGenerationStatus
    ] = _default_generation_status_factory,
    project_factory: Callable[[Path, str], object] = _default_project_factory,
    member_factory: Callable[
        [Path, str], PlatformMemberLifecycle
    ] = _default_member_factory,
    reference_workflow: _ReferenceWorkflowFactory | None = None,
) -> int:
    """Run one CLI operation and emit its machine result after coordination closes."""

    reports: list[dict[str, object]] = []

    def record_result(value: dict[str, object]) -> None:
        """Preserve an uncertain interrupted workflow even when its caller reports a result."""

        workflow = active_protected_reference_workflow()
        if workflow is not None and value.get("outcome") == "interrupted":
            workflow.abandon()
        reports.append(value)

    try:
        with ExitStack() as stack:
            status = _main(
                argv,
                operator_factory=operator_factory,
                preflight_factory=preflight_factory,
                deployment_check_factory=deployment_check_factory,
                retention_review=retention_review,
                retention_recovery=retention_recovery,
                application_integration_check_factory=application_integration_check_factory,
                application_handoff_factory=application_handoff_factory,
                integration_factory=integration_factory,
                qualification_factory=qualification_factory,
                fixture_qualification_factory=fixture_qualification_factory,
                destruction_factory=destruction_factory,
                fixture_factory=fixture_factory,
                fixture_status_factory=fixture_status_factory,
                generation_status_factory=generation_status_factory,
                project_factory=project_factory,
                member_factory=member_factory,
                reference_workflow=reference_workflow,
                workflow_stack=stack,
                emit_result=record_result,
            )
        for report in reports:
            _print(report)
        return status
    except RegistryCoordinationError as error:
        arguments = list(argv) if argv is not None else sys.argv[1:]
        report = reports[-1] if reports else {
            "environment": _option_value(arguments, "--environment", "unknown"),
            "source_authority": _option_value(arguments, "--source-authority", "accepted"),
            "outcome": "blocked",
        }
        blockers = report.get("blockers", [])
        report["blockers"] = sorted({*(blockers if isinstance(blockers, list) else ()), str(error)})
        _print(report)
        return 2
    except Exception as error:
        arguments = list(argv) if argv is not None else sys.argv[1:]
        operation = arguments[0] if arguments else "unknown"
        environment = _option_value(arguments, "--environment", "unknown")
        print("Unexpected operator error:", file=sys.stderr)
        print("  component: platform-operator", file=sys.stderr)
        print(f"  operation: {operation}", file=sys.stderr)
        print(f"  exception_type: {type(error).__name__}", file=sys.stderr)
        print("  code: OPERATOR_INTERNAL_ERROR", file=sys.stderr)
        print(file=sys.stderr)
        report: dict[str, object] = {
            "blockers": ["OPERATOR_INTERNAL_ERROR"],
            "environment": environment,
            "operation": operation,
            "outcome": "failed",
        }
        if operation not in {"image-retention", "image-retention-recover"}:
            report["source_authority"] = _option_value(arguments, "--source-authority", "accepted")
        _print(report)
        return 2
