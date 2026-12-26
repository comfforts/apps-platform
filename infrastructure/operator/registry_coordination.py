"""Coordinate staging image operations and recover an abandoned tag setting."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
import re
from subprocess import TimeoutExpired
from typing import Iterator, Protocol
from uuid import uuid4

from infrastructure.operator._interfaces import OperatorInterrupted, OperatorTerminal


_OPERATIONS = frozenset({"publish", "protected-change", "cleanup"})


class RegistryCoordinationError(RuntimeError):
    """Carry a stable coordination blocker without provider or operator data."""


@dataclass(frozen=True)
class RegistryLock:
    """The shared staging lock and its optional duty to re-enable immutable tags."""

    owner: str | None = None
    operation: str | None = None
    package: str | None = None
    restore_immutability: bool = False
    history_scope: str | None = None


@dataclass(frozen=True)
class LockSnapshot:
    """One provider generation of the lock. Generation zero is an absent object."""

    generation: int
    lock: RegistryLock


class RegistryLockStore(Protocol):
    """Provide a shared authoritative read and an atomic conditional replacement."""

    def read(self) -> LockSnapshot:
        """Read the closed staging record or raise a coordination error."""

    def replace(self, generation: int, lock: RegistryLock) -> LockSnapshot:
        """Replace only the expected generation and return the new generation."""


class RegistryRecoverySettings(Protocol):
    """Expose only repository tag-setting readback and restoration."""

    def read_immutability(self, package: str) -> bool:
        """Read the verified staging package's repository setting."""

    def enable_immutability(self, package: str) -> None:
        """Restore immutable tags for the verified staging package."""


@dataclass(frozen=True)
class RegistryRecoveryResult:
    """The scoped outcome of a read-only, declined, or approved recovery."""

    outcome: str
    package: str | None = None
    blocker: str | None = None
    immutable_tags: bool | None = None


class RegistryLease:
    """Hold one generation-fenced staging lock until safe release."""

    def __init__(self, store: RegistryLockStore, snapshot: LockSnapshot) -> None:
        """Bind the acquired lock generation and default to release after ordinary errors."""

        self._store = store
        self._snapshot = snapshot
        self._keep_on_failure = False
        self._abandoned = False

    def require_owner(self) -> None:
        """Verify ownership immediately before a provider side effect."""

        if self._store.read() != self._snapshot:
            raise RegistryCoordinationError("RETENTION_LOCK_OWNERSHIP_LOST")

    @property
    def package(self) -> str | None:
        """Identify the package named in the current lease."""

        return self._snapshot.lock.package

    def bind_history(self, scope: str) -> None:
        """Pin the verified operator state lineage before its first approved cleanup."""

        lock = self._snapshot.lock
        if lock.operation != "cleanup" or lock.history_scope not in {None, scope} or not _history_scope_valid(scope):
            raise RegistryCoordinationError("RETENTION_LOCK_HISTORY_SCOPE_MISMATCH")
        if lock.history_scope is None:
            self._snapshot = self._store.replace(self._snapshot.generation, replace(lock, history_scope=scope))

    @property
    def unfinished(self) -> bool:
        """Report whether recovery must run before any new protected operation."""

        return self._abandoned or self._snapshot.lock.restore_immutability

    @contextmanager
    def cleanup(self, package: str) -> Iterator[RegistryLease]:
        """Enter cleanup under the same deployment owner without releasing the lock."""

        previous = self._snapshot.lock
        if previous.package != package or previous.operation != "protected-change" or self.unfinished:
            raise RegistryCoordinationError("RETENTION_LOCK_SCOPE_INVALID")
        try:
            self._snapshot = self._store.replace(self._snapshot.generation, replace(previous, operation="cleanup"))
        except RegistryCoordinationError as error:
            self.abandon()
            raise RegistryCoordinationError("RETENTION_CLEANUP_LOCK_UNCERTAIN") from error
        try:
            yield self
        finally:
            if not self.unfinished:
                restored = replace(self._snapshot.lock, operation="protected-change")
                try:
                    self._snapshot = self._store.replace(self._snapshot.generation, restored)
                except RegistryCoordinationError as error:
                    self.abandon()
                    raise RegistryCoordinationError("RETENTION_CLEANUP_LOCK_UNCERTAIN") from error

    def keep_on_failure(self) -> None:
        """Leave an uncertain provider operation for independently confirmed recovery."""

        self._keep_on_failure = True

    def provider_work_complete(self) -> None:
        """Clear the uncertainty flag after a provider operation closes with readback."""

        self._keep_on_failure = False

    def abandon(self, *, only_if_uncertain: bool = False) -> None:
        """Keep the lock after interruption, including when a caller reports the failure."""

        self._abandoned = self._abandoned or (not only_if_uncertain or self._keep_on_failure)

    def require_restoration(self) -> None:
        """Verify that recovery is armed and the caller still owns the shared lock."""

        if not self._snapshot.lock.restore_immutability:
            raise RegistryCoordinationError("RETENTION_LOCK_RECOVERY_STATE_INVALID")
        self.require_owner()

    def arm_restoration(self) -> None:
        """Persist the obligation under the held cleanup lock before disabling immutability."""

        lock = self._snapshot.lock
        if lock.operation != "cleanup" or lock.package is None or lock.restore_immutability:
            raise RegistryCoordinationError("RETENTION_LOCK_RECOVERY_STATE_INVALID")
        self.keep_on_failure()
        self._snapshot = self._store.replace(self._snapshot.generation, replace(lock, restore_immutability=True))

    def finish_restoration(self, observed: bool) -> None:
        """Clear the obligation only after an authoritative immutable setting readback."""

        lock = self._snapshot.lock
        if observed is not True or not lock.restore_immutability:
            raise RegistryCoordinationError("RETENTION_LOCK_RESTORATION_UNVERIFIED")
        self._snapshot = self._store.replace(self._snapshot.generation, replace(lock, restore_immutability=False))
        self._keep_on_failure = False

    def release(self, *, failed: bool = False) -> None:
        """Release only this lock generation when no recovery obligation remains."""

        if self._snapshot.lock.restore_immutability or self._abandoned or (failed and self._keep_on_failure):
            return
        self._snapshot = self._store.replace(
            self._snapshot.generation, RegistryLock(history_scope=self._snapshot.lock.history_scope),
        )


class ProtectedReferenceWorkflow:
    """Hold one shared lease from protected workflow admission through result persistence."""

    def __init__(self, acquire: Callable[[], AbstractContextManager[RegistryLease]], stack: ExitStack) -> None:
        """Hold the acquisition boundary until the command needs to protect references."""

        self._acquire = acquire
        self._stack = stack
        self._lease: RegistryLease | None = None

    def require_lock(self) -> bool:
        """Acquire or verify the command's lease and report whether it was just acquired."""

        if self._lease is None:
            self._lease = self._stack.enter_context(self._acquire())
            self._lease.require_owner()
            return True
        self._lease.require_owner()
        return False

    def publication_lease(self, package: str) -> RegistryLease:
        """Join the enclosing workflow only for publication to its exact package."""

        self.require_lock()
        assert self._lease is not None
        if package != self._lease.package:
            raise RegistryCoordinationError("RETENTION_LOCK_SCOPE_INVALID")
        return self._lease

    @contextmanager
    def cleanup_lease(self, package: str) -> Iterator[RegistryLease]:
        """Borrow the deployment lease for its own repository's approved batch."""

        lease = self.publication_lease(package)
        with lease.cleanup(package):
            yield lease

    def abandon(self) -> None:
        """Retain an acquired lease until independent recovery verifies an interruption."""

        if self._lease is not None:
            self._lease.abandon()


_PROTECTED_REFERENCE_WORKFLOW: ContextVar[ProtectedReferenceWorkflow | None] = ContextVar(
    "protected_reference_workflow", default=None,
)


def active_protected_reference_workflow() -> ProtectedReferenceWorkflow | None:
    """Return the protected workflow in this command context, if any."""

    return _PROTECTED_REFERENCE_WORKFLOW.get()


def require_protected_reference_lock() -> bool:
    """Acquire or verify the CLI workflow's lease at a deferred mutation boundary."""

    workflow = active_protected_reference_workflow()
    return workflow.require_lock() if workflow is not None else False


@contextmanager
def protected_reference_effect() -> Iterator[None]:
    """Fence an approved provider write and retain the lease if its completion is uncertain."""

    workflow = active_protected_reference_workflow()
    if workflow is not None:
        workflow.require_lock()
    try:
        yield
    except (KeyboardInterrupt, OperatorInterrupted, TimeoutExpired):
        if workflow is not None:
            workflow.abandon()
        raise


@contextmanager
def protect_reference_workflow(
    acquire: Callable[[], AbstractContextManager[RegistryLease]], *, deferred: bool,
) -> Iterator[ProtectedReferenceWorkflow]:
    """Keep one lease through protected reference changes and their durable readback."""

    if active_protected_reference_workflow() is not None:
        raise RegistryCoordinationError("RETENTION_LOCK_SCOPE_INVALID")
    with ExitStack() as stack:
        workflow = ProtectedReferenceWorkflow(acquire, stack)
        if not deferred:
            workflow.require_lock()
        token = _PROTECTED_REFERENCE_WORKFLOW.set(workflow)
        try:
            yield workflow
        except (KeyboardInterrupt, OperatorInterrupted):
            workflow.abandon()
            raise
        finally:
            _PROTECTED_REFERENCE_WORKFLOW.reset(token)


def _history_scope_valid(scope: str) -> bool:
    """Recognize a canonical state-lineage identifier."""

    return isinstance(scope, str) and re.fullmatch(r"[0-9a-f]{64}", scope) is not None


class StagingRegistryCoordinator:
    """Serialize both staging registries through one non-expiring lock."""

    def __init__(
        self, store: RegistryLockStore, packages: tuple[str, str], *, history_scope: Callable[[], str] | None = None,
    ) -> None:
        """Use the fixed platform package and the verified fixture package as the closed scope."""

        self._store = store
        self._packages = frozenset(packages)
        self._history_scope = history_scope

    def bind_history(self, lease: RegistryLease) -> None:
        """Require an authoritative state lineage before opening any deletion window."""

        if self._history_scope is None:
            raise RegistryCoordinationError("RETENTION_LOCK_HISTORY_SCOPE_UNAVAILABLE")
        lease.bind_history(self._history_scope())

    def _read(self) -> LockSnapshot:
        """Fail closed on a malformed record or one outside the two staging packages."""

        snapshot = self._store.read()
        if type(snapshot.generation) is not int or snapshot.generation < 0:
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        lock = snapshot.lock
        if lock.history_scope is not None and not _history_scope_valid(lock.history_scope):
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        valid = lock == RegistryLock(history_scope=lock.history_scope) or (
            snapshot.generation > 0
            and isinstance(lock.owner, str)
            and re.fullmatch(r"[0-9a-f]{32}", lock.owner) is not None
            and lock.operation in _OPERATIONS | {"recover"}
            and lock.package in self._packages
            and type(lock.restore_immutability) is bool
            and (not lock.restore_immutability or lock.operation in {"cleanup", "recover"})
        )
        if not valid:
            raise RegistryCoordinationError("RETENTION_LOCK_RECORD_INVALID")
        return snapshot

    @contextmanager
    def acquire(self, operation: str, package: str) -> Iterator[RegistryLease]:
        """Acquire an idle lock, rejecting active work or pending restoration for either package."""

        if package not in self._packages or operation not in _OPERATIONS:
            raise RegistryCoordinationError("RETENTION_LOCK_SCOPE_INVALID")
        current = self._read()
        if current.lock.owner is not None:
            code = "RETENTION_LOCK_RESTORATION_PENDING" if current.lock.restore_immutability else "RETENTION_LOCK_BUSY"
            raise RegistryCoordinationError(code)
        if current.lock.history_scope is not None and (
            self._history_scope is None or self._history_scope() != current.lock.history_scope
        ):
            raise RegistryCoordinationError("RETENTION_LOCK_HISTORY_SCOPE_MISMATCH")
        acquired = self._store.replace(
            current.generation, RegistryLock(uuid4().hex, operation, package, history_scope=current.lock.history_scope),
        )
        lease = RegistryLease(self._store, acquired)
        try:
            yield lease
        except BaseException:
            lease.release(failed=True)
            raise
        else:
            lease.release()

    def protect_workflow(
        self, package: str, *, deferred: bool,
    ) -> AbstractContextManager[ProtectedReferenceWorkflow]:
        """Coordinate a staging command and allow its own publisher to reuse the lease."""

        if package not in self._packages:
            raise RegistryCoordinationError("RETENTION_LOCK_SCOPE_INVALID")
        return protect_reference_workflow(lambda: self.acquire("protected-change", package), deferred=deferred)

    def recover(self, terminal: OperatorTerminal, settings: RegistryRecoverySettings) -> RegistryRecoveryResult:
        """Recover a stopped operation with typed approval bound to the observed generation.

        An operator verifies the previous client and any submitted provider work have
        stopped before confirming. Recovery only enables immutable tags when an
        obligation was recorded. It never opens a cleanup or publication session.
        """

        package = None
        try:
            current = self._read()
            previous = current.lock
            if previous.owner is None:
                return RegistryRecoveryResult("idle")
            package = previous.package
            assert package is not None
            approval = f"recover staging registry lock {current.generation}"
            action = "Restore immutable tags and release" if previous.restore_immutability else "Release"
            terminal.write(
                f"{action} the abandoned {previous.operation} lock for {package}.\n"
                "Verify the original operator and any submitted provider operations have stopped.\n\n"
                f'Type "{approval}"'
            )
            try:
                if not terminal.confirm_exact("", approval):
                    return RegistryRecoveryResult("declined", package)
            except EOFError:
                return RegistryRecoveryResult("declined", package)
            claimed = self._store.replace(current.generation, replace(previous, owner=uuid4().hex, operation="recover"))
            lease = RegistryLease(self._store, claimed)
            observed = None
            if previous.restore_immutability:
                lease.require_owner()
                if settings.read_immutability(package) is not True:
                    lease.require_owner()
                    try:
                        settings.enable_immutability(package)
                    except RegistryCoordinationError:
                        # A lost response may follow a successful update. Verify independently.
                        pass
                observed = settings.read_immutability(package)
                lease.finish_restoration(observed)
            lease.release()
            return RegistryRecoveryResult("recovered", package, immutable_tags=observed)
        except RegistryCoordinationError as error:
            return RegistryRecoveryResult("blocked", package, str(error))
        except (KeyboardInterrupt, OperatorInterrupted):
            return RegistryRecoveryResult("blocked", package, "RETENTION_LOCK_RECOVERY_INTERRUPTED")
