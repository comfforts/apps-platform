"""Injected side-effect boundaries for the lifecycle core."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Protocol

if TYPE_CHECKING:
    from infrastructure.operator.artifact_retention import ArtifactRetentionCheckpoint


@dataclass(frozen=True, slots=True)
class GitSnapshot:
    """Read-only source facts required before lifecycle preparation."""

    repository: str
    revision: str
    branch: str
    clean: bool
    main_revision: str
    origin_main_revision: str
    upstream_branch: str | None = None
    upstream_revision: str | None = None
    origin_main_ancestor: bool = False
    working_tree_digest: str | None = None
    untracked_path_count: int = 0


@dataclass(frozen=True, slots=True)
class DiscoverySnapshot:
    """Bounded non-secret facts and fail-closed blockers from one adapter."""

    name: str
    facts: tuple[tuple[str, str], ...]
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PrepareResult:
    """Result of read-only preparation and its separate approval decision."""

    outcome: str
    complete: bool
    approved: bool
    specification: dict[str, Any] | None
    specification_digest: str | None
    blockers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PreflightResult:
    """Read-only readiness result that creates no lifecycle state."""

    outcome: str
    ready: bool
    blockers: tuple[str, ...]
    source_admission_blockers: tuple[str, ...] = ()
    operational_ready: bool = False


@dataclass(frozen=True, slots=True)
class StageExecution:
    """One deterministic adapter result for a specification stage."""

    outcome: str
    outputs: tuple[tuple[str, str], ...] = ()
    plan_digest: str | None = None
    manual_acknowledgement: str = "not-required"
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StageCheck:
    """Read-only rehearsal result for one deployment stage."""

    outcome: str
    outputs: tuple[tuple[str, str], ...] = ()
    plan_digest: str | None = None
    summary: dict[str, Any] | None = None
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DeploymentCheckResult:
    """Read-only working-tree rehearsal that grants no source authority."""

    outcome: str
    operational_ready: bool
    source_admission_blockers: tuple[str, ...]
    stages: tuple[tuple[str, StageCheck], ...]
    blockers: tuple[str, ...] = ()
    source_revision: str | None = None
    working_tree_digest: str | None = None
    untracked_path_count: int = 0
    platform_ready: bool = False
    reconciliation_required: bool = False


@dataclass(frozen=True, slots=True)
class StageContext:
    """Exact stage inputs, including reviewed or prospective deployment source."""

    environment: str
    source_revision: str
    specification_digest: str
    stage: Mapping[str, object]
    inputs: tuple[tuple[str, str], ...]
    source_authority: str | None = None


@dataclass(frozen=True, slots=True)
class StatusResult:
    """One read-only lifecycle reconciliation result."""

    environment_status: dict[str, Any]
    conflicts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Result of one fixed deployment workflow and its atomic progress record."""

    outcome: str
    progress: dict[str, Any] | None
    progress_digest: str | None
    status: StatusResult
    blockers: tuple[str, ...] = ()


class OperatorInterrupted(Exception):
    """Signal an ordinary process interruption before the current stage closes."""


class GitAdapter(Protocol):
    def inspect(self) -> GitSnapshot: ...


class ActivePlatformSourceReader(Protocol):
    def active_platform_source_revision(self, environment: str) -> str: ...


class DiscoveryAdapter(Protocol):
    def inspect(self, profile: dict[str, object]) -> DiscoverySnapshot: ...


class TerraformAdapter(Protocol):
    def inspect(self) -> DiscoverySnapshot: ...


class OperatorTerminal(Protocol):
    def ask(self, prompt: str) -> str: ...

    def confirm(self, prompt: str) -> bool: ...

    def confirm_exact(self, prompt: str, expected: str) -> bool: ...

    def write(self, message: str) -> None: ...

    def pause(self, prompt: str) -> None: ...


class Waiter(Protocol):
    def wait(self, seconds: int) -> None: ...


class FilesystemAdapter(Protocol):
    def project_path(self, relative_path: str) -> Path: ...

    def state_path(self, relative_path: str) -> Path: ...

    def read_state(self, relative_path: str) -> bytes | None: ...

    def list_state(
        self,
        relative_directory: str,
        *,
        suffix: str,
    ) -> tuple[str, ...]: ...

    def write_state(
        self,
        relative_path: str,
        contents: bytes,
        *,
        replace: bool,
    ) -> None: ...


class ClockAdapter(Protocol):
    def now(self) -> str: ...


class StageExecutor(Protocol):
    def execute(self, context: StageContext) -> StageExecution: ...


class StageChecker(Protocol):
    def check(self, context: StageContext) -> StageCheck: ...


@dataclass(frozen=True, slots=True)
class OperatorAdapters:
    """All ambient and side-effecting dependencies of the lifecycle core."""

    git: GitAdapter
    github: DiscoveryAdapter
    gcp: DiscoveryAdapter
    terraform: TerraformAdapter
    dns: DiscoveryAdapter
    terminal: OperatorTerminal
    filesystem: FilesystemAdapter
    clock: ClockAdapter
    executor: StageExecutor | None = None
    execution_blockers: tuple[str, ...] = ()
    checker: StageChecker | None = None
    check_blockers: tuple[str, ...] = ()
    artifact_retention: ArtifactRetentionCheckpoint | None = None
