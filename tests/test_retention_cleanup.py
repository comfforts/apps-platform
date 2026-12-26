"""Exercise the standalone staging cleanup with guarded in-memory providers."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from functools import partial
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from infrastructure.operator.artifact_retention import (
    RegistryImage,
    RemovalProposal,
    RetentionPreview,
    RetentionRequest,
    calculate_retention_preview,
)
from infrastructure.operator.cli import main
from infrastructure.operator.local import review_local_image_retention
from infrastructure.operator.local_artifact_retention import LocalArtifactRetention
from infrastructure.operator.local_fixture_retention import LocalFixtureArtifactRetention
from infrastructure.operator.retention_cleanup import CleanupBackendError, StagingImageRetentionCleanup


_EDGE = "us-west1-docker.pkg.dev/comfforts-platform-non-prod/app-platform-images/shared-edge"
_FIXTURE = "us-west1-docker.pkg.dev/comfforts-fixtures-nonprod/app-platform-images/fixture"
_REQUEST = RetentionRequest("staging")


def _preview(package=_EDGE, immutable=True):
    """Return seven versions so the retention policy proposes the two oldest."""

    return calculate_retention_preview(
        package, None, [
            RegistryImage(package, f"sha256:{index:064x}", index, True, (f"source-{index:040x}",))
            for index in range(1, 8)
        ], (), immutable_tags=immutable,
    )


class _Terminal:
    """Capture displayed text and consume exact approval responses in order."""

    def __init__(self, events, answers):
        self.events = events
        self.answers = iter(answers)

    def write(self, message):
        self.events.append(("display", message))

    def confirm_exact(self, prompt, expected):
        self.events.append(("prompt", expected))
        answer = next(self.answers)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class _GuardedRepository:
    """Record operations without accessing a registry, credentials, or live state."""

    def __init__(self, preview, events):
        self.preview = preview
        self.events = events
        self.immutable = preview.immutable_tags
        self.digests = {item.image.digest for item in preview.proposed_removals}
        self.change_after_disable = False
        self.disable_fails_after_write = False
        self.disable_has_no_effect = False
        self.restore_fails = False
        self.restore_response_lost = False
        self.binding_failure = False
        self.delete_failure = None
        self.verification_failure = None
        self.restoration_pending = False

    @contextmanager
    def acquire(self, batch):
        self.events.append(("acquire", batch.package))
        try:
            yield self
        finally:
            self.events.append(("close", self.restoration_pending))

    def read_preview(self):
        self.events.append(("preview", self.immutable))
        preview = replace(self.preview, immutable_tags=self.immutable)
        if not self.immutable and self.change_after_disable:
            return replace(preview, proposed_removals=preview.proposed_removals[1:])
        return preview

    def read_immutability(self):
        self.events.append(("read", self.immutable))
        return self.immutable

    def verify_source_bindings(self, batch):
        self.events.append(("verify-bindings", tuple(target.tags for target in batch.targets)))
        if self.binding_failure:
            raise CleanupBackendError

    def arm_restoration(self):
        self.events.append(("arm-recovery",))
        self.restoration_pending = True

    def set_immutability(self, enabled):
        self.events.append(("set", enabled))
        if enabled and self.restore_fails:
            raise CleanupBackendError
        if enabled or not self.disable_has_no_effect:
            self.immutable = enabled
        if (enabled and self.restore_response_lost) or (not enabled and self.disable_fails_after_write):
            raise CleanupBackendError

    def delete_version(self, digest):
        self.events.append(("delete", digest))
        if self.delete_failure and self.delete_failure[0] == digest:
            raise self.delete_failure[1]
        if self.immutable:
            raise AssertionError("delete attempted while immutable")
        self.digests.remove(digest)

    def version_exists(self, digest):
        self.events.append(("verify-delete", digest))
        if digest == self.verification_failure:
            raise CleanupBackendError
        return digest in self.digests

    def finish_restoration(self):
        self.events.append(("finish-recovery",))
        self.restoration_pending = False


class RetentionCleanupTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.preview = _preview()
        self.repo = _GuardedRepository(self.preview, self.events)
        self.gate = StagingImageRetentionCleanup(self.repo)
        self.first, self.second = (proposal.image.digest for proposal in self.preview.proposed_removals)

    def _execute(self, *answers, request=_REQUEST, preview=None, package=_EDGE):
        """Run the public execution boundary with fake typed confirmations."""

        return self.gate.execute(request, preview or self.preview, package, _Terminal(self.events, answers))

    def test_immutable_batch_has_two_approvals_and_verifies_every_write(self):
        """Acquire the shared guard only after both exact confirmations."""

        result = self._execute(True, True)
        self.assertEqual(result.outcome, "deleted")
        self.assertEqual(result.deleted_digests, (self.first, self.second))
        self.assertIs(result.final_immutable_tags, True)
        self.assertIn(f"{_EDGE}@{self.first}", self.events[0][1])
        self.assertIn("source-" + f"{1:040x}", self.events[0][1])
        self.assertRegex(self.events[1][1], r"^delete [0-9a-f]{64}$")
        self.assertEqual(self.events[3], ("prompt", f"disable immutability {_EDGE.rsplit('/', 1)[0]}"))
        bindings = ("verify-bindings", tuple(item.image.tags for item in self.preview.proposed_removals))
        self.assertEqual(self.events[4:], [
            ("acquire", _EDGE), ("read", True), ("preview", True), bindings, ("arm-recovery",),
            ("set", False), ("read", False), ("preview", False), bindings,
            ("delete", self.first), ("verify-delete", self.first),
            ("delete", self.second), ("verify-delete", self.second),
            ("set", True), ("read", True), ("finish-recovery",), ("close", False),
        ])

    def test_declined_or_interrupted_approval_leaves_backend_closed(self):
        """Require both confirmations and treat EOF as a declined approval."""

        for answers in ((False,), (True, False), (True, EOFError())):
            with self.subTest(answers=answers):
                self.events.clear()
                self.assertEqual(self._execute(*answers).outcome, "declined")
                self.assertTrue(all(event[0] in {"display", "prompt"} for event in self.events))

    def test_production_cross_package_and_oversized_batches_are_blocked(self):
        """Reject unsupported scope and invalid batches before displaying an approval."""

        images = tuple(
            RemovalProposal(RegistryImage(_EDGE, f"sha256:{index:064x}", index, True), False)
            for index in range(1, 12)
        )
        for request, preview, expected_package, blocker in (
            (RetentionRequest("production"), self.preview, _EDGE, "RETENTION_ENVIRONMENT_UNSUPPORTED"),
            (_REQUEST, self.preview, _FIXTURE, "RETENTION_CLEANUP_BATCH_INVALID"),
            (_REQUEST, replace(self.preview, proposed_removals=images), _EDGE, "RETENTION_CLEANUP_BATCH_INVALID"),
        ):
            with self.subTest(blocker=blocker):
                self.assertEqual(self._execute(request=request, preview=preview, package=expected_package).blocker, blocker)
                self.assertEqual(self.events, [])

    def test_missing_source_binding_blocks_before_change(self):
        """A batch with an unverified durable source tag cannot open the window."""

        self.repo.binding_failure = True
        result = self._execute(True, True)
        self.assertEqual(result.blocker, "RETENTION_CLEANUP_RECHECK_FAILED")
        self.assertNotIn(("set", False), self.events)
        self.assertNotIn(("arm-recovery",), self.events)

    def test_changed_protection_after_disable_restores_without_deleting(self):
        """An updated protected digest invalidates the exact approved batch."""

        self.repo.change_after_disable = True
        result = self._execute(True, True)
        self.assertEqual(result.blocker, "RETENTION_CLEANUP_RECHECK_FAILED")
        self.assertEqual(result.deleted_digests, ())
        self.assertEqual(self.events[-4:], [("set", True), ("read", True), ("finish-recovery",), ("close", False)])

    def test_unverified_disable_always_attempts_restore(self):
        """Restore after either a lost disable response or unchanged readback."""

        for attribute in ("disable_fails_after_write", "disable_has_no_effect"):
            with self.subTest(attribute=attribute):
                self.events.clear()
                self.repo = _GuardedRepository(self.preview, self.events)
                self.gate = StagingImageRetentionCleanup(self.repo)
                setattr(self.repo, attribute, True)
                result = self._execute(True, True)
                self.assertEqual(result.blocker, "RETENTION_CLEANUP_DISABLE_FAILED")
                self.assertEqual(result.deleted_digests, ())
                self.assertEqual(self.events[-4:], [("set", True), ("read", True), ("finish-recovery",), ("close", False)])

    def test_partial_deletion_and_interruption_restore_and_report_verified_digests(self):
        """Stop at the failed target and preserve the verified deletion result."""

        for error, blocker in (
            (CleanupBackendError(), "RETENTION_CLEANUP_DELETE_FAILED"),
            (KeyboardInterrupt(), "RETENTION_CLEANUP_INTERRUPTED"),
        ):
            with self.subTest(blocker=blocker):
                self.events.clear()
                self.repo = _GuardedRepository(self.preview, self.events)
                self.gate = StagingImageRetentionCleanup(self.repo)
                self.repo.delete_failure = (self.second, error)
                result = self._execute(True, True)
                self.assertEqual(result.blocker, blocker)
                self.assertEqual(result.deleted_digests, (self.first,))
                self.assertIs(result.final_immutable_tags, True)
                self.assertEqual(self.repo.digests, {self.second})

    def test_failed_deletion_readback_stops_batch(self):
        """Report no confirmed deletion if the authoritative read fails."""

        self.repo.verification_failure = self.first
        result = self._execute(True, True)
        self.assertEqual(result.blocker, "RETENTION_CLEANUP_DELETE_FAILED")
        self.assertEqual(result.deleted_digests, ())
        self.assertNotIn(("delete", self.second), self.events)
        self.assertIs(result.final_immutable_tags, True)

    def test_uncertain_restoration_retains_recovery_obligation_until_verified(self):
        """Close recovery only after readback confirms the original setting."""

        self.repo.restore_fails = True
        result = self._execute(True, True)
        self.assertEqual(result.outcome, "restoration-pending")
        self.assertEqual(result.deleted_digests, (self.first, self.second))
        self.assertIs(result.final_immutable_tags, False)
        self.assertTrue(self.repo.restoration_pending)
        self.assertNotIn(("finish-recovery",), self.events)

        self.repo = _GuardedRepository(self.preview, self.events)
        self.gate = StagingImageRetentionCleanup(self.repo)
        self.repo.restore_response_lost = True
        result = self._execute(True, True)
        self.assertEqual(result.outcome, "deleted")
        self.assertEqual(self.events[-3:], [("read", True), ("finish-recovery",), ("close", False)])

    def test_initially_mutable_repository_preserves_its_setting(self):
        """Use deletion approval only and verify the original mutable posture."""

        preview = _preview(immutable=False)
        self.repo = _GuardedRepository(preview, self.events)
        self.gate = StagingImageRetentionCleanup(self.repo)
        result = self._execute(True, preview=preview)
        self.assertEqual(result.outcome, "deleted")
        self.assertIs(result.final_immutable_tags, False)
        self.assertEqual(sum(event[0] == "prompt" for event in self.events), 1)
        self.assertFalse(any(event[0] in {"set", "arm-recovery", "finish-recovery"} for event in self.events))

    def test_standalone_processes_both_registries_only_after_verified_restoration(self):
        """Exercise the real standalone dispatch with its guarded backend injected."""

        for fail_restore in (False, True):
            with self.subTest(fail_restore=fail_restore):
                events = []
                fixture_preview = _preview(_FIXTURE)
                edge = _GuardedRepository(self.preview, events)
                edge.restore_fails = fail_restore
                fixture = _GuardedRepository(fixture_preview, events)
                repositories = {_EDGE: edge, _FIXTURE: fixture}
                backend = Mock()
                backend.acquire.side_effect = lambda batch: repositories[batch.package].acquire(batch)
                review = partial(review_local_image_retention, cleanup_executor=StagingImageRetentionCleanup(backend))
                with (
                    TemporaryDirectory() as directory,
                    patch("infrastructure.operator.local._verified_gcp_session", return_value=Mock(state_root=Path(directory))),
                    patch("infrastructure.operator.local.ConsoleTerminal", return_value=_Terminal(events, [True] * 4)),
                    patch("infrastructure.operator.local._verified_image_provider", return_value=Mock(
                        shared_edge_image_package=_EDGE, fixture_image_package=_FIXTURE,
                    )),
                    patch("infrastructure.operator.local._local_generation_provider"),
                    patch.object(LocalArtifactRetention, "preview", return_value=self.preview),
                    patch.object(LocalFixtureArtifactRetention, "preview_package", return_value=fixture_preview),
                    redirect_stdout(StringIO()) as output,
                    redirect_stderr(StringIO()),
                ):
                    status = main(["image-retention", "--environment", "staging"], retention_review=review)
                packages = json.loads(output.getvalue())["packages"]
                self.assertEqual(status, 2 if fail_restore else 0)
                self.assertEqual(packages["shared-edge"]["cleanup"]["outcome"], "restoration-pending" if fail_restore else "deleted")
                if fail_restore:
                    self.assertEqual(packages["fixture"]["blockers"], ["RETENTION_CLEANUP_PREVIOUS_RESTORATION_PENDING"])
                    self.assertNotIn(("acquire", _FIXTURE), events)
                else:
                    self.assertEqual(packages["fixture"]["cleanup"]["outcome"], "deleted")
                    self.assertLess(events.index(("finish-recovery",)), events.index(("acquire", _FIXTURE)))
