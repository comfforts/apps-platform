"""Execute an exact staging retention batch through a guarded repository session."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
import hashlib
import json
import re
from typing import Protocol

from infrastructure.operator._interfaces import OperatorInterrupted, OperatorTerminal
from infrastructure.operator.artifact_retention import (
    ImageCleanupResult,
    RETENTION_BATCH_SIZE,
    RetentionPreview,
    RetentionRequest,
    retention_image_digest,
)
from infrastructure.operator.registry_coordination import (
    RegistryCoordinationError,
    RegistryLease,
    StagingRegistryCoordinator,
    active_protected_reference_workflow,
)


_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


@dataclass(frozen=True)
class CleanupTarget:
    """The exact version and its complete ordered set of approved tags."""

    digest: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class CleanupBatch:
    """The reviewed repository posture and exact targets for one staging package."""

    package: str
    initially_immutable: bool
    targets: tuple[CleanupTarget, ...]

    @property
    def approval(self) -> str:
        """Bind typed deletion approval to the exact package, setting, digests, and tags."""

        encoded = json.dumps(
            [self.package, self.initially_immutable, [(target.digest, target.tags) for target in self.targets]],
            separators=(",", ":"),
        ).encode()
        return f"delete {hashlib.sha256(encoded).hexdigest()}"


class CleanupBackendError(RuntimeError):
    """Signal a failed or uncertain provider operation without surfacing provider data."""


class CleanupMutationUncertain(CleanupBackendError):
    """Signal a possibly outstanding provider mutation that requires recovery."""


_INTERRUPTIONS = (KeyboardInterrupt, OperatorInterrupted)
_CLEANUP_FAILURES = (CleanupBackendError, *_INTERRUPTIONS)


class CleanupOperations(Protocol):
    """Read protected facts and perform bounded operations on the selected package."""

    def read_preview(self) -> RetentionPreview:
        """Recalculate the batch from fresh complete inventory, tags, and protections."""

    def read_immutability(self) -> bool:
        """Return a verified repository setting or raise a cleanup backend error."""

    def verify_source_bindings(self, batch: CleanupBatch) -> None:
        """Verify the deployment-history bindings for the approved versions."""

    def set_immutability(self, enabled: bool) -> None:
        """Update just the scoped repository setting, including after uncertain writes."""

    def delete_version(self, digest: str) -> None:
        """Delete an approved exact digest and its bound tags."""

    def version_exists(self, digest: str) -> bool:
        """Read the exact version, returning false only on authoritative absence."""


class CleanupSession(CleanupOperations, Protocol):
    """Add shared lock and restoration obligations to the approved cleanup operations."""

    def arm_restoration(self) -> None:
        """Persist the starting setting and arm independently authorized crash recovery."""

    def finish_restoration(self) -> None:
        """Clear the crash recovery obligation after the starting setting is verified."""


class CleanupBackend(Protocol):
    """Provide the shared exclusion and durable recovery required for registry mutations."""

    def acquire(self, batch: CleanupBatch) -> AbstractContextManager[CleanupSession]:
        """Lock the verified staging scope or raise a cleanup backend error.

        Exclude publication and changes to tag bindings and protected references for
        the full session. An unresolved restoration must keep these operations
        blocked after session exit, including after a crash or lost connection.
        """


class CoordinatedCleanupBackend:
    """Pair an approved cleanup session with the same remote lock used by publishers."""

    def __init__(
        self, coordinator: StagingRegistryCoordinator,
        open_operations: Callable[[CleanupBatch], AbstractContextManager[CleanupOperations]],
        *, bind_history: bool = False,
    ) -> None:
        """Use injected scoped operations under the shared staging lock."""

        self._coordinator = coordinator
        self._open_operations = open_operations
        self._bind_history = bind_history

    @contextmanager
    def acquire(self, batch: CleanupBatch) -> Iterator[CleanupSession]:
        """Claim the staging lock before opening operations and keep any pending restoration."""

        try:
            workflow = active_protected_reference_workflow()
            lock = workflow.cleanup_lease(batch.package) if workflow is not None else self._coordinator.acquire(
                "cleanup", batch.package,
            )
            with lock as lease:
                with self._open_operations(batch) as operations:
                    bind = (lambda: self._coordinator.bind_history(lease)) if self._bind_history else None
                    yield _CoordinatedCleanupSession(batch, lease, operations, bind)
        except RegistryCoordinationError as error:
            raise CleanupBackendError(str(error)) from error


class _CoordinatedCleanupSession:
    """Fence every cleanup write and keep restoration in the shared lock record."""

    def __init__(
        self, batch: CleanupBatch, lease: RegistryLease, operations: CleanupOperations,
        bind_history: Callable[[], None] | None,
    ) -> None:
        """Bind exact approved digests, the current lock owner, and scoped operations."""

        self._digests = frozenset(target.digest for target in batch.targets)
        self._initially_immutable = batch.initially_immutable
        self._lease = lease
        self.read_preview = operations.read_preview
        self.read_immutability = operations.read_immutability
        self.version_exists = operations.version_exists
        self._operations = operations
        self._bind_history = bind_history

    def verify_source_bindings(self, batch: CleanupBatch) -> None:
        """Verify the approved bindings and pin their operator state before any write."""

        self._operations.verify_source_bindings(batch)
        if self._bind_history is not None:
            self._guard(self._bind_history)

    def arm_restoration(self) -> None:
        """Persist recovery before any tag-setting mutation."""

        if self._initially_immutable is not True or self.read_immutability() is not True:
            raise CleanupBackendError("RETENTION_LOCK_RECOVERY_STATE_INVALID")
        self._guard(self._lease.arm_restoration)

    def set_immutability(self, enabled: bool) -> None:
        """Update tag immutability only while the recovery obligation is owned."""

        self._guard(self._lease.require_restoration)
        self._mutate(lambda: self._operations.set_immutability(enabled))

    def delete_version(self, digest: str) -> None:
        """Delegate an approved digest only while the cleanup lock is still owned."""

        if digest not in self._digests:
            raise CleanupBackendError("RETENTION_CLEANUP_DIGEST_UNAPPROVED")
        self._guard(self._lease.require_owner)
        self._mutate(lambda: self._operations.delete_version(digest))

    def _mutate(self, operation: Callable[[], None]) -> None:
        """Keep the shared lock if a submitted provider mutation can still complete."""

        try:
            operation()
        except (CleanupMutationUncertain, *_INTERRUPTIONS):
            self._lease.abandon()
            raise

    def finish_restoration(self) -> None:
        """Close the shared obligation after rereading the restored repository."""

        observed = self.read_immutability()
        self._guard(lambda: self._lease.finish_restoration(observed))

    @staticmethod
    def _guard(operation: Callable[[], None]) -> None:
        """Translate shared coordination failures into the cleanup boundary."""

        try:
            operation()
        except RegistryCoordinationError as error:
            raise CleanupBackendError(str(error)) from error


def _batch(preview: RetentionPreview, package: str) -> CleanupBatch:
    """Accept a bounded, duplicate-free batch from the verified package preview."""

    if (
        preview.blocker
        or not package
        or preview.package != package
        or type(preview.immutable_tags) is not bool
        or not 0 < len(preview.proposed_removals) <= RETENTION_BATCH_SIZE
    ):
        raise ValueError("Invalid cleanup batch")
    targets = []
    for proposal in preview.proposed_removals:
        image = proposal.image
        if image.package != package or any(not _TAG.fullmatch(tag) for tag in image.tags):
            raise ValueError("Invalid cleanup target")
        digest = retention_image_digest(package, f"{package}@{image.digest}")
        targets.append(CleanupTarget(digest, tuple(sorted(set(image.tags)))))
    if len({target.digest for target in targets}) != len(targets):
        raise ValueError("Duplicate cleanup target")
    return CleanupBatch(package, preview.immutable_tags, tuple(targets))


class StagingImageRetentionCleanup:
    """Confirm interest and obtain exact approvals before executing a staging batch."""

    def __init__(self, backend: CleanupBackend) -> None:
        """Use an explicit backend that enforces shared exclusion and crash recovery."""

        self._backend = backend

    def execute(
        self,
        request: RetentionRequest,
        preview: RetentionPreview,
        expected_package: str,
        terminal: OperatorTerminal,
    ) -> ImageCleanupResult:
        """Run an approved batch or report a bounded reason before or after a write.

        The caller supplies the expected package from the verified staging session.
        The operator opts in before seeing exact deletion approval. All approvals
        precede backend access. Announce restoration when re-enabling immutability.
        An initially mutable repository keeps its original setting.
        """

        if request.environment != "staging":
            return ImageCleanupResult("blocked", "RETENTION_ENVIRONMENT_UNSUPPORTED")
        if preview.blocker:
            return ImageCleanupResult("blocked", preview.blocker)
        if not preview.proposed_removals:
            return ImageCleanupResult("no-removals")
        try:
            batch = _batch(preview, expected_package)
        except ValueError:
            return ImageCleanupResult("blocked", "RETENTION_CLEANUP_BATCH_INVALID")

        repository = batch.package.rsplit("/", 1)[0]
        targets = [
            f"{batch.package}@{target.digest} · tags {', '.join(target.tags) or '(none)'}"
            for target in batch.targets
        ]
        try:
            terminal.write("Proceed with recommended digests removal [y/N]")
            if not terminal.confirm(""):
                return ImageCleanupResult("declined")
            terminal.write("\n".join(["Approve deletion of this exact batch?", *targets, "", f'Type "{batch.approval}"']))
            if not terminal.confirm_exact("", batch.approval):
                return ImageCleanupResult("declined")
            if batch.initially_immutable:
                approval = f"disable immutability {repository}"
                terminal.write(f'Temporarily disable tag immutability for {repository}?\n\nType "{approval}"')
                if not terminal.confirm_exact("", approval):
                    return ImageCleanupResult("declined")
        except (EOFError, KeyboardInterrupt, OperatorInterrupted):
            return ImageCleanupResult("declined")

        result = ImageCleanupResult("blocked", "RETENTION_CLEANUP_SESSION_FAILED")
        ran_batch = False
        try:
            with self._backend.acquire(batch) as session:
                result = self._execute_approved(session, batch, terminal)
                ran_batch = True
        except _CLEANUP_FAILURES as error:
            code = str(error)
            if code == "RETENTION_LOCK_RESTORATION_PENDING":
                result = replace(result, outcome="restoration-pending", blocker=code)
            elif (ran_batch or code == "RETENTION_CLEANUP_LOCK_UNCERTAIN") and not result.recovery_required:
                result = replace(result, outcome="recovery-required", blocker="RETENTION_CLEANUP_SESSION_FAILED")
            elif (
                not result.recovery_required
                and isinstance(error, CleanupBackendError)
                and code.startswith("RETENTION_LOCK_")
            ):
                result = replace(result, outcome="blocked", blocker=code)
            elif not result.blocker:
                result = replace(result, outcome="blocked", blocker="RETENTION_CLEANUP_SESSION_FAILED")
        return result

    @staticmethod
    def _recheck(session: CleanupSession, batch: CleanupBatch, immutable: bool) -> None:
        """Reject any change to the approved targets, posture, or durable bindings."""

        try:
            current = _batch(session.read_preview(), batch.package)
        except ValueError as error:
            raise CleanupBackendError from error
        if current != replace(batch, initially_immutable=immutable):
            raise CleanupBackendError
        session.verify_source_bindings(batch)

    def _execute_approved(
        self, session: CleanupSession, batch: CleanupBatch, terminal: OperatorTerminal,
    ) -> ImageCleanupResult:
        """Verify the guarded batch, then announce and attempt any required restoration."""

        try:
            if session.read_immutability() is not batch.initially_immutable:
                raise CleanupBackendError
            self._recheck(session, batch, batch.initially_immutable)
        except CleanupBackendError:
            return ImageCleanupResult("blocked", "RETENTION_CLEANUP_RECHECK_FAILED")
        except _INTERRUPTIONS:
            return ImageCleanupResult("blocked", "RETENTION_CLEANUP_INTERRUPTED")

        if batch.initially_immutable:
            try:
                session.arm_restoration()
            except _CLEANUP_FAILURES:
                return ImageCleanupResult("restoration-pending", "RETENTION_CLEANUP_RESTORATION_PENDING")

        deleted: list[str] = []
        blocker = None
        uncertain = False
        failure_code = "RETENTION_CLEANUP_DISABLE_FAILED"
        try:
            if batch.initially_immutable:
                session.set_immutability(False)
                if session.read_immutability() is not False:
                    raise CleanupBackendError
                failure_code = "RETENTION_CLEANUP_RECHECK_FAILED"
                self._recheck(session, batch, False)
            failure_code = "RETENTION_CLEANUP_DELETE_FAILED"
            for target in batch.targets:
                delete_failure = None
                try:
                    session.delete_version(target.digest)
                except _CLEANUP_FAILURES as error:
                    delete_failure = error
                try:
                    absent = session.version_exists(target.digest) is False
                except CleanupBackendError:
                    if delete_failure is not None:
                        raise delete_failure
                    raise
                if absent:
                    deleted.append(target.digest)
                if delete_failure is not None:
                    raise delete_failure
                if not absent:
                    raise CleanupBackendError
        except CleanupMutationUncertain:
            blocker = failure_code
            uncertain = True
        except CleanupBackendError:
            blocker = failure_code
        except _INTERRUPTIONS:
            blocker = "RETENTION_CLEANUP_INTERRUPTED"
            uncertain = True
        finally:
            if batch.initially_immutable:
                repository = batch.package.rsplit("/", 1)[0]
                try:
                    terminal.write(f"Enabling immutability {repository}")
                except (OSError, *_INTERRUPTIONS):
                    # Restore even if the terminal disconnects or is interrupted.
                    pass
            final_setting, restored, restore_uncertain = self._restore(
                session, batch.initially_immutable, preserve_obligation=uncertain,
            )

        if not restored:
            return ImageCleanupResult(
                "restoration-pending", "RETENTION_CLEANUP_RESTORATION_PENDING", tuple(deleted), final_setting,
            )
        if uncertain or restore_uncertain:
            return ImageCleanupResult(
                "recovery-required", blocker or "RETENTION_CLEANUP_PROVIDER_UNCERTAIN", tuple(deleted), final_setting,
            )
        return ImageCleanupResult("blocked" if blocker else "deleted", blocker, tuple(deleted), final_setting)

    @staticmethod
    def _restore(
        session: CleanupSession, original: bool, *, preserve_obligation: bool,
    ) -> tuple[bool | None, bool, bool]:
        """Read back the original posture and close recovery only on verified success."""

        uncertain = False
        if original:
            try:
                session.set_immutability(True)
            except (CleanupMutationUncertain, *_INTERRUPTIONS):
                uncertain = True
            except _CLEANUP_FAILURES:
                # A lost response can follow a successful write. Verify independently.
                pass
        final_setting = None
        try:
            observed = session.read_immutability()
            if type(observed) is bool:
                final_setting = observed
            if final_setting is not original:
                return final_setting, False, uncertain
            if original:
                if preserve_obligation or uncertain:
                    return final_setting, False, uncertain
                session.finish_restoration()
        except _CLEANUP_FAILURES:
            return final_setting, False, uncertain
        return final_setting, True, uncertain
