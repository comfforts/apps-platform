"""Closed Google Cloud readback and bounded staging deployment actions."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import socket
import stat
import subprocess
from typing import TYPE_CHECKING, Any, Callable, Iterator, Protocol

import httpx

from infrastructure.operator.artifact_registry import (
    ArtifactRegistryInventory,
    ArtifactRegistryReadbackError,
    delete_registry_version,
    read_artifact_registry_inventory,
    read_registry_tag_immutability,
    restore_registry_tag_immutability,
    registry_version_exists,
    write_registry_tag_immutability,
)
from infrastructure.operator.cloud_run_retention import (
    RetentionRevision,
    RetentionService,
    read_cloud_run_retention_revision,
    read_cloud_run_retention_service,
)
from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings
from infrastructure.operator.diagnostics import capture_private_command_failure
from infrastructure.operator.fixture_lifecycle import FixtureRuntimeTarget, fixture_runtime_targets
from infrastructure.operator.local_deployment import (
    InitialGeneration,
    LocalDeploymentInputError,
    OperatorSessionFacts,
    existing_initial_generation_reference,
)
from infrastructure.operator.project_connections import (
    FIXTURE_ARTIFACT_REPOSITORY,
    NETWORK_REFERENCE,
    SUBNETWORK_REFERENCE,
)
from infrastructure.operator.provider_commands import (
    ProviderCommandRequest,
    ProviderCommandResult,
)
from infrastructure.operator.registry_coordination import (
    RegistryCoordinationError,
    RegistryLease,
    StagingRegistryCoordinator,
    active_protected_reference_workflow,
    protected_reference_effect,
)
from infrastructure.operator.registry_lock_storage import GcsRegistryLockStore

if TYPE_CHECKING:
    from infrastructure.operator.integration import ApplicationProjectConnection


_ALLOWED_ENVIRONMENT = {
    "CLOUDSDK_CONFIG",
    "CLOUDSDK_CORE_DISABLE_PROMPTS",
    "CLOUDSDK_PYTHON_SITEPACKAGES",
}
_ALLOWED_COMMANDS = {
    ("artifacts", "docker", "images", "describe"),
    ("auth", "print-access-token"),
    ("builds", "submit"),
    ("compute", "ssl-certificates", "describe"),
    ("kms", "keys", "versions", "list"),
    ("kms", "keyrings", "describe"),
    ("iam", "roles", "describe"),
    ("projects", "get-iam-policy"),
    ("secrets", "versions", "list"),
    ("services", "enable"),
    ("services", "list"),
    ("storage", "cat"),
    ("storage", "buckets", "describe"),
    ("storage", "cp"),
    ("storage", "objects", "describe"),
}
_PROHIBITED_ARGUMENT_PREFIXES = (
    "--access-token-file=",
    "--account=",
    "--billing-project=",
    "--configuration=",
    "--credential-file-override=",
    "--impersonate-service-account=",
)
_BOOTSTRAP_SERVICES = (
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
    "cloudresourcemanager.googleapis.com",
)
_PROJECT_ID = "comfforts-platform-non-prod"
_PROJECT_NUMBER = "455651441682"
_REGION = "us-west1"
_CONFIGURATION_BUCKET = "comfforts-ap-stg-455651441682-configuration"
_BOOTSTRAP_BUCKET = "comfforts-ap-stg-455651441682-platform-state"
_OAUTH_SECRET = "app-platform-edge-oauth"
_SIGNING_KEY_RING = "app-platform"
_SIGNING_KEY = "edge-signing"
_CERTIFICATE = "app-platform-edge-certificate"
_HOSTNAME = "apps-staging.comfforts.com"
_IMAGE_PACKAGE = (
    f"{_REGION}-docker.pkg.dev/{_PROJECT_ID}/app-platform-images/shared-edge"
)
_EDGE_RUNTIME_PRINCIPAL = (
    "serviceAccount:app-platform-edge-runtime@"
    f"{_PROJECT_ID}.iam.gserviceaccount.com"
)
_SESSION_DATABASE_REFERENCE = f"projects/{_PROJECT_ID}/databases/(default)"
_MEMBER_DATABASE_REFERENCE = (
    f"projects/{_PROJECT_ID}/databases/app-platform-members"
)
_MEMBER_RUNTIME_ROLE_ID = "appPlatformMemberReader"
_MEMBER_RUNTIME_ROLE = (
    f"projects/{_PROJECT_ID}/roles/{_MEMBER_RUNTIME_ROLE_ID}"
)
_MEMBER_RUNTIME_PERMISSIONS = ("datastore.entities.get",)
_PROJECT_ID_PATTERN = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_SOURCE_REVISION = re.compile(r"[0-9a-f]{40}")
_BEARER_TOKEN = re.compile(rb"[A-Za-z0-9._~+/-]+=*")
_VERSION_REFERENCE = re.compile(
    r"projects/comfforts-platform-non-prod/locations/us-west1/keyRings/"
    r"app-platform/cryptoKeys/edge-signing/cryptoKeyVersions/[1-9][0-9]*"
)


class DeploymentProviderError(RuntimeError):
    """Coarse provider failure that never contains raw command output."""

    def __init__(
        self,
        code: str,
        diagnostic: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.diagnostic = dict(diagnostic or {})


class DeploymentProviderRunner(Protocol):
    """Execute one closed deployment-provider command and return its private result."""

    def run(self, request: ProviderCommandRequest) -> ProviderCommandResult: ...


def _registry_token_arguments(session: OperatorSessionFacts) -> tuple[str, ...]:
    """Bind token readback to the verified human account in the staging project."""

    return (
        "auth",
        "print-access-token",
        session.active_account,
        f"--project={_PROJECT_ID}",
        "--quiet",
        "--verbosity=error",
    )


class ClosedDeploymentGcloudRunner:
    """Run only fixed deployment command families through the human Cloud SDK session."""

    def __init__(
        self,
        executable: Path,
        working_root: Path,
        cloud_sdk_configuration: Path,
        *,
        session: OperatorSessionFacts | None = None,
    ) -> None:
        """Bind executable, workspace, and SDK configuration to the caller's session."""

        self._executable = executable.resolve()
        self._working_root = working_root.resolve()
        self._cloud_sdk_configuration = cloud_sdk_configuration.resolve()
        self._session = session

    def validate(self, request: ProviderCommandRequest) -> None:
        """Reject requests outside the approved command, session, and input boundary."""

        if len(request.argv) < 3 or Path(request.argv[0]).resolve() != self._executable:
            raise ValueError("deployment provider command is outside the approved set")
        if not any(
            request.argv[1 : 1 + len(command)] == command
            for command in _ALLOWED_COMMANDS
        ):
            raise ValueError("deployment provider command is outside the approved set")
        if request.argv[1:3] == ("auth", "print-access-token") and (
            self._session is None or request.argv[1:] != _registry_token_arguments(self._session)
        ):
            raise ValueError("registry access token requires the verified operator session")
        cwd = request.cwd.resolve()
        if cwd != self._working_root and self._working_root not in cwd.parents:
            raise ValueError("deployment provider working directory escapes its root")
        if request.cwd.is_symlink() or not cwd.is_dir():
            raise ValueError("deployment provider working directory is not real")
        if not 1 <= request.timeout_seconds <= 900:
            raise ValueError("deployment provider timeout is outside the approved bound")
        names = [name for name, _ in request.environment]
        if len(names) != len(set(names)) or set(names) != _ALLOWED_ENVIRONMENT:
            raise ValueError("deployment provider environment is not closed")
        if dict(request.environment)["CLOUDSDK_CONFIG"] != str(
            self._cloud_sdk_configuration
        ):
            raise ValueError("deployment provider Cloud SDK configuration is not approved")
        if any(
            argument == "--async"
            or argument.startswith(_PROHIBITED_ARGUMENT_PREFIXES)
            for argument in request.argv[1:]
        ):
            raise ValueError("deployment provider command contains a prohibited argument")
        if request.stdin is not None:
            if request.argv[1:3] != ("storage", "cp"):
                raise ValueError("deployment provider input is allowed only for object creation")
            if len(request.stdin) > 16 * 1024 * 1024:
                raise ValueError("deployment provider input exceeds the approved bound")

    def run(self, request: ProviderCommandRequest) -> ProviderCommandResult:
        """Execute a bounded command and fence configuration publication."""

        self.validate(request)
        with protected_reference_effect() if request.argv[1:3] == ("storage", "cp") else nullcontext():
            completed = subprocess.run(
                list(request.argv),
                cwd=request.cwd,
                env=dict(request.environment),
                input=request.stdin,
                check=False,
                capture_output=True,
                timeout=request.timeout_seconds,
            )
        return ProviderCommandResult(
            completed.returncode,
            completed.stdout,
            completed.stderr,
        )


@dataclass(frozen=True, slots=True)
class CertificateReadback:
    reference: str
    status: str
    domain_status: str

    @property
    def ready(self) -> bool:
        return self.status == "ACTIVE" and self.domain_status == "ACTIVE"


@dataclass(frozen=True, slots=True)
class FixtureRuntimeReadback:
    """Provider observations for one fixture attachment and its referenced revisions."""

    target: FixtureRuntimeTarget
    service: RetentionService | None
    revisions: tuple[RetentionRevision, ...] = ()


@dataclass(frozen=True, slots=True)
class MemberDirectoryIamReadback:
    """Closed runtime IAM posture for isolated session and member databases."""

    runtime_principal: str
    session_role: str
    session_condition: str
    member_role: str
    member_permissions: tuple[str, ...]
    member_condition: str


class GcloudDeploymentProvider:
    """Perform bounded staging actions, including guarded immutable image publication."""

    def __init__(
        self,
        *,
        executable: Path,
        cloud_sdk_configuration: Path,
        working_root: Path,
        runner: DeploymentProviderRunner,
        fixture_project_id: str,
        private_state_root: Path | None = None,
        session: OperatorSessionFacts | None = None,
        image_bindings: Callable[[str], DeploymentImageBindings] | None = None,
        fixture_connection: Callable[[], ApplicationProjectConnection] | None = None,
        registry_coordinator: StagingRegistryCoordinator | None = None,
    ) -> None:
        """Bind verified session facts and the deployment history required for image writes."""

        self._executable = executable.resolve()
        self._cloud_sdk_configuration = cloud_sdk_configuration.resolve()
        self._working_root = working_root.resolve()
        self._runner = runner
        self._session = session
        self._image_bindings = image_bindings
        self._fixture_connection = fixture_connection
        self._registry_coordinator = registry_coordinator
        if (
            _PROJECT_ID_PATTERN.fullmatch(fixture_project_id) is None
            or fixture_project_id == _PROJECT_ID
        ):
            raise ValueError("fixture project ID must be explicit and separate")
        self._fixture_project_id = fixture_project_id
        self._fixture_image_package = (
            f"{_REGION}-docker.pkg.dev/{fixture_project_id}/"
            f"{FIXTURE_ARTIFACT_REPOSITORY}/fixture"
        )
        self._private_state_root: Path | None = None
        if not self._executable.is_file():
            raise ValueError("an absolute Cloud SDK executable is required")
        if (
            not self._cloud_sdk_configuration.is_dir()
            or self._cloud_sdk_configuration.is_symlink()
        ):
            raise ValueError("Cloud SDK configuration must be a real directory")
        if not self._working_root.is_dir() or self._working_root.is_symlink():
            raise ValueError("deployment provider working root must be real")
        if private_state_root is not None:
            resolved_state = private_state_root.resolve()
            if (
                private_state_root.is_symlink()
                or not resolved_state.is_dir()
                or stat.S_IMODE(resolved_state.stat().st_mode) & 0o077
            ):
                raise ValueError("deployment diagnostics require private operator state")
            self._private_state_root = resolved_state

    def _environment(self) -> tuple[tuple[str, str], ...]:
        """Return the closed environment used by Cloud SDK subprocesses."""

        return (
            ("CLOUDSDK_CONFIG", str(self._cloud_sdk_configuration)),
            ("CLOUDSDK_CORE_DISABLE_PROMPTS", "1"),
            ("CLOUDSDK_PYTHON_SITEPACKAGES", "0"),
        )

    def _request(
        self,
        *arguments: str,
        stdin: bytes | None = None,
        timeout_seconds: int = 300,
    ) -> ProviderCommandRequest:
        """Assemble exact command arguments, environment, and optional private input."""

        return ProviderCommandRequest(
            argv=(str(self._executable), *arguments),
            cwd=self._working_root,
            environment=self._environment(),
            stdin=stdin,
            timeout_seconds=timeout_seconds,
        )

    def _try(
        self,
        *arguments: str,
        stdin: bytes | None = None,
        timeout_seconds: int = 300,
    ) -> ProviderCommandResult:
        """Run a closed command and map execution failures to one public blocker."""

        try:
            return self._runner.run(
                self._request(
                    *arguments,
                    stdin=stdin,
                    timeout_seconds=timeout_seconds,
                )
            )
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise DeploymentProviderError("PROVIDER_COMMAND_REJECTED") from error

    def _run(
        self,
        code: str,
        *arguments: str,
        stdin: bytes | None = None,
        timeout_seconds: int = 300,
    ) -> ProviderCommandResult:
        """Return a successful private command result or raise the supplied safe code."""

        result = self._try(
            *arguments,
            stdin=stdin,
            timeout_seconds=timeout_seconds,
        )
        if result.returncode != 0:
            raise DeploymentProviderError(code)
        return result

    def _common(self, project_id: str = _PROJECT_ID) -> tuple[str, ...]:
        return (f"--project={project_id}", "--quiet")

    def _run_common(
        self,
        code: str,
        *arguments: str,
        stdin: bytes | None = None,
        timeout_seconds: int = 300,
    ) -> ProviderCommandResult:
        return self._run(
            code,
            *arguments,
            *self._common(),
            stdin=stdin,
            timeout_seconds=timeout_seconds,
        )

    def _run_cloud_build(
        self,
        build_failure_code: str,
        config_failure_code: str,
        phase: str,
        *arguments: str,
        project_id: str = _PROJECT_ID,
    ) -> ProviderCommandResult:
        result = self._try(
            *arguments,
            *self._common(project_id),
            timeout_seconds=900,
        )
        if result.returncode == 0:
            return result
        diagnostic_metadata = capture_private_command_failure(
            self._private_state_root,
            environment="staging",
            operation="cloud-build",
            phase=phase,
            stdout=result.stdout,
            stderr=result.stderr,
        )
        diagnostic = result.stderr[: 64 * 1024]
        if all(
            marker in diagnostic
            for marker in (
                b"interpreting ",
                b" as build config:",
                b"Expected type <class 'str'> for field value",
            )
        ):
            raise DeploymentProviderError(
                config_failure_code,
                diagnostic_metadata,
            )
        raise DeploymentProviderError(build_failure_code, diagnostic_metadata)

    @staticmethod
    def _json(code: str, payload: bytes) -> Any:
        if len(payload) > 4 * 1024 * 1024:
            raise DeploymentProviderError(code)
        try:
            return json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DeploymentProviderError(code) from error

    def enable_bootstrap_services(self) -> None:
        self._run_common(
            "BOOTSTRAP_SERVICE_ENABLE_FAILED",
            "services",
            "enable",
            *_BOOTSTRAP_SERVICES,
        )

    def bootstrap_services_ready(self) -> bool:
        service_filter = " OR ".join(
            f"config.name={service}" for service in _BOOTSTRAP_SERVICES
        )
        result = self._run_common(
            "BOOTSTRAP_SERVICE_READBACK_FAILED",
            "services",
            "list",
            "--enabled",
            f"--filter={service_filter}",
            "--format=value(config.name)",
        )
        enabled_services = set(result.stdout.splitlines())
        return all(service.encode() in enabled_services for service in _BOOTSTRAP_SERVICES)

    def bootstrap_backend_ready(self) -> bool:
        result = self._try(
            "storage",
            "buckets",
            "describe",
            f"gs://{_BOOTSTRAP_BUCKET}",
            "--format=value(name)",
            *self._common(),
        )
        if result.returncode != 0:
            return False
        if result.stdout.strip() != _BOOTSTRAP_BUCKET.encode("ascii"):
            raise DeploymentProviderError("BOOTSTRAP_BACKEND_READBACK_INVALID")
        return True

    def signing_key_ring_identity(self) -> str:
        expected = (
            f"projects/{_PROJECT_ID}/locations/{_REGION}/keyRings/"
            f"{_SIGNING_KEY_RING}"
        )
        try:
            observed = self._run_common(
                "SIGNING_KEY_RING_READBACK_FAILED",
                "kms",
                "keyrings",
                "describe",
                _SIGNING_KEY_RING,
                f"--location={_REGION}",
                "--format=value(name)",
            ).stdout.decode("ascii", errors="strict").strip()
        except UnicodeDecodeError as error:
            raise DeploymentProviderError(
                "SIGNING_KEY_RING_READBACK_INVALID"
            ) from error
        if observed != expected:
            raise DeploymentProviderError("SIGNING_KEY_RING_READBACK_MISMATCH")
        return observed

    def publish_initial_generation(self, generation: InitialGeneration) -> str:
        object_uri = f"gs://{_CONFIGURATION_BUCKET}/{generation.object_name}"
        self._try(
            "storage",
            "cp",
            "-",
            object_uri,
            "--if-generation-match=0",
            *self._common(),
            stdin=generation.contents,
        )
        return self.read_initial_generation()

    def read_initial_generation(self) -> str:
        object_name = "generations/1/compiled.json"
        object_uri = f"gs://{_CONFIGURATION_BUCKET}/{object_name}"
        metadata = self._json(
            "GENERATION_OBJECT_READBACK_INVALID",
            self._run_common(
                "GENERATION_OBJECT_READBACK_FAILED",
                "storage",
                "objects",
                "describe",
                object_uri,
                "--format=json",
            ).stdout,
        )
        if not isinstance(metadata, dict):
            raise DeploymentProviderError("GENERATION_OBJECT_READBACK_INVALID")
        try:
            object_generation = int(metadata["generation"])
        except (KeyError, TypeError, ValueError) as error:
            raise DeploymentProviderError("GENERATION_OBJECT_READBACK_INVALID") from error
        if object_generation < 1:
            raise DeploymentProviderError("GENERATION_OBJECT_READBACK_INVALID")
        contents = self._run_common(
            "GENERATION_OBJECT_CONTENT_READBACK_FAILED",
            "storage",
            "cat",
            f"{object_uri}#{object_generation}",
        ).stdout
        try:
            return existing_initial_generation_reference(contents, object_generation)
        except LocalDeploymentInputError as error:
            raise DeploymentProviderError(str(error)) from error

    def _read_image(
        self,
        package: str,
        source_revision: str,
        invalid_code: str,
        project_id: str = _PROJECT_ID,
    ) -> str | None:
        """Resolve one source tag to a package digest through the closed Cloud SDK command."""

        if _SOURCE_REVISION.fullmatch(source_revision) is None:
            raise ValueError("source revision must be exact")
        tagged_image = f"{package}:source-{source_revision}"
        result = self._try(
            "artifacts",
            "docker",
            "images",
            "describe",
            tagged_image,
            "--format=value(image_summary.digest)",
            *self._common(project_id),
        )
        if result.returncode != 0:
            return None
        digest = result.stdout.decode("ascii", errors="strict").strip()
        if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
            raise DeploymentProviderError(invalid_code)
        return f"{package}@{digest}"

    def read_shared_edge_image(self, source_revision: str) -> str | None:
        """Read Shared Edge's source tag and check retained evidence when configured."""

        reference = self._read_image(
            _IMAGE_PACKAGE,
            source_revision,
            "EDGE_IMAGE_READBACK_INVALID",
        )
        self._verify_image_binding(_IMAGE_PACKAGE, source_revision, reference)
        return reference

    @property
    def shared_edge_image_package(self) -> str:
        """Return the same closed package used by Shared Edge image publication."""

        return _IMAGE_PACKAGE

    def _retention_http_client(self) -> httpx.Client:
        """Build a short-lived, redirect-free REST client from the verified account."""

        if self._session is None:
            raise DeploymentProviderError("RETENTION_REGISTRY_SESSION_UNAVAILABLE")
        try:
            result = self._run(
                "RETENTION_REGISTRY_SESSION_UNAVAILABLE",
                *_registry_token_arguments(self._session),
                timeout_seconds=30,
            )
        except DeploymentProviderError:
            raise DeploymentProviderError("RETENTION_REGISTRY_SESSION_UNAVAILABLE") from None
        token = result.stdout.strip()
        if len(token) > 8192 or _BEARER_TOKEN.fullmatch(token) is None:
            raise DeploymentProviderError("RETENTION_REGISTRY_SESSION_INVALID")
        return httpx.Client(
            headers={
                "Authorization": f"Bearer {token.decode('ascii')}",
                "X-Goog-User-Project": _PROJECT_ID,
            },
            follow_redirects=False,
            timeout=10.0,
            trust_env=False,
        )

    def read_retention_service(self, environment: str) -> RetentionService | None:
        """Read the exact staging Shared Edge service with the verified human SDK account."""

        if environment != "staging":
            raise DeploymentProviderError("RETENTION_RUNTIME_ENVIRONMENT_INVALID")
        with self._retention_http_client() as client:
            return read_cloud_run_retention_service(
                client, project=_PROJECT_ID, project_number=_PROJECT_NUMBER,
                region=_REGION, service="app-platform-edge",
            )

    def read_shared_edge_registry(
        self, *, allow_empty: bool = False, require_immutable: bool = True,
    ) -> ArtifactRegistryInventory:
        """Read the staging Shared Edge package through the fixed Artifact Registry REST API."""

        return self._read_retention_registry(
            _IMAGE_PACKAGE,
            _PROJECT_NUMBER,
            {"environment": "staging", "managed_by": "terraform", "state_owner": "platform"},
            require_cleanup_dry_run=True,
            allow_empty=allow_empty,
            require_immutable=require_immutable,
        )

    def _read_retention_registry(
        self, package: str, project_number: str, labels: dict[str, str], *, require_cleanup_dry_run: bool,
        allow_empty: bool,
        require_immutable: bool,
    ) -> ArtifactRegistryInventory:
        """Read a verified package and translate failures to the deployment provider boundary."""

        with self._retention_http_client() as client:
            try:
                return read_artifact_registry_inventory(
                    client,
                    package=package,
                    project_number=project_number,
                    labels=labels,
                    require_cleanup_dry_run=require_cleanup_dry_run,
                    allow_empty=allow_empty,
                    require_immutable=require_immutable,
                )
            except ArtifactRegistryReadbackError as error:
                raise DeploymentProviderError(str(error)) from None

    def _require_fixture_retention_connection(self, connection: ApplicationProjectConnection) -> None:
        """Restrict fixture reads to the dedicated project and reviewed staging connection."""

        if (
            connection.environment != "staging"
            or connection.project_id != self._fixture_project_id
            or not isinstance(connection.project_number, str)
            or re.fullmatch(r"[1-9][0-9]{5,18}", connection.project_number) is None
            or connection.project_number == _PROJECT_NUMBER
            or connection.host_project_id != _PROJECT_ID
            or connection.host_project_number != _PROJECT_NUMBER
            or connection.region != _REGION
            or connection.network_reference != NETWORK_REFERENCE
            or connection.subnetwork_reference != SUBNETWORK_REFERENCE
            or connection.egress_mode != "all-traffic"
        ):
            raise DeploymentProviderError("RETENTION_FIXTURE_CONNECTION_MISMATCH")

    def read_fixture_registry(
        self, connection: ApplicationProjectConnection, *, allow_empty: bool = False, require_immutable: bool = True,
    ) -> ArtifactRegistryInventory:
        """Read the shared fixture package with its bootstrap-managed repository posture."""

        self._require_fixture_retention_connection(connection)
        return self._read_retention_registry(
            self._fixture_image_package,
            connection.project_number,
            {"environment": "qualification", "state_owner": "application"},
            require_cleanup_dry_run=False,
            allow_empty=allow_empty,
            require_immutable=require_immutable,
        )

    @property
    def fixture_image_package(self) -> str:
        """Return the closed package shared by fixture publication, readback, and destruction."""

        return self._fixture_image_package

    def read_fixture_runtime(self, connection: ApplicationProjectConnection) -> tuple[FixtureRuntimeReadback, ...]:
        """Read every fixture attachment, its traffic, and its exact resolved image digests.

        Keep a 404 in the snapshot for later corroboration with fixture records.
        A denied, malformed, or incomplete response aborts the whole readback.
        """

        self._require_fixture_retention_connection(connection)
        observations = []
        with self._retention_http_client() as client:
            for target in fixture_runtime_targets():
                service = read_cloud_run_retention_service(
                    client,
                    project=connection.project_id,
                    project_number=connection.project_number,
                    region=connection.region,
                    service=target.service_name,
                    required_labels={
                        "application_id": target.application_id,
                        "managed_by": "terraform",
                        "state_owner": "application",
                    },
                    allowed_environments=target.allowed_environments,
                )
                if service is None:
                    observations.append(FixtureRuntimeReadback(target, None))
                    continue
                names = {route.revision for route in service.traffic} | {service.latest_ready, service.latest_created}
                revisions = tuple(
                    read_cloud_run_retention_revision(
                        client,
                        project=connection.project_id,
                        project_number=connection.project_number,
                        region=connection.region,
                        service=target.service_name,
                        name=name,
                        package=self._fixture_image_package,
                    )
                    for name in sorted(names)
                )
                observations.append(FixtureRuntimeReadback(target, service, revisions))
        return tuple(observations)

    def read_fixture_image(self, source_revision: str) -> str | None:
        """Read the fixture source tag and check retained evidence when configured."""

        reference = self._read_image(
            self._fixture_image_package,
            source_revision,
            "FIXTURE_IMAGE_READBACK_INVALID",
            self._fixture_project_id,
        )
        self._verify_image_binding(self._fixture_image_package, source_revision, reference)
        return reference

    def _verify_image_binding(self, package: str, revision: str, reference: str | None) -> None:
        """Reject unreadable history, conflicting records, and unexpected tag bindings."""

        if self._image_bindings is None:
            return
        try:
            bindings = self._image_bindings(package)
        except (OSError, ValueError) as error:
            raise DeploymentProviderError("IMAGE_SOURCE_BINDING_HISTORY_UNAVAILABLE") from error
        if bindings.package != package:
            raise DeploymentProviderError("IMAGE_SOURCE_BINDING_HISTORY_UNAVAILABLE")
        try:
            bindings.verify_publication(revision, reference)
        except ValueError as error:
            raise DeploymentProviderError(str(error)) from error

    def _publication_reference(
        self, package: str, revision: str, inventory: ArtifactRegistryInventory
    ) -> str | None:
        """Use verified immutable inventory and deployment history before allowing a build."""

        if inventory.package != package or inventory.immutable_tags is not True:
            raise DeploymentProviderError("IMAGE_SOURCE_BINDING_IMMUTABILITY_REQUIRED")
        if _SOURCE_REVISION.fullmatch(revision) is None:
            raise DeploymentProviderError("IMAGE_SOURCE_REVISION_INVALID")
        tag = f"source-{revision}"
        matches = tuple(image for image in inventory.images if tag in image.tags)
        if len(matches) > 1 or any(not image.deployable or image.package != package for image in matches):
            raise DeploymentProviderError("IMAGE_SOURCE_TAG_READBACK_INVALID")
        reference = f"{package}@{matches[0].digest}" if matches else None
        self._verify_image_binding(package, revision, reference)
        return reference

    def registry_coordination(self) -> StagingRegistryCoordinator:
        """Share a single CAS lock between both publishers and independent recovery."""

        if self._registry_coordinator is not None:
            return self._registry_coordinator
        store = GcsRegistryLockStore(self._retention_http_client, _BOOTSTRAP_BUCKET, _PROJECT_NUMBER, _REGION)
        return StagingRegistryCoordinator(
            store, (self.shared_edge_image_package, self.fixture_image_package), history_scope=self._state_history_scope,
        )

    def _state_history_scope(self) -> str:
        """Identify the verified state directory without publishing its host or path."""

        path = self._private_state_root
        if path is None:
            raise RegistryCoordinationError("RETENTION_LOCK_HISTORY_SCOPE_UNAVAILABLE")
        try:
            metadata = path.stat()
        except OSError as error:
            raise RegistryCoordinationError("RETENTION_LOCK_HISTORY_SCOPE_UNAVAILABLE") from error
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
            raise RegistryCoordinationError("RETENTION_LOCK_HISTORY_SCOPE_UNAVAILABLE")
        identity = json.dumps([socket.gethostname(), str(path), metadata.st_dev, metadata.st_ino]).encode()
        return hashlib.sha256(identity).hexdigest()

    def _recovery_repository(self, package: str) -> tuple[str, dict[str, str], bool]:
        """Bind settings recovery to one of the two verified staging repositories."""

        if package == self.shared_edge_image_package:
            return _PROJECT_NUMBER, {"environment": "staging", "managed_by": "terraform", "state_owner": "platform"}, True
        if package == self.fixture_image_package and self._fixture_connection is not None:
            connection = self._fixture_connection()
            self._require_fixture_retention_connection(connection)
            return connection.project_number, {"environment": "qualification", "state_owner": "application"}, False
        raise RegistryCoordinationError("RETENTION_LOCK_SCOPE_INVALID")

    def read_immutability(self, package: str) -> bool:
        """Verify the selected staging repository and read its tag setting for recovery."""

        try:
            project, labels, dry_run = self._recovery_repository(package)
            with self._retention_http_client() as client:
                return read_registry_tag_immutability(
                    client, package, project, labels, require_cleanup_dry_run=dry_run,
                )
        except (OSError, ValueError, ArtifactRegistryReadbackError, DeploymentProviderError) as error:
            raise RegistryCoordinationError("RETENTION_LOCK_SETTINGS_READBACK_FAILED") from error

    def enable_immutability(self, package: str) -> None:
        """Restore only the exact staging repository's immutable tag setting."""

        try:
            project, labels, dry_run = self._recovery_repository(package)
            with self._retention_http_client() as client:
                restore_registry_tag_immutability(
                    client, package, project, labels, require_cleanup_dry_run=dry_run,
                )
        except (OSError, ValueError, ArtifactRegistryReadbackError, DeploymentProviderError) as error:
            raise RegistryCoordinationError("RETENTION_LOCK_SETTINGS_RESTORE_FAILED") from error

    def write_retention_immutability(self, package: str, enabled: bool) -> None:
        """Update the scoped repository setting while the cleanup session holds its lease."""

        project, labels, dry_run = self._recovery_repository(package)
        with self._retention_http_client() as client:
            write_registry_tag_immutability(
                client, package, project, labels, require_cleanup_dry_run=dry_run, enabled=enabled,
            )

    def delete_retention_version(self, package: str, digest: str, tags: tuple[str, ...]) -> None:
        """Submit one approved exact digest and its reviewed tag set to Artifact Registry."""

        project, labels, dry_run = self._recovery_repository(package)
        with self._retention_http_client() as client:
            if read_registry_tag_immutability(
                client, package, project, labels, require_cleanup_dry_run=dry_run,
            ):
                raise ArtifactRegistryReadbackError("RETENTION_REGISTRY_DELETE_IMMUTABLE")
            delete_registry_version(client, package, project, digest, tags)

    def retention_version_exists(self, package: str, digest: str, tags: tuple[str, ...]) -> bool:
        """Verify exact scoped version presence or authoritative absence."""

        project, _, _ = self._recovery_repository(package)
        with self._retention_http_client() as client:
            return registry_version_exists(client, package, project, digest, tags)

    @contextmanager
    def _publication_lock(self, package: str) -> Iterator[RegistryLease]:
        """Reuse the exact enclosing workflow lease or acquire a standalone publication lock."""

        try:
            workflow = active_protected_reference_workflow()
            if workflow is None:
                with self.registry_coordination().acquire("publish", package) as lease:
                    yield lease
                return
            lease = workflow.publication_lease(package)
            try:
                yield lease
            except BaseException:
                lease.abandon(only_if_uncertain=True)
                raise
        except RegistryCoordinationError as error:
            raise DeploymentProviderError(str(error)) from error

    def publish_shared_edge_image(self, source_revision: str) -> str:
        """Reuse a verified binding or build a first source tag in the immutable staging registry."""

        if self._image_bindings is None:
            raise DeploymentProviderError("IMAGE_SOURCE_BINDING_GUARD_UNAVAILABLE")
        with self._publication_lock(_IMAGE_PACKAGE) as lease:
            return self._publish_shared_edge_image(source_revision, lease)

    def _publish_shared_edge_image(self, source_revision: str, lease: RegistryLease) -> str:
        """Publish only under an owned lock and preserve it after uncertain build submission."""

        existing = self._publication_reference(
            _IMAGE_PACKAGE, source_revision, self.read_shared_edge_registry(allow_empty=True),
        )
        if existing is not None:
            return existing
        config = (
            self._working_root
            / "infrastructure/images/shared-edge/cloudbuild.yaml"
        ).resolve()
        if (
            self._working_root not in config.parents
            or not config.is_file()
            or config.is_symlink()
        ):
            raise DeploymentProviderError("EDGE_IMAGE_BUILD_CONFIG_INVALID")
        tagged_image = f"{_IMAGE_PACKAGE}:source-{source_revision}"
        lease.require_owner()
        lease.keep_on_failure()
        self._run_cloud_build(
            "EDGE_IMAGE_BUILD_FAILED",
            "EDGE_IMAGE_BUILD_CONFIG_INVALID",
            "shared-edge-image",
            "builds",
            "submit",
            str(self._working_root),
            f"--config={config}",
            f"--substitutions=_IMAGE={tagged_image}",
        )
        observed = self.read_shared_edge_image(source_revision)
        if observed is None:
            raise DeploymentProviderError("EDGE_IMAGE_READBACK_MISSING")
        lease.provider_work_complete()
        return observed

    def publish_fixture_image(self, source_revision: str) -> str:
        """Guard the shared fixture source tag before reusing it or starting a build."""

        if self._image_bindings is None or self._fixture_connection is None:
            raise DeploymentProviderError("IMAGE_SOURCE_BINDING_GUARD_UNAVAILABLE")
        try:
            connection = self._fixture_connection()
        except (OSError, ValueError) as error:
            raise DeploymentProviderError("IMAGE_SOURCE_BINDING_FIXTURE_CONNECTION_UNAVAILABLE") from error
        with self._publication_lock(self._fixture_image_package) as lease:
            return self._publish_fixture_image(source_revision, lease, connection)

    def _publish_fixture_image(
        self, source_revision: str, lease: RegistryLease, connection: ApplicationProjectConnection,
    ) -> str:
        """Publish the shared fixture image under the staging lock and verify readback."""

        existing = self._publication_reference(
            self._fixture_image_package, source_revision, self.read_fixture_registry(connection, allow_empty=True),
        )
        if existing is not None:
            return existing
        config = (
            self._working_root
            / "infrastructure/images/fixture/cloudbuild.yaml"
        ).resolve()
        if (
            self._working_root not in config.parents
            or not config.is_file()
            or config.is_symlink()
        ):
            raise DeploymentProviderError("FIXTURE_IMAGE_BUILD_CONFIG_INVALID")
        tagged_image = f"{self._fixture_image_package}:source-{source_revision}"
        lease.require_owner()
        lease.keep_on_failure()
        self._run_cloud_build(
            "FIXTURE_IMAGE_BUILD_FAILED",
            "FIXTURE_IMAGE_BUILD_CONFIG_INVALID",
            "fixture-image",
            "builds",
            "submit",
            str(self._working_root),
            f"--config={config}",
            (
                f"--substitutions=_IMAGE={tagged_image},"
                f"_SOURCE_REVISION={source_revision}"
            ),
            project_id=self._fixture_project_id,
        )
        observed = self.read_fixture_image(source_revision)
        if observed is None:
            raise DeploymentProviderError("FIXTURE_IMAGE_READBACK_MISSING")
        lease.provider_work_complete()
        return observed

    def active_signing_key_version(self) -> str:
        values = self._json(
            "SIGNING_KEY_VERSION_READBACK_INVALID",
            self._run_common(
                "SIGNING_KEY_VERSION_READBACK_FAILED",
                "kms",
                "keys",
                "versions",
                "list",
                f"--key={_SIGNING_KEY}",
                f"--keyring={_SIGNING_KEY_RING}",
                f"--location={_REGION}",
                "--filter=state:ENABLED",
                "--format=json",
            ).stdout,
        )
        if not isinstance(values, list):
            raise DeploymentProviderError("SIGNING_KEY_VERSION_READBACK_INVALID")
        names = sorted(
            value.get("name")
            for value in values
            if isinstance(value, dict) and isinstance(value.get("name"), str)
        )
        if len(names) != 1 or _VERSION_REFERENCE.fullmatch(names[0]) is None:
            raise DeploymentProviderError("SIGNING_KEY_VERSION_READBACK_INVALID")
        return names[0]

    def oauth_secret_version(self) -> str:
        values = self._json(
            "OAUTH_SECRET_VERSION_READBACK_INVALID",
            self._run_common(
                "OAUTH_SECRET_VERSION_READBACK_FAILED",
                "secrets",
                "versions",
                "list",
                _OAUTH_SECRET,
                "--filter=state:ENABLED",
                "--format=json",
            ).stdout,
        )
        if not isinstance(values, list):
            raise DeploymentProviderError("OAUTH_SECRET_VERSION_READBACK_INVALID")
        names = sorted(
            value.get("name")
            for value in values
            if isinstance(value, dict) and isinstance(value.get("name"), str)
        )
        if len(names) != 1:
            raise DeploymentProviderError("OAUTH_SECRET_VERSION_READBACK_INVALID")
        trusted_prefixes = (
            f"projects/{_PROJECT_ID}/secrets/{_OAUTH_SECRET}/versions/",
            f"projects/{_PROJECT_NUMBER}/secrets/{_OAUTH_SECRET}/versions/",
        )
        version = next(
            (
                names[0].removeprefix(prefix)
                for prefix in trusted_prefixes
                if names[0].startswith(prefix)
            ),
            "",
        )
        if re.fullmatch(r"[1-9][0-9]*", version) is None:
            raise DeploymentProviderError("OAUTH_SECRET_VERSION_READBACK_INVALID")
        return trusted_prefixes[0] + version

    def member_directory_iam_readback(self) -> MemberDirectoryIamReadback:
        """Verify exact runtime database grants without retaining the IAM policy."""

        role = self._json(
            "MEMBER_DIRECTORY_IAM_READBACK_INVALID",
            self._run_common(
                "MEMBER_DIRECTORY_IAM_READBACK_FAILED",
                "iam",
                "roles",
                "describe",
                _MEMBER_RUNTIME_ROLE_ID,
                "--format=json",
            ).stdout,
        )
        permissions = (
            role.get("includedPermissions")
            if isinstance(role, dict)
            else None
        )
        if (
            not isinstance(role, dict)
            or role.get("name") != _MEMBER_RUNTIME_ROLE
            or role.get("stage") != "GA"
            or role.get("deleted") not in {None, False}
            or not isinstance(permissions, list)
            or not all(isinstance(item, str) for item in permissions)
            or tuple(sorted(permissions))
            != _MEMBER_RUNTIME_PERMISSIONS
        ):
            raise DeploymentProviderError("MEMBER_DIRECTORY_IAM_READBACK_INVALID")

        policy = self._json(
            "MEMBER_DIRECTORY_IAM_READBACK_INVALID",
            self._run_common(
                "MEMBER_DIRECTORY_IAM_READBACK_FAILED",
                "projects",
                "get-iam-policy",
                _PROJECT_ID,
                "--format=json",
            ).stdout,
        )
        if not isinstance(policy, dict) or not isinstance(
            policy.get("bindings"), list
        ):
            raise DeploymentProviderError("MEMBER_DIRECTORY_IAM_READBACK_INVALID")

        observed: list[tuple[str, str, str]] = []
        for binding in policy["bindings"]:
            if not isinstance(binding, dict):
                raise DeploymentProviderError(
                    "MEMBER_DIRECTORY_IAM_READBACK_INVALID"
                )
            members = binding.get("members")
            role_name = binding.get("role")
            if not isinstance(members, list) or not isinstance(role_name, str):
                raise DeploymentProviderError(
                    "MEMBER_DIRECTORY_IAM_READBACK_INVALID"
                )
            if _EDGE_RUNTIME_PRINCIPAL not in members:
                continue
            condition = binding.get("condition")
            if not isinstance(condition, dict):
                raise DeploymentProviderError(
                    "MEMBER_DIRECTORY_IAM_READBACK_MISMATCH"
                )
            title = condition.get("title")
            expression = condition.get("expression")
            if not isinstance(title, str) or not isinstance(expression, str):
                raise DeploymentProviderError(
                    "MEMBER_DIRECTORY_IAM_READBACK_INVALID"
                )
            observed.append((role_name, title, expression))

        session_condition = (
            f"resource.name == '{_SESSION_DATABASE_REFERENCE}'"
        )
        member_condition = f"resource.name == '{_MEMBER_DATABASE_REFERENCE}'"
        expected = [
            (
                "roles/datastore.user",
                "app_platform_session_database",
                session_condition,
            ),
            (
                _MEMBER_RUNTIME_ROLE,
                "app_platform_member_database",
                member_condition,
            ),
        ]
        if sorted(observed) != sorted(expected):
            raise DeploymentProviderError("MEMBER_DIRECTORY_IAM_READBACK_MISMATCH")

        return MemberDirectoryIamReadback(
            runtime_principal=_EDGE_RUNTIME_PRINCIPAL,
            session_role="roles/datastore.user",
            session_condition=session_condition,
            member_role=_MEMBER_RUNTIME_ROLE,
            member_permissions=_MEMBER_RUNTIME_PERMISSIONS,
            member_condition=member_condition,
        )

    def certificate_readback(self) -> CertificateReadback:
        value = self._json(
            "CERTIFICATE_READBACK_INVALID",
            self._run_common(
                "CERTIFICATE_READBACK_FAILED",
                "compute",
                "ssl-certificates",
                "describe",
                _CERTIFICATE,
                "--global",
                "--format=json",
            ).stdout,
        )
        if not isinstance(value, dict):
            raise DeploymentProviderError("CERTIFICATE_READBACK_INVALID")
        managed = value.get("managed")
        if not isinstance(managed, dict):
            raise DeploymentProviderError("CERTIFICATE_READBACK_INVALID")
        domains = managed.get("domains")
        domain_statuses = managed.get("domainStatus")
        status = managed.get("status")
        reference = value.get("selfLink")
        if (
            domains != [_HOSTNAME]
            or not isinstance(domain_statuses, dict)
            or set(domain_statuses) != {_HOSTNAME}
            or not isinstance(domain_statuses.get(_HOSTNAME), str)
            or not isinstance(status, str)
            or not isinstance(reference, str)
        ):
            raise DeploymentProviderError("CERTIFICATE_READBACK_INVALID")
        domain_status = domain_statuses[_HOSTNAME]
        if status == "PROVISIONING_FAILED":
            raise DeploymentProviderError("CERTIFICATE_PROVISIONING_FAILED")
        if status == "PROVISIONING_FAILED_PERMANENTLY":
            raise DeploymentProviderError(
                "CERTIFICATE_PROVISIONING_FAILED_PERMANENTLY"
            )
        if status == "RENEWAL_FAILED":
            raise DeploymentProviderError("CERTIFICATE_RENEWAL_FAILED")
        domain_failure = {
            "FAILED_NOT_VISIBLE": "CERTIFICATE_DOMAIN_NOT_VISIBLE",
            "FAILED_CAA_CHECKING": "CERTIFICATE_DOMAIN_CAA_CHECK_FAILED",
            "FAILED_CAA_FORBIDDEN": "CERTIFICATE_DOMAIN_CAA_FORBIDDEN",
            "FAILED_RATE_LIMITED": "CERTIFICATE_DOMAIN_RATE_LIMITED",
        }.get(domain_status)
        if domain_failure is not None:
            raise DeploymentProviderError(domain_failure)
        if domain_status.startswith("FAILED_"):
            raise DeploymentProviderError("CERTIFICATE_DOMAIN_VALIDATION_FAILED")
        if (status, domain_status) not in {
            ("ACTIVE", "ACTIVE"),
            ("PROVISIONING", "PROVISIONING"),
        }:
            raise DeploymentProviderError("CERTIFICATE_READBACK_INVALID")
        return CertificateReadback(reference, status, domain_status)


__all__ = (
    "CertificateReadback",
    "ClosedDeploymentGcloudRunner",
    "DeploymentProviderError",
    "DeploymentProviderRunner",
    "GcloudDeploymentProvider",
    "MemberDirectoryIamReadback",
)
