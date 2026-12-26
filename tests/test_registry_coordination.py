"""Exercise staging coordination, settings-only recovery, and provider request scope."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from subprocess import TimeoutExpired
import unittest
from unittest.mock import Mock, patch

import httpx

from infrastructure.operator.artifact_registry import (
    delete_registry_version,
    read_artifact_registry_inventory,
    read_registry_tag_immutability,
    registry_version_exists,
    restore_registry_tag_immutability,
)
from infrastructure.operator.artifact_retention import RetentionPreview
from infrastructure.operator.cli import main
from infrastructure.operator.local import recover_local_image_retention
from infrastructure.operator.registry_coordination import (
    LockSnapshot,
    RegistryCoordinationError,
    RegistryLock,
    RegistryRecoveryResult,
    StagingRegistryCoordinator,
    protected_reference_effect,
    require_protected_reference_lock,
)
from infrastructure.operator.registry_lock_storage import GcsRegistryLockStore
from infrastructure.operator.retention_cleanup import CleanupBatch, CleanupTarget, CoordinatedCleanupBackend


_EDGE = "us-west1-docker.pkg.dev/comfforts-platform-non-prod/app-platform-images/shared-edge"
_FIXTURE = "us-west1-docker.pkg.dev/comfforts-fixtures-nonprod/app-platform-images/fixture"
_PACKAGES = (_EDGE, _FIXTURE)
_BUCKET = "comfforts-ap-stg-455651441682-platform-state"
_PROJECT_NUMBER = "455651441682"
_OBJECT = "operator/registry-retention/coordination.v1.json"


class _MemoryStore:
    """Share a single simulated provider generation across independent coordinators."""

    def __init__(self):
        self.current = LockSnapshot(0, RegistryLock())

    def read(self):
        return self.current

    def replace(self, generation, lock):
        if generation != self.current.generation:
            raise RegistryCoordinationError("RETENTION_LOCK_CHANGED")
        self.current = LockSnapshot(generation + 1, lock)
        return self.current


class _Settings:
    """Track the exact package and only its immutable-tags field."""

    def __init__(self):
        self.immutable = dict.fromkeys(_PACKAGES, True)
        self.events = []
        self.lose_response = False
        self.restore_fails = False

    def read_immutability(self, package):
        self.events.append(("read", package))
        return self.immutable[package]

    def enable_immutability(self, package):
        self.events.append(("enable", package))
        if self.restore_fails:
            raise RegistryCoordinationError("unfinished update")
        self.immutable[package] = True
        if self.lose_response:
            raise RegistryCoordinationError("lost response")


class RegistryCoordinationTest(unittest.TestCase):
    """Check cross-package exclusion and takeover only after explicit approval."""

    def test_publication_lock_is_shared_by_both_packages_and_cleanup(self):
        store = _MemoryStore()
        publisher, other = (StagingRegistryCoordinator(store, _PACKAGES) for _ in range(2))
        with publisher.acquire("publish", _EDGE):
            for operation, package in (
                ("publish", _FIXTURE), ("cleanup", _EDGE), ("cleanup", _FIXTURE), ("protected-change", _FIXTURE),
            ):
                with self.assertRaisesRegex(RegistryCoordinationError, "^RETENTION_LOCK_BUSY$"):
                    with other.acquire(operation, package):
                        self.fail("lock acquired during publication")
        with other.acquire("publish", _FIXTURE):
            self.assertEqual(store.read().lock.package, _FIXTURE)
        self.assertEqual(store.read().lock, RegistryLock())

    def test_protected_workflow_defers_for_bootstrap_then_spans_both_registries(self):
        """Bootstrap has no lease until the first protected stage needs it."""

        store = _MemoryStore()
        workflow, cleanup = (StagingRegistryCoordinator(store, _PACKAGES) for _ in range(2))
        with workflow.protect_workflow(_EDGE, deferred=True) as protected:
            self.assertEqual(store.read(), LockSnapshot(0, RegistryLock()))
            self.assertTrue(require_protected_reference_lock())
            self.assertFalse(require_protected_reference_lock())
            self.assertEqual(store.read().lock.operation, "protected-change")
            self.assertIsNotNone(protected.publication_lease(_EDGE))
            with self.assertRaisesRegex(RegistryCoordinationError, "^RETENTION_LOCK_SCOPE_INVALID$"):
                protected.publication_lease(_FIXTURE)
            for package in _PACKAGES:
                with self.assertRaisesRegex(RegistryCoordinationError, "^RETENTION_LOCK_BUSY$"):
                    with cleanup.acquire("cleanup", package):
                        self.fail("cleanup acquired during a protected change")
        self.assertEqual(store.read().lock, RegistryLock())
        self.assertFalse(require_protected_reference_lock())

    def test_uncertain_provider_change_keeps_the_lock_after_the_error_is_reported(self):
        """Keep the lease when a workflow catches a timeout from a submitted write."""

        store = _MemoryStore()
        coordinator = StagingRegistryCoordinator(store, _PACKAGES)
        with coordinator.protect_workflow(_FIXTURE, deferred=False):
            with self.assertRaises(TimeoutExpired):
                with protected_reference_effect():
                    raise TimeoutExpired("provider", 10)
        self.assertEqual(store.read().lock.operation, "protected-change")
        self.assertEqual(store.read().lock.package, _FIXTURE)

    def test_reference_changing_cli_workflows_block_during_pending_restoration(self):
        """Check command enrollment without invoking any mutation handler."""

        store = _MemoryStore()
        cleanup, writer = (StagingRegistryCoordinator(store, _PACKAGES) for _ in range(2))
        with cleanup.acquire("cleanup", _EDGE) as lease:
            lease.arm_restoration()
        handlers = Mock()
        factories = {
            "application_handoff_factory": handlers.factory,
            "destruction_factory": handlers.factory,
            "fixture_factory": handlers.factory,
            "fixture_qualification_factory": handlers.factory,
            "integration_factory": handlers.factory,
            "project_factory": handlers.factory,
            "qualification_factory": handlers.factory,
        }

        def protect(_root, _state, package, deferred):
            return writer.protect_workflow(_EDGE if package == "shared-edge" else _FIXTURE, deferred=deferred)

        for operation in (
            "application-handoff", "destroy", "detach", "fixture-deploy", "fixture-destroy",
            "fixture-qualify", "platform-connect-project", "qualify", "register", "retire",
        ):
            with self.subTest(operation=operation), redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
                self.assertEqual(main([
                    operation, "--environment", "staging", "--application-id", "fixture-public",
                    "--owner-member-reference", "reviewed-owner",
                ], reference_workflow=protect, **factories), 2)
                self.assertEqual(json.loads(output.getvalue())["blockers"], ["RETENTION_LOCK_RESTORATION_PENDING"])
        self.assertEqual(handlers.factory.return_value.mock_calls, [])

        with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            self.assertEqual(main(
                ["image-retention", "--environment", "staging"],
                retention_review=lambda *_: {"shared-edge": RetentionPreview(_EDGE), "fixture": RetentionPreview(_FIXTURE)},
                reference_workflow=protect,
            ), 0)
        self.assertEqual(json.loads(output.getvalue())["outcome"], "previewed")
        self.assertTrue(store.read().lock.restore_immutability)

    def test_qualification_holds_lock_until_its_evidence_pointer_is_written(self):
        """Close the workflow lease after both qualification and its CLI evidence writes."""

        from contracts.lifecycle import lifecycle_digest

        store = _MemoryStore()
        writer = StagingRegistryCoordinator(store, _PACKAGES)
        evidence = json.loads(Path(
            "contracts/lifecycle/test-vectors/valid/qualification-evidence.staging.synthetic.v1.json",
        ).read_bytes())
        digest = lifecycle_digest(evidence, "qualification-evidence")

        def guarded_qualification(environment):
            self.assertEqual(environment, "staging")
            self.assertEqual(store.read().lock.operation, "protected-change")
            return Mock(outcome="qualified", evidence=evidence, evidence_digest=digest, blockers=())

        def guarded_write(*args, **kwargs):
            self.assertEqual(store.read().lock.operation, "protected-change")

        qualification = Mock(qualify_current=guarded_qualification)
        with (
            patch("infrastructure.operator.cli.LocalFilesystem.write_state", side_effect=guarded_write) as write,
            redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()),
        ):
            code = main(
                ["qualify", "--environment", "staging", "--owner-member-reference", "reviewed-owner"],
                qualification_factory=lambda *_: qualification,
                reference_workflow=lambda *_, **__: writer.protect_workflow(_EDGE, deferred=False),
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["evidence_digest"], digest)
        self.assertEqual(write.call_count, 2)
        self.assertEqual(store.read().lock, RegistryLock())
    def test_abandoned_cleanup_recovers_only_the_original_settings_in_either_registry(self):
        """Require generation-bound approval and verify restored immutable tags in either repository."""

        for package in _PACKAGES:
            with self.subTest(package=package):
                store = _MemoryStore()
                cleanup, later = (StagingRegistryCoordinator(store, _PACKAGES) for _ in range(2))
                settings = _Settings()
                with cleanup.acquire("cleanup", package) as lease:
                    lease.arm_restoration()
                    settings.immutable[package] = False

                before = store.read()
                with self.assertRaisesRegex(RegistryCoordinationError, "^RETENTION_LOCK_RESTORATION_PENDING$"):
                    with later.acquire("publish", _EDGE):
                        self.fail("publisher bypassed a recovery obligation")
                terminal = Mock()
                terminal.confirm_exact.return_value = False
                self.assertEqual(later.recover(terminal, settings).outcome, "declined")
                self.assertEqual(store.read(), before)
                self.assertEqual(settings.events, [])
                terminal.confirm_exact.return_value = True
                settings.lose_response = True
                self.assertEqual(later.recover(terminal, settings), RegistryRecoveryResult("recovered", package, immutable_tags=True))
                approval = f"recover staging registry lock {before.generation}"
                terminal.confirm_exact.assert_called_with("", approval)
                self.assertTrue(terminal.write.call_args.args[0].endswith(f'\n\nType "{approval}"'))
                self.assertEqual(settings.events, [("read", package), ("enable", package), ("read", package)])
                self.assertEqual(store.read().lock, RegistryLock())
                self.assertTrue(all(settings.immutable.values()))

    def test_failed_restore_preserves_lock_and_a_changed_approval_never_writes_settings(self):
        store = _MemoryStore()
        coordinator = StagingRegistryCoordinator(store, _PACKAGES)
        settings = _Settings()
        with coordinator.acquire("cleanup", _EDGE) as lease:
            lease.arm_restoration()
            settings.immutable[_EDGE] = False

        def change_record(_prompt, _expected):
            current = store.read()
            store.replace(current.generation, replace(current.lock, owner="b" * 32))
            return True

        terminal = Mock()
        terminal.confirm_exact.side_effect = change_record
        self.assertEqual(coordinator.recover(terminal, settings).blocker, "RETENTION_LOCK_CHANGED")
        self.assertEqual(settings.events, [])
        settings.restore_fails = True
        terminal.confirm_exact.side_effect = None
        terminal.confirm_exact.return_value = True
        result = coordinator.recover(terminal, settings)
        self.assertEqual(result.blocker, "RETENTION_LOCK_RESTORATION_UNVERIFIED")
        self.assertTrue(store.read().lock.restore_immutability)

    def test_unsettled_publication_can_be_recovered_without_changing_registry_settings(self):
        store = _MemoryStore()
        coordinator = StagingRegistryCoordinator(store, _PACKAGES)
        with self.assertRaises(KeyboardInterrupt):
            with coordinator.acquire("publish", _FIXTURE) as lease:
                lease.keep_on_failure()
                raise KeyboardInterrupt

        self.assertEqual(store.read().lock.operation, "publish")
        settings = _Settings()
        terminal = Mock()
        terminal.confirm_exact.return_value = True
        self.assertEqual(coordinator.recover(terminal, settings), RegistryRecoveryResult("recovered", _FIXTURE))
        self.assertEqual(settings.events, [])
        self.assertEqual(store.read().lock, RegistryLock())

    def test_coordinated_cleanup_arms_before_a_toggle_and_refuses_stale_owners(self):
        store = _MemoryStore()
        coordinator = StagingRegistryCoordinator(store, _PACKAGES)
        operations = Mock()
        operations.read_immutability.return_value = True
        batch = CleanupBatch(_FIXTURE, True, (CleanupTarget(f"sha256:{'b' * 64}", ()),))

        @contextmanager
        def open_operations(approved):
            self.assertEqual(approved, batch)
            yield operations

        backend = CoordinatedCleanupBackend(coordinator, open_operations)
        with backend.acquire(batch) as session:
            with self.assertRaisesRegex(RuntimeError, "^RETENTION_LOCK_RECOVERY_STATE_INVALID$"):
                session.set_immutability(False)
            session.arm_restoration()
            self.assertTrue(store.read().lock.restore_immutability)
            session.set_immutability(False)
            pending = store.read()
            store.replace(pending.generation, replace(pending.lock, owner="a" * 32))
            with self.assertRaisesRegex(RuntimeError, "^RETENTION_LOCK_OWNERSHIP_LOST$"):
                session.set_immutability(True)
        operations.set_immutability.assert_called_once_with(False)
        operations.delete_version.assert_not_called()
        self.assertTrue(store.read().lock.restore_immutability)

        idle_store = _MemoryStore()
        backend = CoordinatedCleanupBackend(StagingRegistryCoordinator(idle_store, _PACKAGES), open_operations)
        operations.read_immutability.return_value = False
        with backend.acquire(batch) as session:
            with self.assertRaisesRegex(RuntimeError, "^RETENTION_LOCK_RECOVERY_STATE_INVALID$"):
                session.arm_restoration()
        self.assertEqual(idle_store.read().lock, RegistryLock())

    def test_recovery_cli_runs_separately_and_production_blocks_before_authentication(self):
        review = Mock(side_effect=AssertionError("recovery ran the preview"))
        recover = Mock(return_value=RegistryRecoveryResult("recovered", _EDGE, immutable_tags=True))
        with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            code = main(
                ["image-retention-recover", "--environment", "staging"],
                retention_recovery=recover, retention_review=review,
            )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output.getvalue())["final_immutable_tags"])
        self.assertNotIn("source authority:", errors.getvalue())
        review.assert_not_called()
        with patch("infrastructure.operator.local._verified_staging_image_session") as verify:
            result = recover_local_image_retention(Path.cwd(), Path("unused"), "production")
        self.assertEqual(result.blocker, "RETENTION_ENVIRONMENT_UNSUPPORTED")
        verify.assert_not_called()


class RegistryCoordinationProviderTest(unittest.TestCase):
    """Verify exact provider reads, generation preconditions, and settings-only writes."""

    def test_enabled_native_cleanup_blocks_a_fixture_tag_setting_change(self):
        """Protect fixture images from automatic cleanup during the tag-setting window."""

        labels = {"environment": "qualification", "state_owner": "application"}
        methods = []

        def respond(request):
            methods.append(request.method)
            return httpx.Response(200, json={
                "name": request.url.path.removeprefix("/v1/"), "format": "DOCKER", "labels": labels,
                "mode": "STANDARD_REPOSITORY", "dockerConfig": {"immutableTags": True},
                "cleanupPolicies": {"unexpected": {"action": "DELETE"}}, "cleanupPolicyDryRun": False,
                "updateTime": "2026-12-25T00:00:00Z",
            })

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaisesRegex(RuntimeError, "^RETENTION_REGISTRY_POLICY_MISMATCH$"):
                restore_registry_tag_immutability(
                    client, _FIXTURE, "123456789", labels, require_cleanup_dry_run=False,
                )
        self.assertEqual(methods, ["GET"])

    def test_delete_waits_for_scoped_operation_and_verifies_version_and_tags(self):
        """Use exact mocked API paths and require approved tags before submitting a delete."""

        digest = f"sha256:{'d' * 64}"
        tag = f"source-{'a' * 40}"
        repository = "projects/comfforts-platform-non-prod/locations/us-west1/repositories/app-platform-images"
        package = f"{repository}/packages/shared-edge"
        version = f"{package}/versions/{digest}"
        operation = "projects/455651441682/locations/us-west1/operations/reviewed-delete"
        events = []

        def respond(request):
            path = request.url.path.removeprefix("/v1/")
            events.append((request.method, path))
            if request.method == "DELETE":
                self.assertEqual(path, version)
                self.assertEqual(dict(request.url.params), {"force": "true"})
                return httpx.Response(200, json={"name": operation})
            if path == f"{package}/tags":
                return httpx.Response(200, json={"tags": [{"name": f"{package}/tags/{tag}", "version": version}]})
            if path == operation:
                return httpx.Response(200, json={"name": operation, "done": True})
            self.assertIn(path, {version, f"{package}/tags/{tag}"})
            return httpx.Response(404)

        with (
            httpx.Client(transport=httpx.MockTransport(respond)) as client,
            patch("infrastructure.operator.artifact_registry.time.sleep"),
        ):
            with self.assertRaisesRegex(RuntimeError, "^RETENTION_REGISTRY_DELETE_TAGS_CHANGED$"):
                delete_registry_version(client, _EDGE, _PROJECT_NUMBER, digest, ())
            self.assertEqual(events, [("GET", f"{package}/tags")])
            events.clear()
            delete_registry_version(client, _EDGE, _PROJECT_NUMBER, digest, (tag,))
            self.assertFalse(registry_version_exists(client, _EDGE, _PROJECT_NUMBER, digest, (tag,)))
        self.assertEqual(events, [
            ("GET", f"{package}/tags"), ("DELETE", version), ("GET", operation),
            ("GET", version), ("GET", f"{package}/tags/{tag}"),
        ])

    def test_lock_uses_verified_backend_and_conditional_live_generations(self):
        generation = 0
        document = None
        posts = []

        def respond(request):
            nonlocal generation, document
            parts = request.url.path.split("/")
            self.assertIn(_BUCKET, parts)
            if parts[-1] == _BUCKET:
                return httpx.Response(200, json={
                    "name": _BUCKET, "projectNumber": _PROJECT_NUMBER, "location": "US-WEST1",
                    "labels": {"environment": "staging", "managed_by": "terraform", "state_owner": "platform"},
                    "iamConfiguration": {
                        "uniformBucketLevelAccess": {"enabled": True}, "publicAccessPrevention": "enforced",
                    },
                })
            if request.method == "POST":
                self.assertEqual(request.url.params["name"], _OBJECT)
                self.assertEqual(request.url.params["uploadType"], "media")
                expected = int(request.url.params["ifGenerationMatch"])
                if expected != generation:
                    return httpx.Response(412)
                posts.append(expected)
                document = json.loads(request.content)
                generation += 1
            elif generation == 0:
                return httpx.Response(404)
            if request.url.params.get("alt") == "media":
                self.assertEqual(request.url.params["ifGenerationMatch"], str(generation))
                return httpx.Response(200, json=document)
            return httpx.Response(200, json={"bucket": _BUCKET, "name": _OBJECT, "generation": str(generation)})

        transport = httpx.MockTransport(respond)
        store = GcsRegistryLockStore(lambda: httpx.Client(transport=transport), _BUCKET, _PROJECT_NUMBER, "us-west1")
        self.assertEqual(store.read(), LockSnapshot(0, RegistryLock()))
        coordinator = StagingRegistryCoordinator(store, _PACKAGES)
        with coordinator.acquire("publish", _EDGE) as lease:
            lease.require_owner()
            with self.assertRaisesRegex(RegistryCoordinationError, "^RETENTION_LOCK_CHANGED$"):
                store.replace(0, RegistryLock())
        self.assertEqual(store.read().lock, RegistryLock())
        self.assertEqual(posts, [0, 1])

    def test_settings_writer_can_only_restore_immutable_tags(self):
        package = _EDGE
        labels = {"environment": "staging", "managed_by": "terraform", "state_owner": "platform"}
        repository = "projects/comfforts-platform-non-prod/locations/us-west1/repositories/app-platform-images"
        seen = []

        def respond(request):
            seen.append(request.method)
            self.assertEqual(request.url.path, f"/v1/{repository}")
            if request.method == "PATCH":
                self.assertEqual(dict(request.url.params), {"updateMask": "dockerConfig.immutableTags"})
                self.assertEqual(json.loads(request.content), {"name": repository, "dockerConfig": {"immutableTags": True}})
                return httpx.Response(200, json={})
            return httpx.Response(200, json={
                "name": repository, "format": "DOCKER", "mode": "STANDARD_REPOSITORY", "labels": labels,
                "cleanupPolicyDryRun": True, "updateTime": "2026-12-25T00:00:00Z",
            })

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertFalse(read_registry_tag_immutability(client, package, _PROJECT_NUMBER, labels, require_cleanup_dry_run=True))
            restore_registry_tag_immutability(client, package, _PROJECT_NUMBER, labels, require_cleanup_dry_run=True)
        self.assertEqual(seen, ["GET", "GET", "PATCH"])

    def test_first_publication_can_verify_empty_immutable_inventory(self):
        """Use a complete empty read for first publish and keep strict preview behavior."""

        labels = {"environment": "staging"}

        def respond(request):
            if request.url.path.endswith("/dockerImages"):
                return httpx.Response(200, json={})
            self.assertTrue(request.url.path.endswith("/repositories/app-platform-images"))
            return httpx.Response(200, json={
                "name": request.url.path.removeprefix("/v1/"), "labels": labels, "format": "DOCKER",
                "mode": "STANDARD_REPOSITORY", "dockerConfig": {"immutableTags": True},
                "cleanupPolicyDryRun": True, "updateTime": "2026-12-25T00:00:00Z",
            })

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            inventory = read_artifact_registry_inventory(
                client, package=_EDGE, project_number=_PROJECT_NUMBER, labels=labels,
                require_cleanup_dry_run=True, allow_empty=True,
            )
            self.assertEqual(inventory.images, ())
            with self.assertRaisesRegex(RuntimeError, "^RETENTION_REGISTRY_PACKAGE_MISSING$"):
                read_artifact_registry_inventory(
                    client, package=_EDGE, project_number=_PROJECT_NUMBER, labels=labels, require_cleanup_dry_run=True,
                )
