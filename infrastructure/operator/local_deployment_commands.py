"""Real staging deployment commands composed behind deterministic adapter seams."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Protocol

from infrastructure.backend import (
    PhasePlanRequest,
    backend_declarations,
    render_backend_declaration,
)
from infrastructure.operator._interfaces import StageContext
from infrastructure.operator.deployment import (
    ActionProposal,
    CheckpointVerification,
    DeploymentCommandError,
    ExactAction,
    ExactTerraformPlan,
    ManualCheckpoint,
    StageReadback,
    TerraformPlanArtifact,
    TerraformReadback,
    TerraformReadbackRequest,
)
from infrastructure.operator.deployment_dns import DnsReadback, DnsReadbackError
from infrastructure.operator.deployment_provider import (
    DeploymentProviderError,
    MemberDirectoryIamReadback,
)
from infrastructure.operator.local_deployment import (
    DeploymentConfigurationRenderer,
    InitialGeneration,
    LocalDeploymentInputError,
    OperatorSessionFacts,
    RenderedTerraformInput,
    initial_generation,
)
from infrastructure.operator.local_generation import (
    ProviderGenerationActivation,
    ProviderGenerationBinding,
)
from infrastructure.operator.source_authority import SOURCE_AUTHORITIES


_PROJECT_ID = "comfforts-platform-non-prod"
_REGION = "us-west1"
_HOSTNAME = "apps-staging.comfforts.com"
_CONFIGURATION_BUCKET = "comfforts-ap-stg-455651441682-configuration"
_APPLICATION_ROUTER = "app-platform-applications-us-west1-router"
_APPLICATION_NAT = "app-platform-applications-us-west1-nat"
_EDGE_RUNTIME_PRINCIPAL = (
    "serviceAccount:app-platform-edge-runtime@"
    f"{_PROJECT_ID}.iam.gserviceaccount.com"
)
_MEMBER_DATABASE_REFERENCE = (
    f"projects/{_PROJECT_ID}/databases/app-platform-members"
)
_MEMBER_RUNTIME_ROLE = (
    f"projects/{_PROJECT_ID}/roles/appPlatformMemberReader"
)
_MEMBER_RUNTIME_CONDITION = (
    f"resource.name == '{_MEMBER_DATABASE_REFERENCE}'"
)
_OAUTH_STORE_TARGET = (
    f"projects/{_PROJECT_ID}/secrets/app-platform-edge-oauth"
)
_OAUTH_BRANDING_CONSOLE = (
    f"https://console.cloud.google.com/auth/branding?project={_PROJECT_ID}"
)
_OAUTH_CLIENTS_CONSOLE = (
    f"https://console.cloud.google.com/auth/clients?project={_PROJECT_ID}"
)
_OAUTH_STORE_CONSOLE = (
    "https://console.cloud.google.com/security/secret-manager/secret/"
    f"app-platform-edge-oauth/versions?project={_PROJECT_ID}"
)
_DNS_CONSOLE = "https://account.squarespace.com/domains"
_CLIENT_ID = re.compile(r"[0-9]+-[a-z0-9-]+\.apps\.googleusercontent\.com")
_IPV4 = re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}")
_SHARED_EDGE_STATE_PREFIX = "module.shared_edge["
_SHARED_EDGE_CERTIFICATE_STATE_ADDRESS = (
    "module.shared_edge[0].google_compute_managed_ssl_certificate.edge[0]"
)


class DeploymentTerraform(Protocol):
    def create_plan(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        variable_file: Path,
        *,
        bootstrap_remote: bool = False,
        refresh_only: bool = False,
    ) -> TerraformPlanArtifact: ...

    def apply_plan(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        saved_plan: Path,
    ) -> None: ...

    def migrate_bootstrap_state(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
    ) -> None: ...

    def clear_signing_key_ring_taint(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
    ) -> None: ...

    def platform_state_addresses(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
    ) -> tuple[str, ...]: ...

    def read_output(
        self,
        request: PhasePlanRequest,
        terraform_root: Path,
        output_name: str,
    ) -> object: ...


class DeploymentProvider(Protocol):
    def enable_bootstrap_services(self) -> None: ...

    def bootstrap_services_ready(self) -> bool: ...

    def bootstrap_backend_ready(self) -> bool: ...

    def signing_key_ring_identity(self) -> str: ...

    def publish_initial_generation(self, generation: InitialGeneration) -> str: ...

    def read_initial_generation(self) -> str: ...

    def publish_shared_edge_image(self, source_revision: str) -> str: ...

    def read_shared_edge_image(self, source_revision: str) -> str | None: ...

    def active_signing_key_version(self) -> str: ...

    def oauth_secret_version(self) -> str: ...

    def member_directory_iam_readback(self) -> MemberDirectoryIamReadback: ...

    def certificate_readback(self): ...


class DeploymentDns(Protocol):
    def read(self, expected_address: str) -> DnsReadback: ...


class RuntimeGenerationProvider(Protocol):
    def shared_edge_exists(self, environment: str) -> bool: ...

    def read_revision_binding(
        self,
        environment: str,
        revision_name: str,
    ) -> ProviderGenerationBinding: ...

    def activate(
        self,
        environment: str,
        revision_name: str,
        generation_digest: str,
        authority: str,
    ) -> ProviderGenerationActivation: ...

    def read_active_binding(
        self,
        environment: str,
    ) -> ProviderGenerationBinding: ...


class RuntimeGenerationRecorder(Protocol):
    def record_active_runtime(self, binding: ProviderGenerationBinding) -> None: ...


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _dict(value: object, code: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise DeploymentCommandError(code)
    return value


def _object(value: str, code: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError) as error:
        raise DeploymentCommandError(code) from error
    return _dict(parsed, code)


@dataclass(frozen=True, slots=True)
class _RenderedPlan:
    request: PhasePlanRequest
    rendered: RenderedTerraformInput
    initial_bootstrap: bool = False
    shared_edge_tls_enabled: bool | None = None
    foundation_egress_required: bool = True


class LocalDeploymentCommands:
    """Compose exact Terraform, provider, OAuth, DNS, and readback stages."""

    def __init__(
        self,
        renderer: DeploymentConfigurationRenderer,
        terraform: DeploymentTerraform,
        provider: DeploymentProvider,
        dns: DeploymentDns,
        session: OperatorSessionFacts,
        *,
        runtime_provider: RuntimeGenerationProvider | None = None,
        runtime_recorder: RuntimeGenerationRecorder | None = None,
    ) -> None:
        self._renderer = renderer
        self._terraform = terraform
        self._provider = provider
        self._dns = dns
        self._session = session
        self._runtime_provider = runtime_provider
        self._runtime_recorder = runtime_recorder
        self._plans_by_stage: dict[str, _RenderedPlan] = {}
        self._plans_by_request: dict[int, _RenderedPlan] = {}

    @staticmethod
    def _generation_reference(binding: ProviderGenerationBinding) -> str:
        return _canonical(
            {
                "content_digest": binding.content_digest,
                "generation": binding.generation,
                "generation_digest": binding.generation_digest,
                "object_generation": binding.object_generation,
                "object_name": binding.object_name,
            }
        )

    def _active_generation_binding(self) -> ProviderGenerationBinding | None:
        if self._runtime_provider is None:
            return None
        if not self._runtime_provider.shared_edge_exists("staging"):
            return None
        return self._runtime_provider.read_active_binding("staging")

    def _active_generation_reference(self) -> str | None:
        binding = self._active_generation_binding()
        return None if binding is None else self._generation_reference(binding)

    def _expected_runtime_binding(
        self,
        context: StageContext,
    ) -> ProviderGenerationBinding:
        """Build the candidate binding from reviewed source and closed stage outputs."""

        inputs = self._inputs(context)
        try:
            generation = _object(
                inputs["generation-publish.registration-generation-reference"],
                "REGISTRATION_GENERATION_REFERENCE_INVALID",
            )
            edge_reference = _object(
                inputs["shared-edge.edge-reference"],
                "SHARED_EDGE_READBACK_INVALID",
            )
            edge = _dict(
                edge_reference["edge"],
                "SHARED_EDGE_READBACK_INVALID",
            )
            binding = ProviderGenerationBinding(
                environment=context.environment,
                revision_name=str(edge["candidate_revision"]),
                platform_source_revision=context.source_revision,
                source_authority=context.source_authority,
                image_reference=inputs[
                    "image-publish.shared-edge-image-digest"
                ],
                generation=int(generation["generation"]),
                generation_digest=str(generation["generation_digest"]),
                content_digest=str(generation["content_digest"]),
                object_name=str(generation["object_name"]),
                object_generation=int(generation["object_generation"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise DeploymentCommandError(
                "RUNTIME_ACTIVATION_INPUT_INVALID"
            ) from error
        if (
            binding.environment != "staging"
            or binding.source_authority not in SOURCE_AUTHORITIES
            or not binding.revision_name.startswith(
                f"app-platform-edge-g{binding.generation}-"
            )
            or not binding.image_reference.startswith(
                f"{_REGION}-docker.pkg.dev/{_PROJECT_ID}/"
                "app-platform-images/shared-edge@sha256:"
            )
            or len(binding.generation_digest) != 71
            or len(binding.content_digest) != 71
            or binding.object_generation < 1
        ):
            raise DeploymentCommandError("RUNTIME_ACTIVATION_INPUT_INVALID")
        return binding

    @staticmethod
    def _runtime_binding_value(
        binding: ProviderGenerationBinding,
    ) -> dict[str, object]:
        """Project verified runtime facts while keeping older progress records readable."""

        value: dict[str, object] = {
            "content_digest": binding.content_digest,
            "generation": binding.generation,
            "generation_digest": binding.generation_digest,
            "image_reference": binding.image_reference,
            "object_generation": binding.object_generation,
            "object_name": binding.object_name,
            "platform_source_revision": binding.platform_source_revision,
            "revision_name": binding.revision_name,
        }
        if binding.source_authority is not None:
            value["source_authority"] = binding.source_authority
        return value

    @staticmethod
    def _stage_id(context: StageContext) -> str:
        return str(context.stage.get("stage_id", ""))

    @staticmethod
    def _inputs(context: StageContext) -> dict[str, str]:
        return dict(context.inputs)

    @staticmethod
    def _provider_error(error: BaseException) -> DeploymentCommandError:
        return DeploymentCommandError(str(error) or "DEPLOYMENT_PROVIDER_FAILED")

    def create_terraform_plan(
        self,
        context: StageContext,
        request: PhasePlanRequest,
    ) -> TerraformPlanArtifact:
        try:
            rendered = self._renderer.render(context, request)
            stage_id = self._stage_id(context)
            bootstrap_remote = False
            initial_bootstrap = False
            if request.phase == "bootstrap":
                bootstrap_remote = self._provider.bootstrap_backend_ready()
                initial_bootstrap = not bootstrap_remote
                if initial_bootstrap:
                    contents = request.backend_path.read_bytes()
                    digest = "sha256:" + hashlib.sha256(contents).hexdigest()
                    if digest != request.backend_digest:
                        raise DeploymentCommandError(
                            "TERRAFORM_BACKEND_BINDING_MISMATCH"
                        )
                    request.backend_path.unlink()
            refresh_only = False
            shared_edge_tls_enabled: bool | None = None
            if request.phase in {"platform-foundation", "shared-edge"}:
                state_addresses = self._terraform.platform_state_addresses(
                    request,
                    rendered.terraform_root,
                )
            if request.phase == "platform-foundation":
                refresh_only = any(
                    address.startswith(_SHARED_EDGE_STATE_PREFIX)
                    for address in state_addresses
                )
            elif request.phase == "shared-edge":
                preserve_shared_edge_tls = (
                    stage_id == "shared-edge"
                    and _SHARED_EDGE_CERTIFICATE_STATE_ADDRESS in state_addresses
                )
                if preserve_shared_edge_tls:
                    rendered = self._renderer.render(
                        context,
                        request,
                        preserve_shared_edge_tls=True,
                    )
                shared_edge_tls_enabled = (
                    stage_id == "tls-readiness" or preserve_shared_edge_tls
                )
            plan = _RenderedPlan(
                request,
                rendered,
                initial_bootstrap,
                shared_edge_tls_enabled,
                foundation_egress_required=not refresh_only,
            )
            self._plans_by_stage[stage_id] = plan
            self._plans_by_request[id(request)] = plan
            return self._terraform.create_plan(
                request,
                rendered.terraform_root,
                rendered.variable_file,
                bootstrap_remote=bootstrap_remote,
                refresh_only=refresh_only,
            )
        except LocalDeploymentInputError as error:
            raise DeploymentCommandError(str(error)) from error
        except DeploymentCommandError:
            raise
        except (OSError, RuntimeError, ValueError) as error:
            raise DeploymentCommandError("TERRAFORM_PLAN_COMMAND_FAILED") from error

    @staticmethod
    def _validate_signing_key_ring_recovery(
        context: StageContext,
        request: PhasePlanRequest,
    ) -> None:
        if (
            context.environment != "staging"
            or context.stage.get("stage_id") != "foundation"
            or request.phase != "platform-foundation"
            or request.project_id != _PROJECT_ID
        ):
            raise DeploymentCommandError("TERRAFORM_RECOVERY_SCOPE_MISMATCH")

    def signing_key_ring_recovery_identity(
        self,
        context: StageContext,
        request: PhasePlanRequest,
    ) -> str:
        self._validate_signing_key_ring_recovery(context, request)
        try:
            return self._provider.signing_key_ring_identity()
        except DeploymentProviderError as error:
            raise self._provider_error(error) from error

    def clear_signing_key_ring_taint(
        self,
        context: StageContext,
        request: PhasePlanRequest,
        identity: str,
    ) -> None:
        self._validate_signing_key_ring_recovery(context, request)
        try:
            if self._provider.signing_key_ring_identity() != identity:
                raise DeploymentCommandError("SIGNING_KEY_RING_READBACK_MISMATCH")
            rendered_plan = self._plans_by_request[id(request)]
            self._terraform.clear_signing_key_ring_taint(
                request,
                rendered_plan.rendered.terraform_root,
            )
        except KeyError as error:
            raise DeploymentCommandError("TERRAFORM_PLAN_CONTEXT_MISSING") from error
        except DeploymentProviderError as error:
            raise self._provider_error(error) from error
        except DeploymentCommandError:
            raise
        except (OSError, RuntimeError, ValueError) as error:
            raise DeploymentCommandError("TERRAFORM_STATE_RECOVERY_FAILED") from error

    def apply_terraform_plan(
        self,
        request: PhasePlanRequest,
        plan: ExactTerraformPlan,
    ) -> None:
        try:
            rendered_plan = self._plans_by_request[id(request)]
            rendered = rendered_plan.rendered
            self._terraform.apply_plan(
                request,
                rendered.terraform_root,
                plan.saved_plan_path,
            )
            if rendered_plan.initial_bootstrap:
                declaration = next(
                    item
                    for item in backend_declarations(request.environment)
                    if item.phase == "bootstrap"
                )
                restored = render_backend_declaration(
                    declaration,
                    rendered.terraform_root.parent,
                    "bootstrap/backend.tf",
                )
                if (
                    restored.path.resolve() != request.backend_path.resolve()
                    or restored.digest != request.backend_digest
                ):
                    raise DeploymentCommandError(
                        "TERRAFORM_BACKEND_BINDING_MISMATCH"
                    )
                self._terraform.migrate_bootstrap_state(
                    request,
                    rendered.terraform_root,
                )
        except KeyError as error:
            raise DeploymentCommandError("TERRAFORM_PLAN_CONTEXT_MISSING") from error
        except DeploymentCommandError:
            raise
        except (OSError, RuntimeError, ValueError) as error:
            raise DeploymentCommandError("TERRAFORM_APPLY_COMMAND_FAILED") from error

    @staticmethod
    def _bootstrap_reference(value: object) -> str:
        output = _dict(value, "BOOTSTRAP_READBACK_INVALID")
        if (
            output.get("contract_version") != 1
            or output.get("output_kind") != "bootstrap"
            or output.get("environment") != "staging"
            or output.get("project_id") != _PROJECT_ID
            or output.get("region") != _REGION
            or output.get("state_owner") != "platform"
            or output.get("owner_id") != "app-platform"
            or not isinstance(output.get("lineages"), dict)
        ):
            raise DeploymentCommandError("BOOTSTRAP_READBACK_INVALID")
        return _canonical(output)

    def _foundation_references(
        self,
        value: object,
        *,
        require_application_egress: bool = True,
        require_member_directory: bool = False,
    ) -> tuple[str, str]:
        """Validate closed foundation output and optional live IAM posture."""

        output = _dict(value, "FOUNDATION_READBACK_INVALID")
        foundation = output.get("foundation")
        member_directory = (
            foundation.get("member_directory")
            if isinstance(foundation, dict)
            else None
        )
        if (
            output.get("contract_version") != 1
            or output.get("output_kind") != "platform-foundation"
            or output.get("environment") != "staging"
            or output.get("project_id") != _PROJECT_ID
            or output.get("region") != _REGION
            or output.get("hostname") != _HOSTNAME
            or not isinstance(foundation, dict)
            or foundation.get("configuration_bucket") != _CONFIGURATION_BUCKET
            or foundation.get("oauth_secret_id") != _OAUTH_STORE_TARGET
            or (
                require_application_egress
                and (
                    foundation.get("application_egress_mode") != "all-traffic"
                    or foundation.get("application_router_name")
                    != _APPLICATION_ROUTER
                    or foundation.get("application_nat_name") != _APPLICATION_NAT
                )
            )
            or (
                require_member_directory
                and (
                    not isinstance(member_directory, dict)
                    or member_directory.get("database_name")
                    != "app-platform-members"
                    or member_directory.get("database_reference")
                    != _MEMBER_DATABASE_REFERENCE
                    or member_directory.get("directory_collection_name")
                    != "platform-member-directory-v1"
                    or member_directory.get("member_collection_name")
                    != "platform-members-v1"
                    or member_directory.get("document_contract_version") != 1
                    or member_directory.get("member_reference_scheme")
                    != "pmr1-sha256"
                    or member_directory.get("required_composite_indexes") != []
                    or member_directory.get("runtime_principal")
                    != _EDGE_RUNTIME_PRINCIPAL
                    or member_directory.get("runtime_role")
                    != _MEMBER_RUNTIME_ROLE
                    or member_directory.get("runtime_permissions")
                    != ["datastore.entities.get"]
                    or member_directory.get("runtime_condition")
                    != _MEMBER_RUNTIME_CONDITION
                    or member_directory.get("runtime_can_enumerate") is not False
                    or member_directory.get("runtime_can_mutate") is not False
                    or member_directory.get("terraform_manages_members") is not False
                )
            )
        ):
            raise DeploymentCommandError("FOUNDATION_READBACK_INVALID")
        if require_member_directory:
            try:
                iam = self._provider.member_directory_iam_readback()
            except DeploymentProviderError as error:
                raise self._provider_error(error) from error
            if (
                iam.runtime_principal != _EDGE_RUNTIME_PRINCIPAL
                or iam.session_role != "roles/datastore.user"
                or iam.session_condition
                != "resource.name == 'projects/comfforts-platform-non-prod/databases/(default)'"
                or iam.member_role != _MEMBER_RUNTIME_ROLE
                or iam.member_permissions != ("datastore.entities.get",)
                or iam.member_condition != _MEMBER_RUNTIME_CONDITION
            ):
                raise DeploymentCommandError(
                    "MEMBER_DIRECTORY_IAM_READBACK_MISMATCH"
                )
        try:
            signing_version = self._provider.active_signing_key_version()
        except DeploymentProviderError as error:
            raise self._provider_error(error) from error
        reference = {**output, "signing_key_version": signing_version}
        return _canonical(reference), _OAUTH_STORE_TARGET

    @staticmethod
    def _edge_references(value: object, *, tls_enabled: bool) -> tuple[str, str]:
        output = _dict(value, "SHARED_EDGE_READBACK_INVALID")
        edge = output.get("edge")
        if (
            output.get("contract_version") != 1
            or output.get("output_kind") != "shared-edge"
            or output.get("environment") != "staging"
            or output.get("project_id") != _PROJECT_ID
            or output.get("region") != _REGION
            or not isinstance(edge, dict)
            or edge.get("hostname") != _HOSTNAME
            or edge.get("service_name") != "app-platform-edge"
            or not isinstance(edge.get("candidate_revision"), str)
            or not str(edge["candidate_revision"]).startswith(
                "app-platform-edge-g"
            )
            or edge.get("tls_enabled") is not tls_enabled
            or not isinstance(edge.get("reserved_address"), str)
            or _IPV4.fullmatch(str(edge["reserved_address"])) is None
        ):
            raise DeploymentCommandError("SHARED_EDGE_READBACK_INVALID")
        return _canonical(output), str(edge["reserved_address"])

    def readback_terraform(
        self,
        request: TerraformReadbackRequest,
    ) -> TerraformReadback:
        try:
            planned = self._plans_by_stage[request.stage_id]
        except KeyError:
            return TerraformReadback(False, blockers=("TERRAFORM_PLAN_CONTEXT_MISSING",))
        if (
            planned.request.phase != request.phase
            or planned.request.environment != request.environment
            or planned.request.source_revision != request.source_revision
        ):
            return TerraformReadback(False, blockers=("TERRAFORM_CONTEXT_MISMATCH",))
        try:
            output_name = {
                "bootstrap": "bootstrap_phase_output",
                "foundation": "foundation_phase_output",
                "shared-edge": "shared_edge_phase_output",
                "tls-readiness": "shared_edge_phase_output",
            }[request.stage_id]
            value = self._terraform.read_output(
                planned.request,
                planned.rendered.terraform_root,
                output_name,
            )
            if request.stage_id == "bootstrap":
                return TerraformReadback(
                    True,
                    (("backend-reference", self._bootstrap_reference(value)),),
                )
            if request.stage_id == "foundation":
                foundation, oauth_store_target = self._foundation_references(
                    value,
                    require_application_egress=(
                        planned.foundation_egress_required
                    ),
                )
                return TerraformReadback(
                    True,
                    (
                        ("foundation-reference", foundation),
                        ("oauth-secret-container", oauth_store_target),
                    ),
                )
            if request.stage_id == "shared-edge":
                if not isinstance(planned.shared_edge_tls_enabled, bool):
                    return TerraformReadback(
                        False,
                        blockers=("TERRAFORM_PLAN_CONTEXT_MISSING",),
                    )
                foundation_value = self._terraform.read_output(
                    planned.request,
                    planned.rendered.terraform_root,
                    "foundation_phase_output",
                )
                self._foundation_references(
                    foundation_value,
                    require_member_directory=True,
                )
                edge, address = self._edge_references(
                    value,
                    tls_enabled=planned.shared_edge_tls_enabled,
                )
                return TerraformReadback(
                    True,
                    (
                        ("edge-reference", edge),
                        ("hostname", _HOSTNAME),
                        ("reserved-address", address),
                    ),
                )
            if planned.shared_edge_tls_enabled is not True:
                return TerraformReadback(
                    False,
                    blockers=("TERRAFORM_PLAN_CONTEXT_MISSING",),
                )
            self._edge_references(value, tls_enabled=True)
            certificate = self._provider.certificate_readback()
            return TerraformReadback(
                True,
                (("certificate-reference", certificate.reference),)
                if certificate.ready
                else (),
                blockers=() if certificate.ready else ("CERTIFICATE_READINESS_PENDING",),
                ready=certificate.ready,
            )
        except DeploymentCommandError:
            raise
        except (DeploymentProviderError, OSError, RuntimeError, ValueError) as error:
            raise self._provider_error(error) from error

    def read_stage(self, context: StageContext) -> StageReadback:
        """Check current provider facts against the previous stages' exact outputs."""

        stage_id = self._stage_id(context)
        if stage_id == "preflight":
            return StageReadback(True)
        if stage_id == "readback":
            try:
                certificate = self._provider.certificate_readback()
                if self._runtime_provider is None:
                    raise DeploymentCommandError(
                        "RUNTIME_ACTIVATION_ADAPTER_UNAVAILABLE"
                    )
                expected = _object(
                    self._inputs(context)[
                        "runtime-activation.active-runtime-binding"
                    ],
                    "ACTIVE_RUNTIME_BINDING_INVALID",
                )
                observed = self._runtime_provider.read_active_binding(
                    context.environment
                )
            except DeploymentCommandError:
                raise
            except (KeyError, DeploymentProviderError, RuntimeError, ValueError) as error:
                raise self._provider_error(error) from error
            if not certificate.ready:
                return StageReadback(False, blockers=("CERTIFICATE_READINESS_PENDING",))
            if expected != self._runtime_binding_value(observed):
                return StageReadback(
                    False,
                    blockers=("ACTIVE_RUNTIME_BINDING_MISMATCH",),
                )
            return StageReadback(True)
        raise DeploymentCommandError("READBACK_STAGE_UNAVAILABLE")

    def prepare_action(self, context: StageContext) -> ActionProposal:
        stage_id = self._stage_id(context)
        if stage_id == "bootstrap-services":
            return ActionProposal(
                "enable-bootstrap-provider-services",
                {"services": [
                    "serviceusage.googleapis.com",
                    "storage.googleapis.com",
                    "cloudresourcemanager.googleapis.com",
                ]},
            )
        if stage_id == "image-publish":
            return ActionProposal(
                "publish-source-bound-shared-edge-image",
                {
                    "package": (
                        f"{_REGION}-docker.pkg.dev/{_PROJECT_ID}/"
                        "app-platform-images/shared-edge"
                    ),
                    "source_revision": context.source_revision,
                },
            )
        if stage_id == "generation-publish":
            active = self._active_generation_binding()
            if active is not None:
                return ActionProposal(
                    "preserve-active-registration-generation",
                    {
                        "generation": active.generation,
                        "generation_digest": active.generation_digest,
                        "object_generation": active.object_generation,
                        "object_name": active.object_name,
                        "purpose": "bind-current-runtime-to-active-generation",
                    },
                )
            generation = initial_generation(context.source_revision)
            return ActionProposal(
                "publish-initial-registration-generation",
                {
                    "generation": 1,
                    "object_name": generation.object_name,
                    "purpose": "ensure-empty-registration-generation",
                },
            )
        if stage_id == "runtime-activation":
            expected = self._expected_runtime_binding(context)
            return ActionProposal(
                "activate-source-bound-shared-edge-runtime",
                self._runtime_binding_value(expected),
            )
        raise DeploymentCommandError("DEPLOYMENT_ACTION_UNAVAILABLE")

    def execute_action(self, context: StageContext, action: ExactAction) -> None:
        """Execute one approved action after rechecking the reviewed provider binding."""

        proposal = self.prepare_action(context)
        if action.action != proposal.action or action.summary != proposal.summary:
            raise DeploymentCommandError("DEPLOYMENT_ACTION_BINDING_MISMATCH")
        try:
            if action.action == "enable-bootstrap-provider-services":
                self._provider.enable_bootstrap_services()
            elif action.action == "publish-source-bound-shared-edge-image":
                self._provider.publish_shared_edge_image(context.source_revision)
            elif action.action == "publish-initial-registration-generation":
                self._provider.publish_initial_generation(
                    initial_generation(context.source_revision)
                )
            elif action.action == "preserve-active-registration-generation":
                if self._active_generation_binding() is None:
                    raise DeploymentCommandError(
                        "ACTIVE_REGISTRATION_GENERATION_UNAVAILABLE"
                    )
            elif action.action == "activate-source-bound-shared-edge-runtime":
                if self._runtime_provider is None:
                    raise DeploymentCommandError(
                        "RUNTIME_ACTIVATION_ADAPTER_UNAVAILABLE"
                    )
                expected = self._expected_runtime_binding(context)
                candidate = self._runtime_provider.read_revision_binding(
                    context.environment,
                    expected.revision_name,
                )
                if candidate != expected:
                    raise DeploymentCommandError(
                        "RUNTIME_ACTIVATION_CANDIDATE_MISMATCH"
                    )
                activated = self._runtime_provider.activate(
                    context.environment,
                    expected.revision_name,
                    expected.generation_digest,
                    "apply",
                )
                if (
                    not activated.activated
                    or activated.active_revision_name != expected.revision_name
                    or activated.active_generation_digest
                    != expected.generation_digest
                ):
                    raise DeploymentCommandError(
                        "RUNTIME_ACTIVATION_FAILED"
                    )
            else:
                raise DeploymentCommandError("DEPLOYMENT_ACTION_UNAVAILABLE")
        except DeploymentCommandError:
            raise
        except (DeploymentProviderError, RuntimeError, ValueError) as error:
            raise self._provider_error(error) from error

    def readback_action(self, context: StageContext) -> StageReadback:
        """Close an action only after provider readback agrees with its approved inputs."""

        stage_id = self._stage_id(context)
        try:
            if stage_id == "bootstrap-services":
                ready = self._provider.bootstrap_services_ready()
                return StageReadback(
                    ready,
                    (),
                    () if ready else ("BOOTSTRAP_SERVICES_READBACK_MISMATCH",),
                )
            if stage_id == "image-publish":
                image = self._provider.read_shared_edge_image(context.source_revision)
                return StageReadback(
                    image is not None,
                    (("shared-edge-image-digest", image),) if image else (),
                    () if image else ("EDGE_IMAGE_READBACK_MISSING",),
                )
            if stage_id == "generation-publish":
                reference = self._active_generation_reference()
                if reference is None:
                    reference = self._provider.read_initial_generation()
                return StageReadback(
                    True,
                    ((
                        "registration-generation-reference",
                        reference,
                    ),),
                )
            if stage_id == "runtime-activation":
                if self._runtime_provider is None:
                    raise DeploymentCommandError(
                        "RUNTIME_ACTIVATION_ADAPTER_UNAVAILABLE"
                    )
                expected = self._expected_runtime_binding(context)
                observed = self._runtime_provider.read_active_binding(
                    context.environment
                )
                if observed != expected:
                    return StageReadback(
                        False,
                        blockers=("ACTIVE_RUNTIME_BINDING_MISMATCH",),
                    )
                if self._runtime_recorder is not None:
                    self._runtime_recorder.record_active_runtime(observed)
                return StageReadback(
                    True,
                    ((
                        "active-runtime-binding",
                        _canonical(self._runtime_binding_value(observed)),
                    ),),
                )
        except DeploymentCommandError:
            raise
        except (DeploymentProviderError, RuntimeError, ValueError) as error:
            raise self._provider_error(error) from error
        raise DeploymentCommandError("DEPLOYMENT_ACTION_UNAVAILABLE")

    def prepare_manual_checkpoint(self, context: StageContext) -> ManualCheckpoint:
        stage_id = self._stage_id(context)
        if stage_id == "oauth-configuration":
            return ManualCheckpoint(
                "provider-console",
                (
                    ("project_id", _PROJECT_ID),
                    ("branding_console_url", _OAUTH_BRANDING_CONSOLE),
                    ("clients_console_url", _OAUTH_CLIENTS_CONSOLE),
                    (
                        "oauth_store_console_url",
                        _OAUTH_STORE_CONSOLE,
                    ),
                    ("application_name", "Comfforts Apps Staging"),
                    ("application_type", "Web application"),
                    ("audience", "External"),
                    ("publishing_status", "Testing"),
                    ("support_email", self._session.active_account),
                    ("homepage_url", f"https://{_HOSTNAME}"),
                    ("authorized_domain", "comfforts.com"),
                    ("authorized_origin", f"https://{_HOSTNAME}"),
                    (
                        "redirect_uri",
                        f"https://{_HOSTNAME}/_platform/auth/callback",
                    ),
                    (
                        "oauth_store_target",
                        _OAUTH_STORE_TARGET,
                    ),
                ),
            )
        if stage_id == "external-dns":
            try:
                inputs = self._inputs(context)
                address = inputs["shared-edge.reserved-address"]
                hostname = inputs["shared-edge.hostname"]
            except KeyError as error:
                raise DeploymentCommandError("DNS_INPUT_MISSING") from error
            if hostname != _HOSTNAME:
                raise DeploymentCommandError("DNS_HOSTNAME_INVALID")
            if _IPV4.fullmatch(address) is None:
                raise DeploymentCommandError("DNS_ADDRESS_INVALID")
            try:
                existing = self._dns.read(address)
            except DnsReadbackError as error:
                raise DeploymentCommandError(str(error)) from error
            return ManualCheckpoint(
                "external-dns",
                (
                    ("provider", "Squarespace"),
                    ("dns_console_url", _DNS_CONSOLE),
                    ("dns_zone", "comfforts.com"),
                    ("record_type", "A"),
                    ("record_name", "apps-staging"),
                    ("hostname", hostname),
                    ("address", address),
                    (
                        "record_status",
                        "verified" if existing.ready else "reconcile",
                    ),
                    ("ttl_seconds", "1800"),
                ),
            )
        raise DeploymentCommandError("MANUAL_CHECKPOINT_UNAVAILABLE")

    def verify_manual_checkpoint(
        self,
        context: StageContext,
        attempt: int,
        supplied_inputs: tuple[tuple[str, str], ...],
    ) -> CheckpointVerification:
        del attempt
        stage_id = self._stage_id(context)
        if stage_id == "oauth-configuration":
            supplied = dict(supplied_inputs)
            client_id = supplied.get("oauth-client-id", "")
            if (
                len(supplied) != 1
                or _CLIENT_ID.fullmatch(client_id) is None
            ):
                return CheckpointVerification(
                    "failed",
                    blockers=("OAUTH_CLIENT_ID_INVALID",),
                )
            try:
                secret_version = self._provider.oauth_secret_version()
            except DeploymentProviderError as error:
                raise self._provider_error(error) from error
            return CheckpointVerification(
                "succeeded",
                (
                    ("oauth-client-id", client_id),
                    ("oauth-secret-version", secret_version),
                ),
                "operator-attested",
            )
        if stage_id == "external-dns":
            if supplied_inputs:
                return CheckpointVerification(
                    "failed",
                    blockers=("DNS_CHECKPOINT_INPUT_PROHIBITED",),
                )
            address = self._inputs(context).get("shared-edge.reserved-address", "")
            try:
                result = self._dns.read(address)
            except DnsReadbackError as error:
                raise DeploymentCommandError(str(error)) from error
            if not result.ready:
                return CheckpointVerification(
                    "waiting",
                    blockers=("DNS_PROPAGATION_PENDING",),
                )
            return CheckpointVerification(
                "succeeded",
                (),
                "provider-verified",
            )
        raise DeploymentCommandError("MANUAL_CHECKPOINT_UNAVAILABLE")


__all__ = (
    "DeploymentDns",
    "DeploymentProvider",
    "DeploymentTerraform",
    "LocalDeploymentCommands",
)
