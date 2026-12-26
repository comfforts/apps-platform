"""Compose local lifecycle adapters, including private state and staging image retention."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit
import webbrowser

from infrastructure.config.project_identity import (
    fixtures_project_id,
    fixtures_project_name,
)
from infrastructure.operator._core import LifecycleOperator
from infrastructure.operator._interfaces import (
    DiscoverySnapshot,
    GitSnapshot,
    OperatorAdapters,
    StageExecutor,
)
from infrastructure.operator.diagnostics import capture_private_command_failure
from infrastructure.tools.terraform_setup import (
    GOOGLE_PROVIDER_VERSION,
    MANIFEST,
    MIRROR_ROOT,
    OFFLINE_CLI_CONFIG,
    TERRAFORM,
    TERRAFORM_VERSION,
)

if TYPE_CHECKING:
    from infrastructure.operator.artifact_retention import ArtifactRetentionCheckpoint, RetentionPreview
    from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings
    from infrastructure.operator.deployment_provider import GcloudDeploymentProvider
    from infrastructure.operator.integration import ApplicationProjectConnection
    from infrastructure.operator.local_deployment import OperatorSessionFacts
    from infrastructure.operator.registry_coordination import ProtectedReferenceWorkflow, RegistryLease, RegistryRecoveryResult
    from infrastructure.operator.retention_cleanup import StagingImageRetentionCleanup


_OUTPUT_ASSIGNMENT_RE = re.compile(
    r"(?im)(\b(?:api[_-]?key|authorization|client[_-]?secret|password|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|private[_-]?key)\b"
    r"\s*[:=]\s*)(?:Bearer\s+)?"
    r"(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)"
)
_OUTPUT_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_OUTPUT_USERINFO_RE = re.compile(r"(?i)(https?://[^/\s:@]+:)[^@\s/]+@")
_OUTPUT_PROVIDER_VALUE_RE = re.compile(
    r"(?i)\b(?:GOCSPX-|ya29\.|ghp_|github_pat_)[A-Za-z0-9._-]+"
)
_OUTPUT_PEM_RE = re.compile(
    r"(?s)-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?"
    r"-----END [^-\r\n]*PRIVATE KEY-----"
)


def _credential_free_environment() -> dict[str, str]:
    environment = {
        name: os.environ[name]
        for name in ("LANG", "LC_ALL", "LC_CTYPE", "PATH", "TMPDIR")
        if name in os.environ
    }
    environment["CHECKPOINT_DISABLE"] = "1"
    return environment


class LocalFilesystem:
    """Keep private generated operator state separate from committed source."""

    def __init__(self, project_root: Path, state_root: Path) -> None:
        self._project_root = project_root.resolve()
        self._state_root = state_root.resolve()

    @staticmethod
    def _bounded(root: Path, relative_path: str) -> Path:
        candidate = (root / relative_path).resolve()
        if candidate != root and root not in candidate.parents:
            raise ValueError("path escapes its approved root")
        return candidate

    def project_path(self, relative_path: str) -> Path:
        return self._bounded(self._project_root, relative_path)

    def state_path(self, relative_path: str) -> Path:
        return self._bounded(self._state_root, relative_path)

    def read_state(self, relative_path: str) -> bytes | None:
        path = self.state_path(relative_path)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def list_state(
        self,
        relative_directory: str,
        *,
        suffix: str,
    ) -> tuple[str, ...]:
        directory = self.state_path(relative_directory)
        try:
            candidates = tuple(
                path
                for path in directory.iterdir()
                if path.name.endswith(suffix) and path.is_file() and not path.is_symlink()
            )
        except FileNotFoundError:
            return ()
        ordered = sorted(
            candidates,
            key=lambda path: (path.stat().st_mtime_ns, path.name),
            reverse=True,
        )
        return tuple(
            str(path.resolve().relative_to(self._state_root)) for path in ordered
        )

    def write_state(
        self,
        relative_path: str,
        contents: bytes,
        *,
        replace: bool,
    ) -> None:
        path = self.state_path(relative_path)
        self._state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._state_root.chmod(0o700)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        if not replace and path.exists():
            if path.read_bytes() != contents:
                raise FileExistsError(f"refusing to replace immutable state {relative_path}")
            return
        descriptor, temporary_name = tempfile.mkstemp(prefix=".operator-", dir=path.parent)
        temporary = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(contents)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(path)
            path.chmod(0o600)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


def _run_git(project_root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(project_root), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _try_run_git(project_root: Path, *arguments: str) -> str | None:
    completed = subprocess.run(
        ["git", "-C", str(project_root), *arguments],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _repository_identity(remote: str) -> str:
    normalized = remote.strip().removesuffix(".git")
    if normalized.startswith("git@github.com:"):
        return normalized.removeprefix("git@github.com:")
    marker = "github.com/"
    if marker in normalized:
        return normalized.split(marker, maxsplit=1)[1]
    return normalized


@dataclass(frozen=True, slots=True)
class LocalGit:
    project_root: Path

    def inspect(self) -> GitSnapshot:
        remote = _run_git(self.project_root, "config", "--get", "remote.origin.url")
        upstream_branch = _try_run_git(
            self.project_root,
            "rev-parse",
            "--abbrev-ref",
            "--symbolic-full-name",
            "@{upstream}",
        )
        upstream_revision = _try_run_git(
            self.project_root,
            "rev-parse",
            "@{upstream}",
        )
        ancestor = subprocess.run(
            [
                "git",
                "-C",
                str(self.project_root),
                "merge-base",
                "--is-ancestor",
                "origin/main",
                "HEAD",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        status = _run_git(
            self.project_root,
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
        )
        tracked_diff = subprocess.run(
            [
                "git",
                "-C",
                str(self.project_root),
                "diff",
                "--binary",
                "HEAD",
                "--",
            ],
            check=True,
            capture_output=True,
        ).stdout
        working_tree_digest = (
            "sha256:"
            + hashlib.sha256(status.encode("utf-8") + b"\0" + tracked_diff).hexdigest()
            if status
            else None
        )
        return GitSnapshot(
            repository=_repository_identity(remote),
            revision=_run_git(self.project_root, "rev-parse", "HEAD"),
            branch=_run_git(self.project_root, "branch", "--show-current"),
            clean=not bool(status),
            main_revision=_run_git(self.project_root, "rev-parse", "main"),
            origin_main_revision=_run_git(
                self.project_root,
                "rev-parse",
                "origin/main",
            ),
            upstream_branch=upstream_branch,
            upstream_revision=upstream_revision,
            origin_main_ancestor=ancestor.returncode == 0,
            working_tree_digest=working_tree_digest,
            untracked_path_count=sum(
                1 for line in status.splitlines() if line.startswith("?? ")
            ),
        )


@dataclass(frozen=True, slots=True)
class LocalGitHub:
    project_root: Path

    def inspect(self, profile: dict[str, object]) -> DiscoverySnapshot:
        del profile
        remote = _run_git(self.project_root, "config", "--get", "remote.origin.url")
        return DiscoverySnapshot(
            "github",
            (("repository", _repository_identity(remote)),),
        )


class OperatorSessionError(RuntimeError):
    """Precise safe blocker with optional private command diagnostics."""

    def __init__(
        self,
        code: str,
        diagnostic: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.diagnostic = dict(diagnostic or {})


@dataclass(frozen=True, slots=True)
class ProfileGcp:
    executable: Path | None = None
    cloud_sdk_configuration: Path | None = None
    private_state_root: Path | None = None
    environment: str = "staging"

    def _environment(self) -> dict[str, str]:
        environment = {
            name: os.environ[name]
            for name in ("HOME", "LANG", "LC_ALL", "LC_CTYPE", "PATH", "TMPDIR")
            if name in os.environ
        }
        environment["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
        environment["CLOUDSDK_PYTHON_SITEPACKAGES"] = "0"
        if self.cloud_sdk_configuration is not None:
            environment["CLOUDSDK_CONFIG"] = str(self.cloud_sdk_configuration)
        return environment

    @staticmethod
    def _bytes(value: bytes | str | None) -> bytes:
        if value is None:
            return b""
        return value if isinstance(value, bytes) else value.encode("utf-8")

    def _diagnostic(
        self,
        phase: str,
        stdout: bytes | str | None,
        stderr: bytes | str | None,
    ) -> dict[str, str]:
        return capture_private_command_failure(
            self.private_state_root,
            environment=self.environment,
            operation="gcloud-read",
            phase=phase,
            stdout=self._bytes(stdout),
            stderr=self._bytes(stderr),
        )

    def _read(
        self,
        *arguments: str,
        phase: str,
        failure_code: str,
        timeout_code: str,
    ) -> str:
        if self.executable is None:
            raise OperatorSessionError("GCLOUD_EXECUTABLE_UNAVAILABLE")
        for attempt in range(2):
            try:
                completed = subprocess.run(
                    [str(self.executable), *arguments],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=self._environment(),
                )
            except subprocess.TimeoutExpired as error:
                if attempt == 0:
                    continue
                raise OperatorSessionError(
                    timeout_code,
                    self._diagnostic(phase, error.stdout, error.stderr),
                ) from error
            except (OSError, subprocess.SubprocessError) as error:
                if attempt == 0:
                    continue
                raise OperatorSessionError(
                    failure_code,
                    self._diagnostic(phase, None, str(error)),
                ) from error
            value = completed.stdout.strip()
            if completed.returncode == 0 and value:
                return value
            if attempt == 0:
                continue
            raise OperatorSessionError(
                failure_code,
                self._diagnostic(
                    phase,
                    completed.stdout,
                    completed.stderr,
                ),
            )
        raise AssertionError("bounded gcloud read loop did not return")

    def _discovery_read(
        self,
        *arguments: str,
        phase: str,
        failure_code: str,
        timeout_code: str,
    ) -> tuple[str | None, str | None]:
        try:
            return (
                self._read(
                    *arguments,
                    phase=phase,
                    failure_code=failure_code,
                    timeout_code=timeout_code,
                ),
                None,
            )
        except OperatorSessionError as error:
            return None, str(error)

    def inspect(self, profile: dict[str, object]) -> DiscoverySnapshot:
        active_account, account_blocker = self._discovery_read(
            "auth",
            "list",
            "--filter=status:ACTIVE",
            "--format=value(account)",
            phase="active-account",
            failure_code="OPERATOR_ACTIVE_ACCOUNT_READBACK_FAILED",
            timeout_code="OPERATOR_ACTIVE_ACCOUNT_READBACK_TIMEOUT",
        )
        active_project, project_blocker = self._discovery_read(
            "config",
            "get-value",
            "project",
            phase="active-project",
            failure_code="OPERATOR_PROJECT_READBACK_FAILED",
            timeout_code="OPERATOR_PROJECT_READBACK_TIMEOUT",
        )
        application_default, adc_blocker = self._discovery_read(
            "auth",
            "application-default",
            "print-access-token",
            phase="application-default-credentials",
            failure_code="OPERATOR_APPLICATION_DEFAULT_CREDENTIALS_UNAVAILABLE",
            timeout_code="OPERATOR_APPLICATION_DEFAULT_CREDENTIALS_TIMEOUT",
        )
        blockers = [
            blocker
            for blocker in (account_blocker, project_blocker, adc_blocker)
            if blocker is not None
        ]
        if active_project is not None and active_project != profile.get("project_id"):
            blockers.append("OPERATOR_PROJECT_MISMATCH")
        return DiscoverySnapshot(
            "gcp",
            (
                ("active_account", active_account or "unavailable"),
                (
                    "application_default_credentials",
                    "ready" if application_default is not None else "unavailable",
                ),
                ("project_id", active_project or "unavailable"),
                ("project_number", str(profile.get("project_number", ""))),
                ("region", str(profile.get("region", ""))),
            ),
            tuple(sorted(set(blockers))),
        )

    def require_operator_session(
        self,
        profile: dict[str, object],
    ) -> OperatorSessionFacts:
        """Read one exact verified session with one retry per read-only command."""

        from infrastructure.operator.local_deployment import OperatorSessionFacts

        active_account = self._read(
            "auth",
            "list",
            "--filter=status:ACTIVE",
            "--format=value(account)",
            phase="active-account",
            failure_code="OPERATOR_ACTIVE_ACCOUNT_READBACK_FAILED",
            timeout_code="OPERATOR_ACTIVE_ACCOUNT_READBACK_TIMEOUT",
        )
        active_project = self._read(
            "config",
            "get-value",
            "project",
            phase="active-project",
            failure_code="OPERATOR_PROJECT_READBACK_FAILED",
            timeout_code="OPERATOR_PROJECT_READBACK_TIMEOUT",
        )
        if active_project != profile.get("project_id"):
            raise OperatorSessionError("OPERATOR_PROJECT_MISMATCH")
        billing_account = self._read(
            "billing",
            "projects",
            "describe",
            str(profile.get("project_id", "")),
            "--format=value(billingAccountName)",
            phase="billing-readback",
            failure_code="OPERATOR_BILLING_READBACK_FAILED",
            timeout_code="OPERATOR_BILLING_READBACK_TIMEOUT",
        )
        identity_token = self._read(
            "auth",
            "print-identity-token",
            phase="identity-token",
            failure_code="OPERATOR_IDENTITY_TOKEN_FAILED",
            timeout_code="OPERATOR_IDENTITY_TOKEN_TIMEOUT",
        )
        try:
            segments = identity_token.split(".")
            if len(segments) != 3:
                raise ValueError("identity token is not a JWT")
            encoded = segments[1] + "=" * (-len(segments[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(encoded).decode("utf-8"))
            if (
                not isinstance(claims, dict)
                or claims.get("iss") != "https://accounts.google.com"
                or claims.get("email") != active_account
                or not isinstance(claims.get("sub"), str)
            ):
                raise ValueError("identity token claims are invalid")
            return OperatorSessionFacts(
                active_account=active_account,
                billing_account_reference=billing_account,
                operator_issuer="https://accounts.google.com",
                operator_subject=claims["sub"],
            )
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as error:
            raise OperatorSessionError("OPERATOR_IDENTITY_TOKEN_INVALID") from error

    def operator_session(
        self,
        profile: dict[str, object],
    ) -> OperatorSessionFacts | None:
        """Derive immutable session facts without persisting the identity token."""

        try:
            return self.require_operator_session(profile)
        except OperatorSessionError:
            return None

    def require_application_default(self) -> None:
        self._read(
            "auth",
            "application-default",
            "print-access-token",
            phase="application-default-credentials",
            failure_code="OPERATOR_APPLICATION_DEFAULT_CREDENTIALS_UNAVAILABLE",
            timeout_code="OPERATOR_APPLICATION_DEFAULT_CREDENTIALS_TIMEOUT",
        )

    def application_default_ready(self) -> bool:
        """Verify Terraform-compatible user ADC without retaining its access token."""
        try:
            self.require_application_default()
        except OperatorSessionError:
            return False
        return True


@dataclass(frozen=True, slots=True)
class ProfileDns:
    executable: Path | None = None

    def inspect(self, profile: dict[str, object]) -> DiscoverySnapshot:
        return DiscoverySnapshot(
            "dns",
            (
                ("provider_class", str(profile["dns_provider_class"])),
                ("hostname", str(profile["hostname"])),
            ),
            ()
            if self.executable is not None and self.executable.is_file()
            else ("DNS_TOOL_UNAVAILABLE",),
        )


@dataclass(frozen=True, slots=True)
class PinnedTerraform:
    """Verify only the ignored, checksum-bound local AP-M7 toolchain."""

    def inspect(self) -> DiscoverySnapshot:
        if not TERRAFORM.is_file() or not MANIFEST.is_file():
            return DiscoverySnapshot(
                "terraform",
                (),
                ("PINNED_TOOL_UNAVAILABLE",),
            )
        try:
            manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
            observed = subprocess.run(
                [str(TERRAFORM), "version", "-json"],
                check=True,
                capture_output=True,
                text=True,
                env=_credential_free_environment(),
            )
            version = json.loads(observed.stdout).get("terraform_version")
            terraform_record = manifest.get("terraform", {})
            provider_record = manifest.get("google_provider", {})
            binary_digest = hashlib.sha256(TERRAFORM.read_bytes()).hexdigest()
            provider_packages = sorted(
                MIRROR_ROOT.rglob(
                    f"terraform-provider-google_{GOOGLE_PROVIDER_VERSION}_*.zip"
                )
            )
            valid = (
                version == TERRAFORM_VERSION
                and terraform_record.get("version") == TERRAFORM_VERSION
                and terraform_record.get("binary_sha256") == binary_digest
                and provider_record.get("version") == GOOGLE_PROVIDER_VERSION
                and len(provider_packages) == 1
                and provider_record.get("sha256")
                == hashlib.sha256(provider_packages[0].read_bytes()).hexdigest()
            )
        except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError):
            valid = False
        if not valid:
            return DiscoverySnapshot(
                "terraform",
                (),
                ("PINNED_TOOL_INVALID",),
            )
        return DiscoverySnapshot(
            "terraform",
            (
                ("terraform_version", TERRAFORM_VERSION),
                ("provider_version", GOOGLE_PROVIDER_VERSION),
            ),
        )


@dataclass(frozen=True, slots=True)
class ConsoleTerminal:
    @staticmethod
    def _redact_sensitive(message: str) -> str:
        """Mask recognizable credential values before writing operator output."""

        redacted = _OUTPUT_PEM_RE.sub("[REDACTED PRIVATE KEY]", message)
        redacted = _OUTPUT_USERINFO_RE.sub(r"\1[REDACTED]@", redacted)
        redacted = _OUTPUT_BEARER_RE.sub("Bearer [REDACTED]", redacted)
        redacted = _OUTPUT_PROVIDER_VALUE_RE.sub("[REDACTED]", redacted)
        return _OUTPUT_ASSIGNMENT_RE.sub(r"\1[REDACTED]", redacted)

    def ask(self, prompt: str) -> str:
        return input(prompt)

    def confirm(self, prompt: str) -> bool:
        return input(prompt).strip().lower() in {"y", "yes"}

    def write(self, message: str) -> None:
        print(self._redact_sensitive(message), file=sys.stderr)
        print(file=sys.stderr)

    def confirm_exact(self, prompt: str, expected: str) -> bool:
        return input(prompt) == expected

    def pause(self, prompt: str) -> None:
        input(prompt)


def _report_private_command_diagnostic(
    terminal: ConsoleTerminal,
    title: str,
    error: OperatorSessionError,
) -> None:
    if not error.diagnostic:
        return
    terminal.write(
        title
        + "\n"
        + json.dumps(
            {"blocker": str(error), **error.diagnostic},
            indent=2,
            sort_keys=True,
        )
    )
    if "diagnostic_path" in error.diagnostic:
        terminal.write(
            "Private command diagnostics may contain sensitive provider data. "
            "Inspect locally; do not commit or share them unredacted."
        )


@dataclass(frozen=True, slots=True)
class _VerifiedGcpSession:
    executable: Path
    configuration: Path
    state_root: Path
    facts: OperatorSessionFacts


def _verified_gcp_session(
    gcp: ProfileGcp,
    state_root: Path,
    terminal: ConsoleTerminal,
) -> _VerifiedGcpSession:
    """Verify the human Cloud SDK session and ADC for staging using private operator state."""

    executable = gcp.executable
    configuration = gcp.cloud_sdk_configuration
    if executable is None or not executable.is_file():
        raise RuntimeError("GCLOUD_EXECUTABLE_UNAVAILABLE")
    if (
        configuration is None
        or not configuration.is_dir()
        or configuration.is_symlink()
    ):
        raise RuntimeError("CLOUD_SDK_CONFIGURATION_UNAVAILABLE")
    try:
        if state_root.is_symlink():
            raise ValueError("operator state root is a symlink")
        resolved_state = state_root.resolve()
        resolved_state.mkdir(mode=0o700, parents=True, exist_ok=True)
        resolved_state.chmod(0o700)
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError("OPERATOR_STATE_DIRECTORY_UNAVAILABLE") from error
    checked = ProfileGcp(
        executable,
        configuration,
        private_state_root=resolved_state,
    )
    try:
        facts = checked.require_operator_session(
            {
                "project_id": "comfforts-platform-non-prod",
                "project_number": "455651441682",
                "region": "us-west1",
            }
        )
        checked.require_application_default()
    except OperatorSessionError as error:
        _report_private_command_diagnostic(
            terminal,
            "OPERATOR SESSION ERROR",
            error,
        )
        raise RuntimeError(str(error)) from error
    return _VerifiedGcpSession(
        executable,
        configuration,
        resolved_state,
        facts,
    )


def _verified_image_provider(
    project_root: Path, verified: _VerifiedGcpSession, fixture_project: str,
    *,
    image_bindings: Callable[[str], DeploymentImageBindings] | None = None,
    fixture_connection: Callable[[], ApplicationProjectConnection] | None = None,
) -> GcloudDeploymentProvider:
    """Bind staging readback and, when a history reader is supplied, image publication."""

    from infrastructure.operator.deployment_provider import ClosedDeploymentGcloudRunner, GcloudDeploymentProvider

    return GcloudDeploymentProvider(
        executable=verified.executable,
        cloud_sdk_configuration=verified.configuration,
        working_root=project_root,
        runner=ClosedDeploymentGcloudRunner(
            verified.executable, project_root, verified.configuration, session=verified.facts,
        ),
        fixture_project_id=fixture_project,
        private_state_root=verified.state_root,
        session=verified.facts,
        image_bindings=image_bindings,
        fixture_connection=fixture_connection,
    )


def _verified_staging_image_session(state_root: Path, terminal: ConsoleTerminal) -> _VerifiedGcpSession:
    """Open the verified staging Cloud SDK session for standalone image readback."""

    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = Path(configured).expanduser() if configured else Path.home() / ".config" / "gcloud"
    return _verified_gcp_session(
        ProfileGcp(Path(executable_name).resolve() if executable_name else None, configuration.resolve()),
        state_root,
        terminal,
    )


def protect_local_registry_references(
    project_root: Path, state_root: Path, package: str, deferred: bool,
) -> AbstractContextManager[ProtectedReferenceWorkflow]:
    """Bind protected staging workflows to the same verified lock as image publication."""

    from infrastructure.operator.registry_coordination import RegistryCoordinationError, protect_reference_workflow

    @contextmanager
    def acquire() -> Iterator[RegistryLease]:
        """Verify the operator session at the first stage that needs its shared lease."""

        try:
            verified = _verified_staging_image_session(state_root, ConsoleTerminal())
            provider = _verified_image_provider(project_root.resolve(), verified, fixtures_project_id())
        except RuntimeError as error:
            raise RegistryCoordinationError(str(error)) from error
        except (OSError, ValueError) as error:
            raise RegistryCoordinationError("RETENTION_LOCK_WORKFLOW_UNAVAILABLE") from error
        packages = {"shared-edge": provider.shared_edge_image_package, "fixture": provider.fixture_image_package}
        with provider.registry_coordination().acquire("protected-change", packages[package]) as lease:
            yield lease

    return protect_reference_workflow(acquire, deferred=deferred)


@dataclass(frozen=True, slots=True)
class SystemClock:
    def now(self) -> str:
        return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class SystemWaiter:
    def wait(self, seconds: int) -> None:
        time.sleep(seconds)


@dataclass(frozen=True, slots=True)
class SystemConsolePageLauncher:
    """Open only the reviewed staging OAuth console surfaces."""

    def open(self, url: str) -> bool:
        parsed = urlsplit(url)
        query = parse_qs(parsed.query, strict_parsing=True)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "console.cloud.google.com"
            or parsed.path
            not in {
                "/auth/branding",
                "/auth/clients",
                "/security/secret-manager/secret/app-platform-edge-oauth/versions",
            }
            or query != {"project": ["comfforts-platform-non-prod"]}
            or parsed.fragment
        ):
            raise ValueError("checkpoint console URL is outside the staging allow-list")
        return webbrowser.open(url, new=2, autoraise=True)


@dataclass(frozen=True, slots=True)
class _DeploymentExecutorResult:
    executor: StageExecutor | None
    blockers: tuple[str, ...] = ()
    artifact_retention: ArtifactRetentionCheckpoint | None = None


def _local_deployment_executor(
    project_root: Path,
    state_root: Path,
    gcp: ProfileGcp,
    terminal: ConsoleTerminal,
    *,
    check_only: bool = False,
) -> _DeploymentExecutorResult:
    """Arm real staging commands only when every local human-session seam exists."""

    from infrastructure.operator.commands import (
        ClosedSubprocessRunner,
        TerraformCliAdapter,
    )
    from infrastructure.operator.deployment import DeploymentExecutor
    from infrastructure.operator.deployment_dns import ClosedDigRunner, DigDnsReadback
    from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings
    from infrastructure.operator.deployment_provider import (
        ClosedDeploymentGcloudRunner,
        GcloudDeploymentProvider,
    )
    from infrastructure.operator.local_deployment import DeploymentConfigurationRenderer
    from infrastructure.operator.local_deployment_commands import LocalDeploymentCommands
    from infrastructure.operator.local_artifact_retention import LocalArtifactRetention
    from infrastructure.operator.local_registry_cleanup import build_registry_cleanup

    gcloud = gcp.executable
    configuration = gcp.cloud_sdk_configuration
    dig_name = shutil.which("dig")
    blockers: list[str] = []
    if gcloud is None or not gcloud.is_file():
        blockers.append("GCLOUD_EXECUTABLE_UNAVAILABLE")
    if (
        configuration is None
        or not configuration.is_dir()
        or configuration.is_symlink()
    ):
        blockers.append("CLOUD_SDK_CONFIGURATION_UNAVAILABLE")
    if dig_name is None or not Path(dig_name).is_file():
        blockers.append("DNS_EXECUTABLE_UNAVAILABLE")
    if not TERRAFORM.is_file():
        blockers.append("TERRAFORM_EXECUTABLE_UNAVAILABLE")
    if not OFFLINE_CLI_CONFIG.is_file():
        blockers.append("TERRAFORM_CLI_CONFIGURATION_UNAVAILABLE")
    if blockers:
        return _DeploymentExecutorResult(None, tuple(sorted(blockers)))

    try:
        verified = _verified_gcp_session(gcp, state_root, terminal)
        gcloud = verified.executable
        configuration = verified.configuration
        resolved_state = verified.state_root
        session = verified.facts
        working_root = resolved_state / (
            "work/deployment-check" if check_only else "work/deployment"
        )
        working_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        working_root.chmod(0o700)
    except RuntimeError as error:
        return _DeploymentExecutorResult(None, (str(error),))
    except (OSError, ValueError):
        return _DeploymentExecutorResult(None, ("OPERATOR_STATE_DIRECTORY_UNAVAILABLE",))

    def read_edge_image_bindings(package: str) -> DeploymentImageBindings:
        """Reuse the validated staging deployment history without constructing a write executor."""

        history = build_local_operator(project_root, resolved_state, arm_executor=False)
        return DeploymentImageBindings(package, history.read_image_publication_history("staging"))

    try:
        terraform_runner = ClosedSubprocessRunner((TERRAFORM,), working_root)
        terraform = TerraformCliAdapter(
            TERRAFORM,
            OFFLINE_CLI_CONFIG,
            working_root,
            terraform_runner,
            operator_environment=(
                ("CLOUDSDK_CONFIG", str(configuration)),
                ("HOME", str(Path.home().resolve())),
            ),
            private_state_root=resolved_state,
            plan_lock=not check_only,
        )
    except (OSError, RuntimeError, ValueError):
        return _DeploymentExecutorResult(
            None,
            ("TERRAFORM_COMMAND_ADAPTER_UNAVAILABLE",),
        )

    try:
        provider = GcloudDeploymentProvider(
            executable=gcloud,
            cloud_sdk_configuration=configuration,
            working_root=project_root,
            runner=ClosedDeploymentGcloudRunner(
                gcloud,
                project_root,
                configuration,
                session=None if check_only else session,
            ),
            fixture_project_id=fixtures_project_id(),
            private_state_root=resolved_state,
            session=None if check_only else session,
            image_bindings=None if check_only else read_edge_image_bindings,
        )
    except (OSError, RuntimeError, ValueError):
        return _DeploymentExecutorResult(
            None,
            ("GCLOUD_COMMAND_ADAPTER_UNAVAILABLE",),
        )

    generation_provider = _local_generation_provider(
        project_root,
        resolved_state,
    )
    if generation_provider is None:
        return _DeploymentExecutorResult(
            None,
            ("GENERATION_COMMAND_ADAPTER_UNAVAILABLE",),
        )
    from infrastructure.operator.local_generation import (
        LocalRegistrationGenerationControl,
    )

    filesystem = LocalFilesystem(project_root, resolved_state)
    generation_control = LocalRegistrationGenerationControl(filesystem, generation_provider)

    try:
        dig = Path(dig_name).resolve()
        dns = DigDnsReadback(
            dig,
            project_root,
            ClosedDigRunner(dig, project_root),
        )
    except (OSError, RuntimeError, ValueError):
        return _DeploymentExecutorResult(
            None,
            ("DNS_COMMAND_ADAPTER_UNAVAILABLE",),
        )

    try:
        commands = LocalDeploymentCommands(
            DeploymentConfigurationRenderer(
                project_root,
                working_root,
                session,
            ),
            terraform,
            provider,
            dns,
            session,
            runtime_provider=generation_provider,
            runtime_recorder=generation_control,
        )
        return _DeploymentExecutorResult(
            DeploymentExecutor(
                working_root,
                terminal,
                commands,
                waiter=SystemWaiter(),
                checkpoint_page_launcher=SystemConsolePageLauncher(),
            ),
            artifact_retention=None if check_only else LocalArtifactRetention(
                provider.shared_edge_image_package,
                lambda: provider.read_shared_edge_registry(require_immutable=False),
                provider.read_retention_service,
                generation_provider,
                generation_control.retention_generation_bindings,
                filesystem,
                terminal,
                read_image_bindings=lambda: read_edge_image_bindings(provider.shared_edge_image_package),
                cleanup=lambda read_preview: build_registry_cleanup(
                    provider, read_preview, lambda: read_edge_image_bindings(provider.shared_edge_image_package),
                ),
            ),
        )
    except (OSError, RuntimeError, ValueError):
        return _DeploymentExecutorResult(
            None,
            ("DEPLOYMENT_EXECUTOR_CONSTRUCTION_FAILED",),
        )


def build_local_operator(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
    *,
    arm_executor: bool = True,
    arm_checker: bool = False,
) -> LifecycleOperator:
    """Construct the local operator with private state readers and optional Cloud SDK access."""

    from infrastructure.operator.local_generation import LocalRegistrationGenerationControl

    resolved_project = project_root.resolve()
    executable_name = shutil.which("gcloud")
    dig_name = shutil.which("dig")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    cloud_sdk_configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    gcp = ProfileGcp(
        Path(executable_name).resolve() if executable_name else None,
        cloud_sdk_configuration,
    )
    terminal = ConsoleTerminal()
    execution = (
        _local_deployment_executor(
            resolved_project,
            state_root,
            gcp,
            terminal,
        )
        if arm_executor
        else _DeploymentExecutorResult(None)
    )
    checking = (
        _local_deployment_executor(
            resolved_project,
            state_root,
            gcp,
            terminal,
            check_only=True,
        )
        if arm_checker
        else _DeploymentExecutorResult(None)
    )
    filesystem = LocalFilesystem(resolved_project, state_root)
    generation_provider = _local_generation_provider(resolved_project, state_root)
    generations = LocalRegistrationGenerationControl(filesystem, generation_provider)
    return LifecycleOperator(
        OperatorAdapters(
            git=LocalGit(resolved_project),
            github=LocalGitHub(resolved_project),
            gcp=gcp,
            terraform=PinnedTerraform(),
            dns=ProfileDns(
                Path(dig_name).resolve() if dig_name else None
            ),
            terminal=terminal,
            filesystem=filesystem,
            clock=SystemClock(),
            executor=execution.executor,
            execution_blockers=execution.blockers,
            checker=checking.executor,  # type: ignore[arg-type]
            check_blockers=checking.blockers,
            artifact_retention=execution.artifact_retention,
        ),
        source_authority=source_authority,
        active_source_reader=generations if generation_provider is not None else None,
        generation_reader=generations,
    )


def build_local_deployment_check(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
) -> LifecycleOperator:
    """Construct the real read-only working-tree deployment rehearsal."""

    return build_local_operator(
        project_root,
        state_root,
        source_authority,
        arm_executor=False,
        arm_checker=True,
    )


def review_local_image_retention(
    project_root: Path, state_root: Path, environment: str, package: str | None = None,
    *, cleanup_executor: StagingImageRetentionCleanup | None = None,
) -> dict[str, RetentionPreview]:
    """Preview both staging packages and execute only individually approved batches."""

    from infrastructure.operator.artifact_retention import (
        ImageCleanupResult, RETENTION_PACKAGES, RetentionPreview, RetentionRequest,
    )
    from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings, read_fixture_image_bindings
    from infrastructure.operator.local_application_handoff import LocalApplicationHandoffStore
    from infrastructure.operator.local_artifact_retention import (
        LocalArtifactRetention,
        LocalRetentionReview,
        RetentionReviewItem,
    )
    from infrastructure.operator.local_fixture_retention import LocalFixtureArtifactRetention
    from infrastructure.operator.local_generation import LocalRegistrationGenerationControl
    from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
    from infrastructure.operator.local_project_connections import LocalProjectConnectionStore
    from infrastructure.operator.local_registry_cleanup import build_registry_cleanup

    if package is not None and package not in RETENTION_PACKAGES:
        return {package: RetentionPreview(package, blocker="RETENTION_PACKAGE_UNSUPPORTED")}
    packages = RETENTION_PACKAGES if package is None else (package,)
    if environment != "staging":
        return {name: RetentionPreview(name, blocker="RETENTION_ENVIRONMENT_UNSUPPORTED") for name in packages}
    project_root = project_root.resolve()

    terminal = ConsoleTerminal()
    try:
        verified = _verified_staging_image_session(state_root, terminal)
    except RuntimeError as error:
        return {name: RetentionPreview(name, blocker=str(error)) for name in packages}

    fixture_project = fixtures_project_id()
    filesystem = LocalFilesystem(project_root, verified.state_root)
    connections = LocalProjectConnectionStore(filesystem)
    provider = _verified_image_provider(
        project_root, verified, fixture_project,
        fixture_connection=lambda: connections.read_connection(environment, fixture_project),
    )
    generation_provider = _local_generation_provider(project_root, verified.state_root)
    if generation_provider is None:
        return {name: RetentionPreview(name, blocker="GENERATION_COMMAND_ADAPTER_UNAVAILABLE") for name in packages}
    generations = LocalRegistrationGenerationControl(filesystem, generation_provider)
    request = RetentionRequest(environment)
    items: dict[str, RetentionReviewItem] = {}
    executors = {}
    if "shared-edge" in packages:
        lifecycle = build_local_operator(project_root, verified.state_root, arm_executor=False)

        def edge_bindings() -> DeploymentImageBindings:
            return DeploymentImageBindings(
                provider.shared_edge_image_package, lifecycle.read_image_publication_history(environment),
            )

        def edge_preview() -> RetentionPreview:
            return retention.preview(request, lambda: lifecycle.read_retention_deployment_history(environment))

        retention = LocalArtifactRetention(
            provider.shared_edge_image_package,
            lambda: provider.read_shared_edge_registry(require_immutable=False), provider.read_retention_service,
            generation_provider, generations.retention_generation_bindings, filesystem, terminal,
            read_image_bindings=edge_bindings,
        )
        preview = edge_preview()
        items["shared-edge"] = RetentionReviewItem(preview, "Shared Edge", "shared-edge")
        if preview.proposed_removals:
            executors["shared-edge"] = cleanup_executor or build_registry_cleanup(provider, edge_preview, edge_bindings)
    if "fixture" in packages:
        def fixture_bindings() -> DeploymentImageBindings:
            return read_fixture_image_bindings(filesystem, provider.fixture_image_package)

        def fixture_preview() -> RetentionPreview:
            return fixture_retention.preview_package(environment)

        fixture_retention = LocalFixtureArtifactRetention(
            fixture_project, provider, connections, generations, generation_provider,
            LocalApplicationHandoffs(filesystem), LocalApplicationHandoffStore(filesystem), filesystem, terminal,
            read_image_bindings=fixture_bindings,
            registry=lambda connection: provider.read_fixture_registry(connection, require_immutable=False),
        )
        preview = fixture_preview()
        items["fixture"] = RetentionReviewItem(preview, "Fixture suite", "fixture/package")
        if preview.proposed_removals:
            executors["fixture"] = cleanup_executor or build_registry_cleanup(provider, fixture_preview, fixture_bindings)

    reviewer = LocalRetentionReview(filesystem, terminal)
    reviewer.review_batch(request, tuple(items.values()), acknowledge=not executors)
    previews = {name: item.preview for name, item in items.items()}
    expected_packages = {
        "shared-edge": provider.shared_edge_image_package,
        "fixture": provider.fixture_image_package,
    }
    recovery_pending = False
    for name, executor in executors.items():
        preview = previews[name]
        if recovery_pending:
            cleanup = ImageCleanupResult("blocked", "RETENTION_CLEANUP_PREVIOUS_RESTORATION_PENDING")
            previews[name] = replace(preview, cleanup=cleanup)
            terminal.write(f"Image cleanup for {preview.package} · {cleanup.blocker}")
        else:
            previews[name] = reviewer.execute_cleanup(request, items[name], executor, expected_packages[name])
            cleanup = previews[name].cleanup
            recovery_pending = cleanup is not None and cleanup.recovery_required
    return previews


def recover_local_image_retention(
    project_root: Path, state_root: Path, environment: str,
) -> RegistryRecoveryResult:
    """Use a new verified staging session to restore only an abandoned registry setting."""

    from infrastructure.operator.local_project_connections import LocalProjectConnectionStore
    from infrastructure.operator.registry_coordination import RegistryRecoveryResult

    if environment != "staging":
        return RegistryRecoveryResult("blocked", blocker="RETENTION_ENVIRONMENT_UNSUPPORTED")
    terminal = ConsoleTerminal()
    project_root = project_root.resolve()
    try:
        verified = _verified_staging_image_session(state_root, terminal)
        fixture_project = fixtures_project_id()
        connections = LocalProjectConnectionStore(LocalFilesystem(project_root, verified.state_root))
        provider = _verified_image_provider(
            project_root, verified, fixture_project,
            fixture_connection=lambda: connections.read_connection(environment, fixture_project),
        )
        return provider.registry_coordination().recover(terminal, provider)
    except RuntimeError as error:
        return RegistryRecoveryResult("blocked", blocker=str(error))
    except (OSError, ValueError):
        return RegistryRecoveryResult("blocked", blocker="RETENTION_LOCK_RECOVERY_SESSION_FAILED")


def build_local_member_lifecycle(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Compose member administration after verifying the human Cloud Operator.

    Construction verifies the active Cloud SDK account and user ADC boundary but
    performs no member read or mutation.  The returned deep service applies source
    admission before every provider operation and obtains Visitor identity only
    through the separate one-use browser verifier.
    """

    resolved_project = project_root.resolve()
    terminal = ConsoleTerminal()
    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    verified = _verified_gcp_session(
        ProfileGcp(
            Path(executable_name).resolve() if executable_name else None,
            configuration,
        ),
        state_root,
        terminal,
    )
    return _compose_local_member_lifecycle(
        resolved_project,
        source_authority,
        verified,
        terminal,
    )


def _compose_local_member_lifecycle(
    project_root: Path,
    source_authority: str,
    verified: _VerifiedGcpSession,
    terminal: ConsoleTerminal,
):
    """Compose the source-admitted member service from one verified session.

    Member commands and platform qualification call this same constructor.  The
    qualification path therefore cannot bypass Cloud Operator admission,
    browser Visitor verification, provider transactions, confirmations, or
    exact readback by inventing a second administration adapter.
    """

    from infrastructure.operator.member_browser import (
        LoopbackMemberVisitorVerifier,
    )
    from infrastructure.operator.member_lifecycle import PlatformMemberLifecycle
    from infrastructure.operator.local_members import (
        FirestoreMemberDirectoryProvider,
        LocalMemberOperationAuthorizer,
        SystemMemberBrowserLauncher,
        UnixMemberClock,
        member_clients,
        member_origins,
    )

    return PlatformMemberLifecycle(
        FirestoreMemberDirectoryProvider(member_clients()),
        LoopbackMemberVisitorVerifier(
            SystemMemberBrowserLauncher(),
            terminal,
            member_origins(),
        ),
        LocalMemberOperationAuthorizer(
            LocalGit(project_root),
            source_authority,
            bool(verified.facts.operator_subject),
        ),
        terminal,
        UnixMemberClock(),
    )


def _local_generation_provider(
    project_root: Path,
    state_root: Path,
):
    """Build the closed provider boundary only from explicit private local state."""

    from infrastructure.operator.provider_commands import (
        ClosedGcloudRunner,
        GcloudGenerationProvider,
    )
    from infrastructure.operator.local_project_connections import (
        LocalProjectConnectionStore,
    )

    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    cloud_sdk_configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    if executable_name is None or not cloud_sdk_configuration.is_dir():
        return None
    if cloud_sdk_configuration.is_symlink():
        return None
    executable = Path(executable_name).resolve()
    runner = ClosedGcloudRunner(
        executable,
        project_root,
        cloud_sdk_configuration,
    )
    return GcloudGenerationProvider(
        executable=executable,
        cloud_sdk_configuration=cloud_sdk_configuration,
        working_root=project_root,
        project_id="comfforts-platform-non-prod",
        project_number="455651441682",
        region="us-west1",
        service_name="app-platform-edge",
        configuration_bucket="comfforts-ap-stg-455651441682-configuration",
        runner=runner,
        project_connections=LocalProjectConnectionStore(
            LocalFilesystem(project_root, state_root)
        ),
    )


def build_local_integration(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Construct local handoff reads and conditionally arm provider mutation."""

    from infrastructure.operator.integration import ApplicationIntegrationLifecycle
    from infrastructure.operator.local_generation import (
        LocalRegistrationGenerationControl,
    )
    from infrastructure.operator.local_integration import (
        LocalPlatformIntegrationReader,
    )
    from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
    from infrastructure.operator.local_project_connections import (
        LocalProjectConnectionStore,
    )

    resolved_project = project_root.resolve()
    filesystem = LocalFilesystem(resolved_project, state_root)
    operator = build_local_operator(
        resolved_project,
        state_root,
        source_authority,
        arm_executor=False,
    )
    provider = _local_generation_provider(resolved_project, state_root)
    generations = LocalRegistrationGenerationControl(filesystem, provider)
    return ApplicationIntegrationLifecycle(
        LocalPlatformIntegrationReader(
            filesystem,
            operator,
            generations,
            initial_generation_binder=generations,
        ),
        attachment_reader=provider,
        generation_control=generations if provider is not None else None,
        project_connections=LocalProjectConnectionStore(filesystem),
        terminal=ConsoleTerminal(),
    )


def build_local_application_integration_check(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Construct the provider-backed application integration readiness checker."""

    from infrastructure.operator.application_integration_check import (
        ApplicationIntegrationCheck,
    )
    from infrastructure.operator.local_project_connections import (
        GcloudApplicationProjectProvider,
    )

    resolved_project = project_root.resolve()
    terminal = ConsoleTerminal()
    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    verified = _verified_gcp_session(
        ProfileGcp(
            Path(executable_name).resolve() if executable_name else None,
            configuration,
        ),
        state_root,
        terminal,
    )
    return ApplicationIntegrationCheck(
        build_local_deployment_check(
            resolved_project,
            verified.state_root,
            source_authority,
        ),
        build_local_integration(
            resolved_project,
            verified.state_root,
            source_authority,
        ),
        GcloudApplicationProjectProvider(
            verified.executable,
            verified.configuration,
            resolved_project,
            fixtures_project_id(),
            fixtures_project_name(),
        ),
    )


def build_local_application_handoff(
    project_root: Path,
    state_root: Path,
):
    """Construct the credential-free generic handoff compiler and private store.

    This factory performs no source, provider, Terraform, browser, credential, or
    network discovery.  It only binds the pure contract compiler to the
    path-bounded atomic filesystem selected by the operator.
    """

    from infrastructure.operator.application_handoff import (
        ApplicationHandoffCompiler,
    )
    from infrastructure.operator.local_application_handoff import (
        LocalApplicationHandoffOperator,
        LocalApplicationHandoffStore,
    )

    filesystem = LocalFilesystem(project_root.resolve(), state_root.resolve())
    return LocalApplicationHandoffOperator(
        ApplicationHandoffCompiler(),
        LocalApplicationHandoffStore(filesystem),
    )


def _fixture_working_root(state_root: Path, project_id: str) -> Path:
    """Select a project-scoped private workspace without moving prior state."""

    if re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project_id) is None:
        raise ValueError("fixture project ID is invalid")
    boundary = (state_root.resolve() / "work/fixtures").resolve()
    working_root = (boundary / project_id).resolve()
    if working_root.parent != boundary:
        raise ValueError("fixture workspace escapes its approved root")
    working_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    working_root.chmod(0o700)
    return working_root


def build_local_fixture_operator(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Construct the complete fixture operator only from the verified human session."""

    from infrastructure.operator.commands import (
        ClosedSubprocessRunner,
        TerraformCliAdapter,
    )
    from infrastructure.operator.deployment import DeploymentExecutor
    from infrastructure.operator.deployment_image_bindings import read_fixture_image_bindings
    from infrastructure.operator.fixture_lifecycle import FixtureSuiteLifecycle
    from infrastructure.operator.integration import ApplicationIntegrationLifecycle
    from infrastructure.operator.local_fixture_deployment import (
        FixtureConfigurationRenderer,
        LocalFixtureDeploymentCommands,
    )
    from infrastructure.operator.local_fixture_lifecycle import (
        LocalFixtureLifecycleCommands,
        LocalFixtureOperator,
    )
    from infrastructure.operator.local_fixture_retention import LocalFixtureArtifactRetention
    from infrastructure.operator.local_registry_cleanup import build_registry_cleanup
    from infrastructure.operator.local_application_handoff import (
        LocalApplicationHandoffStore,
    )
    from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
    from infrastructure.operator.local_generation import (
        LocalRegistrationGenerationControl,
    )
    from infrastructure.operator.local_integration import (
        LocalPlatformIntegrationReader,
    )
    from infrastructure.operator.local_project_connections import (
        LocalProjectConnectionStore,
    )

    resolved_project = project_root.resolve()
    terminal = ConsoleTerminal()
    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    if not TERRAFORM.is_file():
        raise RuntimeError("TERRAFORM_EXECUTABLE_UNAVAILABLE")
    if not OFFLINE_CLI_CONFIG.is_file():
        raise RuntimeError("TERRAFORM_CLI_CONFIGURATION_UNAVAILABLE")
    verified = _verified_gcp_session(
        ProfileGcp(
            Path(executable_name).resolve() if executable_name else None,
            configuration,
        ),
        state_root,
        terminal,
    )
    configuration = verified.configuration
    resolved_state = verified.state_root
    fixture_project = fixtures_project_id()
    working_root = _fixture_working_root(resolved_state, fixture_project)

    terraform = TerraformCliAdapter(
        TERRAFORM,
        OFFLINE_CLI_CONFIG,
        working_root,
        ClosedSubprocessRunner((TERRAFORM,), working_root),
        operator_environment=(
            ("CLOUDSDK_CONFIG", str(configuration)),
            ("HOME", str(Path.home().resolve())),
        ),
        private_state_root=resolved_state,
    )
    generation_provider = _local_generation_provider(resolved_project, resolved_state)
    if generation_provider is None:
        raise RuntimeError("GCLOUD_COMMAND_ADAPTER_UNAVAILABLE")
    filesystem = LocalFilesystem(resolved_project, resolved_state)
    generations = LocalRegistrationGenerationControl(
        filesystem,
        generation_provider,
    )
    platform = LocalPlatformIntegrationReader(
        filesystem,
        build_local_operator(resolved_project, resolved_state, source_authority),
        generations,
        initial_generation_binder=generations,
    )
    connections = LocalProjectConnectionStore(filesystem)
    image_provider = _verified_image_provider(
        resolved_project, verified, fixture_project,
        image_bindings=lambda package: read_fixture_image_bindings(filesystem, package),
        fixture_connection=lambda: connections.read_connection("staging", fixture_project),
    )
    handoffs = LocalApplicationHandoffs(filesystem)
    handoff_store = LocalApplicationHandoffStore(filesystem)
    integration = ApplicationIntegrationLifecycle(
        platform,
        attachment_reader=generation_provider,
        generation_control=generations,
        project_connections=connections,
        terminal=terminal,
    )
    fixture_terraform_commands = LocalFixtureDeploymentCommands(
        FixtureConfigurationRenderer(resolved_project, working_root),
        terraform,
        generation_provider,
    )
    executor = DeploymentExecutor(
        working_root,
        terminal,
        fixture_terraform_commands,  # type: ignore[arg-type]
    )
    retention = LocalFixtureArtifactRetention(
        fixture_project, image_provider, connections, generations, generation_provider,
        handoffs, handoff_store, filesystem, terminal,
        read_image_bindings=lambda: read_fixture_image_bindings(filesystem, image_provider.fixture_image_package),
        registry=lambda connection: image_provider.read_fixture_registry(connection, require_immutable=False),
        cleanup=lambda read_preview: build_registry_cleanup(
            image_provider, read_preview,
            lambda: read_fixture_image_bindings(filesystem, image_provider.fixture_image_package),
        ),
    )
    lifecycle = FixtureSuiteLifecycle(
        LocalFixtureLifecycleCommands(
            integration,
            image_provider,
            executor,
            handoffs,
            terminal,
            handoff_store,
            retention_review=retention.review,
        ),
        terminal=terminal,
    )
    return LocalFixtureOperator(
        LocalGit(resolved_project),
        platform,
        lifecycle,
        handoffs,
        source_authority=source_authority,
    )


def build_local_project_lifecycle(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Construct explicit project bootstrap/connection operations."""

    from infrastructure.operator.local_project_connections import (
        GcloudApplicationProjectProvider,
        LocalProjectConnectionStore,
    )
    from infrastructure.operator.project_connections import (
        ApplicationProjectLifecycle,
    )
    from infrastructure.operator.source_authority import source_authority_blockers

    resolved_project = project_root.resolve()
    snapshot = LocalGit(resolved_project).inspect()
    blockers = source_authority_blockers(snapshot, "staging", source_authority)
    if blockers:
        raise RuntimeError(blockers[0])
    terminal = ConsoleTerminal()
    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    verified = _verified_gcp_session(
        ProfileGcp(
            Path(executable_name).resolve() if executable_name else None,
            configuration,
        ),
        state_root,
        terminal,
    )
    filesystem = LocalFilesystem(resolved_project, verified.state_root)
    return ApplicationProjectLifecycle(
        GcloudApplicationProjectProvider(
            verified.executable,
            verified.configuration,
            resolved_project,
            fixtures_project_id(),
            fixtures_project_name(),
        ),
        LocalProjectConnectionStore(filesystem),
        terminal,
    )


def build_local_fixture_status_operator(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Construct fixture status without arming Terraform or image mutation."""

    from infrastructure.operator.integration import ApplicationIntegrationLifecycle
    from infrastructure.operator.local_fixture_lifecycle import (
        LocalFixtureStatusOperator,
    )
    from infrastructure.operator.local_generation import (
        LocalRegistrationGenerationControl,
    )
    from infrastructure.operator.local_integration import (
        LocalPlatformIntegrationReader,
    )
    from infrastructure.operator.local_project_connections import (
        LocalProjectConnectionStore,
    )
    import httpx

    resolved_project = project_root.resolve()
    resolved_state = state_root.resolve()
    provider = _local_generation_provider(resolved_project, resolved_state)
    if provider is None:
        raise RuntimeError("GCLOUD_COMMAND_ADAPTER_UNAVAILABLE")
    filesystem = LocalFilesystem(resolved_project, resolved_state)
    generations = LocalRegistrationGenerationControl(filesystem, provider)
    platform = LocalPlatformIntegrationReader(
        filesystem,
        build_local_operator(resolved_project, resolved_state, source_authority),
        generations,
        initial_generation_binder=generations,
    )
    def route_ready(application_id: str) -> bool:
        try:
            with httpx.Client(
                follow_redirects=False,
                timeout=10.0,
                trust_env=False,
            ) as client:
                response = client.get(
                    f"https://apps-staging.comfforts.com/{application_id}"
                )
        except httpx.HTTPError:
            return False
        if 200 <= response.status_code < 300:
            return True
        return (
            300 <= response.status_code < 400
            and bool(response.headers.get("location"))
        )

    return LocalFixtureStatusOperator(
        ApplicationIntegrationLifecycle(
            platform,
            attachment_reader=provider,
            generation_control=generations,
            project_connections=LocalProjectConnectionStore(filesystem),
        ),
        route_ready,
    )


def build_local_qualification(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
    owner_member_reference: str = "",
):
    """Construct staging qualification bound to one reviewed active owner."""

    from infrastructure.operator.live_qualification import (
        HttpxQualificationClient,
        LoopbackBrowserQualification,
        LoopbackMemberAdmissionQualification,
        StagingQualificationProbe,
        SystemBrowserLauncher,
    )
    from infrastructure.operator.member_qualification import (
        MemberQualificationExercise,
    )
    from infrastructure.operator.local_generation import (
        LocalRegistrationGenerationControl,
        LocalReviewedGenerationControl,
    )
    from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
    from infrastructure.operator.local_integration import (
        LocalPlatformIntegrationReader,
    )
    from infrastructure.operator.local_project_connections import (
        GcloudApplicationProjectProvider,
    )
    from infrastructure.operator.local_qualification import (
        LiveGenerationRollbackExercise,
        LocalQualificationStateReader,
    )
    from infrastructure.operator.qualification import (
        QualificationLifecycle,
        QualificationSuiteEvaluator,
    )
    resolved_project = project_root.resolve()
    terminal = ConsoleTerminal()
    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    verified = _verified_gcp_session(
        ProfileGcp(
            Path(executable_name).resolve() if executable_name else None,
            configuration,
        ),
        state_root,
        terminal,
    )
    resolved_state = verified.state_root
    provider = _local_generation_provider(resolved_project, resolved_state)
    if provider is None:
        raise RuntimeError("GCLOUD_COMMAND_ADAPTER_UNAVAILABLE")

    filesystem = LocalFilesystem(resolved_project, resolved_state)
    generations = LocalRegistrationGenerationControl(filesystem, provider)
    platform = LocalPlatformIntegrationReader(
        filesystem,
        build_local_operator(resolved_project, resolved_state, source_authority),
        generations,
        initial_generation_binder=generations,
    )
    state_reader = LocalQualificationStateReader(
        build_local_operator(resolved_project, resolved_state, source_authority),
        generations,
        LocalApplicationHandoffs(filesystem),
        provider,
    )
    fixture_project = GcloudApplicationProjectProvider(
        verified.executable,
        verified.configuration,
        resolved_project,
        fixtures_project_id(),
        fixtures_project_name(),
    ).read_project(fixtures_project_id())
    member_lifecycle = _compose_local_member_lifecycle(
        resolved_project,
        source_authority,
        verified,
        terminal,
    )
    browser_launcher = SystemBrowserLauncher()
    browser_qualification = LoopbackBrowserQualification(browser_launcher, terminal)
    probe = StagingQualificationProbe(
        HttpxQualificationClient(),
        browser_qualification,
        provider,
        LiveGenerationRollbackExercise(
            platform,
            LocalReviewedGenerationControl(generations),
            terminal,
            browser_qualification.verify_public_none,
        ),
        fixture_project,
        MemberQualificationExercise(
            member_lifecycle,
            LoopbackMemberAdmissionQualification(
                browser_launcher,
                terminal,
            ),
        ),
        owner_member_reference,
    )
    return QualificationLifecycle(state_reader, QualificationSuiteEvaluator(probe))


def build_local_fixture_qualification(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Construct the separate plural-fixture qualification gate.

    This composition reads the existing Accepted Source platform evidence but
    does not construct or invoke the platform-wide qualifier, member lifecycle,
    or rollback exercise.  Provider access is read-only; browser observations
    require explicit operator confirmation, and results use the fixture-only
    evidence namespace.
    """

    from infrastructure.operator.fixture_qualification import (
        FixtureQualificationEvaluator,
        FixtureQualificationLifecycle,
    )
    from infrastructure.operator.integration import ApplicationIntegrationLifecycle
    from infrastructure.operator.live_fixture_qualification import (
        HttpxFixtureRouteQualification,
        LoopbackFixtureQualification,
    )
    from infrastructure.operator.live_qualification import SystemBrowserLauncher
    from infrastructure.operator.local_fixture_qualification import (
        LocalFailedTargetQualification,
        LocalFixtureAttachmentVerifier,
        LocalFixtureQualificationEvidence,
        LocalFixtureQualificationStateReader,
    )
    from infrastructure.operator.local_application_handoff import (
        LocalApplicationHandoffStore,
    )
    from infrastructure.operator.local_generation import (
        LocalRegistrationGenerationControl,
    )
    from infrastructure.operator.local_handoffs import LocalApplicationHandoffs
    from infrastructure.operator.local_integration import (
        LocalPlatformIntegrationReader,
    )

    resolved_project = project_root.resolve()
    terminal = ConsoleTerminal()
    executable_name = shutil.which("gcloud")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    verified = _verified_gcp_session(
        ProfileGcp(
            Path(executable_name).resolve() if executable_name else None,
            configuration,
        ),
        state_root,
        terminal,
    )
    resolved_state = verified.state_root
    provider = _local_generation_provider(resolved_project, resolved_state)
    if provider is None:
        raise RuntimeError("GCLOUD_COMMAND_ADAPTER_UNAVAILABLE")
    filesystem = LocalFilesystem(resolved_project, resolved_state)
    generations = LocalRegistrationGenerationControl(filesystem, provider)
    platform = LocalPlatformIntegrationReader(
        filesystem,
        build_local_operator(resolved_project, resolved_state, source_authority),
        generations,
        initial_generation_binder=generations,
    )
    integration = ApplicationIntegrationLifecycle(
        platform,
        attachment_reader=provider,
    )
    state = LocalFixtureQualificationStateReader(
        filesystem,
        LocalGit(resolved_project),
        generations,
        LocalApplicationHandoffStore(filesystem),
        LocalApplicationHandoffs(filesystem),
        source_authority,
    )
    attachments = LocalFixtureAttachmentVerifier(integration, provider)
    evaluator = FixtureQualificationEvaluator(
        attachments,
        LoopbackFixtureQualification(SystemBrowserLauncher(), terminal),
        HttpxFixtureRouteQualification(),
        LocalFailedTargetQualification(platform, provider, generations),
    )
    return FixtureQualificationLifecycle(
        state,
        evaluator,
        LocalFixtureQualificationEvidence(filesystem),
    )


def build_local_destruction(
    project_root: Path,
    state_root: Path,
    source_authority: str = "accepted",
):
    """Construct exact safe destruction only for a verified human session."""

    from infrastructure.operator.commands import (
        ClosedSubprocessRunner,
        TerraformCliAdapter,
    )
    from infrastructure.operator.deployment_dns import ClosedDigRunner, DigDnsReadback
    from infrastructure.operator.destruction import DestructionLifecycle
    from infrastructure.operator.local_deployment import DeploymentConfigurationRenderer
    from infrastructure.operator.local_destruction import LocalDestructionControl
    from infrastructure.operator.local_destruction_commands import (
        LocalDestructionExecutor,
        LocalDestructionStateReader,
    )
    from infrastructure.operator.local_generation import (
        LocalRegistrationGenerationControl,
    )

    resolved_project = project_root.resolve()
    terminal = ConsoleTerminal()
    executable_name = shutil.which("gcloud")
    dig_name = shutil.which("dig")
    configured = os.environ.get("CLOUDSDK_CONFIG")
    configuration = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".config" / "gcloud"
    ).resolve()
    if not TERRAFORM.is_file():
        raise RuntimeError("TERRAFORM_EXECUTABLE_UNAVAILABLE")
    if not OFFLINE_CLI_CONFIG.is_file():
        raise RuntimeError("TERRAFORM_CLI_CONFIGURATION_UNAVAILABLE")
    verified = _verified_gcp_session(
        ProfileGcp(
            Path(executable_name).resolve() if executable_name else None,
            configuration,
        ),
        state_root,
        terminal,
    )
    configuration = verified.configuration
    resolved_state = verified.state_root
    session = verified.facts
    if dig_name is None:
        raise RuntimeError("DNS_EXECUTABLE_UNAVAILABLE")
    dig = Path(dig_name).resolve()
    if not dig.is_file():
        raise RuntimeError("DNS_EXECUTABLE_UNAVAILABLE")
    provider = _local_generation_provider(resolved_project, resolved_state)
    if provider is None:
        raise RuntimeError("GCLOUD_COMMAND_ADAPTER_UNAVAILABLE")

    working_root = resolved_state / "work/destruction"
    working_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    working_root.chmod(0o700)
    terraform = TerraformCliAdapter(
        TERRAFORM,
        OFFLINE_CLI_CONFIG,
        working_root,
        ClosedSubprocessRunner((TERRAFORM,), working_root),
        operator_environment=(
            ("CLOUDSDK_CONFIG", str(configuration)),
            ("HOME", str(Path.home().resolve())),
        ),
        private_state_root=resolved_state,
    )
    filesystem = LocalFilesystem(resolved_project, resolved_state)
    renderer = DeploymentConfigurationRenderer(
        resolved_project,
        working_root,
        session,
    )
    generations = LocalRegistrationGenerationControl(filesystem, provider)
    dns = DigDnsReadback(
        dig,
        resolved_project,
        ClosedDigRunner(dig, resolved_project),
    )
    status = build_local_operator(
        resolved_project,
        resolved_state,
        source_authority,
    )
    return DestructionLifecycle(
        LocalDestructionStateReader(
            filesystem,
            status,
            generations,
            provider,
            terraform,
            renderer,
            working_root,
        ),
        LocalDestructionControl(filesystem),
        terminal,
        LocalDestructionExecutor(
            filesystem,
            working_root,
            renderer,
            terraform,
            provider,
            dns,
            terminal,
            SystemWaiter(),
        ),
    )
