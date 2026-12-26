"""Exercise fixture retention against private source, rollback, and qualification records."""

from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from contracts.lifecycle import canonical_lifecycle_bytes, lifecycle_digest
from infrastructure.operator._interfaces import OperatorInterrupted
from infrastructure.operator.artifact_registry import ArtifactRegistryInventory
from infrastructure.operator.artifact_retention import ImageCleanupResult, ProtectionReason, RegistryImage, RetentionRequest
from infrastructure.operator.cloud_run_retention import RetentionRevision, RetentionService, RetentionTraffic
from infrastructure.operator.deployment_provider import FixtureRuntimeReadback
from infrastructure.operator.deployment_image_bindings import read_fixture_image_bindings
from infrastructure.operator.fixture_binding_backfill import record_fixture_backfill
from infrastructure.operator.fixture_lifecycle import (
    FixtureApplicationDeployRequest,
    FixtureCommandError,
    FixtureImageReadback,
    fixture_runtime_targets,
)
from infrastructure.operator.fixture_qualification import FixtureQualificationTarget
from infrastructure.operator.local import LocalFilesystem
from infrastructure.operator.local_application_handoff import LocalApplicationHandoffStore
from infrastructure.operator.local_artifact_retention import LocalRetentionReview, RetentionReviewItem
from infrastructure.operator.local_fixture_qualification import LocalFixtureQualificationEvidence
from infrastructure.operator.local_fixture_lifecycle import LocalFixtureLifecycleCommands
from infrastructure.operator.local_fixture_retention import LocalFixtureArtifactRetention
from infrastructure.operator.local_generation import LocalRegistrationGenerationControl
from infrastructure.operator.local_handoffs import ApplicationHandoffRecord, LocalApplicationHandoffs
from tests.test_fixture_retention_readback import _CONNECTION, _PACKAGE, _PROJECT
from tests.test_local_generation_control import FakeProvider, proposal


_TARGETS = fixture_runtime_targets()
_APPLICATIONS = tuple(dict.fromkeys(target.application_id for target in _TARGETS))
_NEW = 12
_MULTI = "fixture-multi-attachment"


def _digest(number: int) -> str:
    """Return an exact synthetic digest for one test fact."""

    return f"sha256:{number:064x}"


def _source(number: int) -> str:
    """Return an exact synthetic fixture source revision."""

    return f"{number:040x}"


def _reference(service: str) -> str:
    """Build a fixture-owned Cloud Run target reference for private fixtures."""

    return f"urn:comfforts:app-platform:gcp:cloud-run:{_CONNECTION.project_number}:{_CONNECTION.region}:{service}"


class _Connections:
    """Return one closed fixture project connection."""

    def read_connection(self, environment: str, project_id: str):
        """Read the exact selected private connection through a fake."""

        if (environment, project_id) != (_CONNECTION.environment, _PROJECT):
            raise ValueError("unexpected fixture project connection")
        return _CONNECTION


class _Provider:
    """Serve complete inventory and runtime facts or an intentionally changed read."""

    fixture_image_package = _PACKAGE

    def __init__(self) -> None:
        self.images = tuple(
            RegistryImage(_PACKAGE, _digest(n), n, True, (f"source-{_source(n)}",))
            for n in range(1, _NEW + 1)
        )
        self.runtime = tuple(FixtureRuntimeReadback(target, None) for target in _TARGETS)
        self.inventory_reads = 0
        self.change_inventory = False

    def read_fixture_registry(self, connection):
        """Return the exact package, optionally changing its second inventory observation."""

        assert connection == _CONNECTION
        self.inventory_reads += 1
        images = self.images[:-1] if self.change_inventory and self.inventory_reads > 1 else self.images
        return ArtifactRegistryInventory(_PACKAGE, images, True)

    def read_fixture_runtime(self, connection):
        """Return every fixture attachment, including explicit absences."""

        assert connection == _CONNECTION
        return self.runtime


class _Terminal:
    """Capture the acknowledgement without allowing any provider action."""

    def __init__(self) -> None:
        self.messages = []
        self.prompts = []

    def write(self, message: str) -> None:
        """Capture preview output without writing to stdout."""

        self.messages.append(message)

    def confirm(self, prompt: str) -> bool:
        """Skip the optional preview by default."""

        self.prompts.append(prompt)
        return False


class _State:
    """Compose the production retention coordinator with real private readers and fake cloud."""

    def __init__(self, directory: str, *, use_deployment_bindings: bool = False, cleanup=None) -> None:
        """Build fixture test state with an optional production history reader."""

        self.filesystem = LocalFilesystem(Path.cwd(), Path(directory))
        self.provider = _Provider()
        self.terminal = _Terminal()
        self.generations_provider = FakeProvider()
        self.generations = LocalRegistrationGenerationControl(self.filesystem, self.generations_provider)
        self.handoffs = LocalApplicationHandoffs(self.filesystem)
        self.store = LocalApplicationHandoffStore(self.filesystem)
        self.review = LocalFixtureArtifactRetention(
            _PROJECT, self.provider, _Connections(), self.generations, self.generations_provider,
            self.handoffs, self.store, self.filesystem, self.terminal,
            read_image_bindings=self.read_bindings if use_deployment_bindings else None,
            cleanup=cleanup,
        )

    def read_bindings(self):
        """Read fixture publications from the same evidence used by guarded publication."""

        return read_fixture_image_bindings(self.filesystem, _PACKAGE)

    def publish_generation(self, number: int, active: tuple[str, ...]) -> None:
        """Publish and close a generation with exactly the fixture references listed."""

        previous = proposal(number - 1).generation_digest if number > 1 else None
        value = proposal(number, previous=previous)
        registrations = [
            {"application_id": app, "lifecycle": "active", "attachments": [
                {"attachment_id": target.attachment_id, "resource_reference": _reference(target.service_name)}
                for target in _TARGETS if target.application_id == app
            ]}
            for app in active
        ]
        value = replace(value, registration_set={**value.registration_set, "registrations": registrations})
        publication = self.generations.publish(value)
        self.generations.activate("staging", publication.publication_reference, value.generation_digest)
        self.generations_provider.active_binding = self.generations_provider.bindings[f"app-platform-edge-g{number}"]

    def handoff(self, application: str, number: int, generation: int, attachment_revision: int = 1):
        """Record the exact scalar source and bundle digests qualification consumes."""

        value = ApplicationHandoffRecord(
            "staging", application, _source(number), _digest(100 + number), _digest(200 + number),
            attachment_revision, generation, proposal(generation).generation_digest,
        )
        self.handoffs.record(value)
        return value

    def deployment(self, application: str, number: int) -> None:
        """Write a canonical request for the complete closed fixture attachment set."""

        targets = [target for target in _TARGETS if target.application_id == application]
        document = {
            "contract_version": 1,
            "document_kind": "application-handoff-request",
            "environment": "staging",
            "application_id": application,
            "application_source_revision": _source(number),
            "attachment_revision": 1,
            "catalogue_visibility": "listed",
            "catalogue_title": "Synthetic fixture",
            "catalogue_summary": "Synthetic fixture for retention verification",
            "root_attachment": {
                "attachment_id": targets[0].attachment_id,
                "resource_reference": _reference(targets[0].service_name),
                "mount_path": "/",
                "forwarding_mode": "strip_application_prefix",
            },
        }
        if len(targets) > 1:
            document["additional_attachments"] = [{
                "attachment_id": "api", "resource_reference": _reference(targets[1].service_name),
                "mount_path": "/api", "forwarding_mode": "strip_attachment_mount",
            }]
        self.store.publish_request(document)

    def run_all(self) -> None:
        """Give each of the five attachments a serving image and one tagged revision."""

        runtime = []
        for number, target in enumerate(_TARGETS, 1):
            tagged = f"{target.service_name}-tagged"
            serving = f"{target.service_name}-serving"
            service = RetentionService(
                target.service_name, "1", (RetentionTraffic(serving, 100), RetentionTraffic(tagged, 0, "review")),
                serving, serving,
            )
            revisions = (RetentionRevision(serving, serving, _digest(number), _digest(number)),
                         RetentionRevision(tagged, tagged, _digest(10), _digest(10)))
            runtime.append(FixtureRuntimeReadback(target, service, revisions))
        self.provider.runtime = tuple(runtime)

    def platform_qualification(self, authority: str, handoffs: tuple[ApplicationHandoffRecord, ...]) -> str:
        """Publish canonical accepted or candidate platform fixture evidence."""

        vector = Path("contracts/lifecycle/test-vectors/valid/qualification-evidence.staging.synthetic.v1.json")
        value = json.loads(vector.read_bytes())
        value["source_authority"] = authority
        value["registration_generation_digest"] = proposal(2).generation_digest
        value["fixture_revisions"] = [asdict(handoff.fixture_revision) for handoff in handoffs]
        digest = lifecycle_digest(value, "qualification-evidence")
        root = "environments/staging/qualification" + ("/candidates" if authority == "candidate" else "")
        self.filesystem.write_state(
            f"{root}/evidence/{digest[7:]}.v1.json", canonical_lifecycle_bytes(value, "qualification-evidence"),
            replace=False,
        )
        outcome = "candidate-qualified" if authority == "candidate" else "qualified"
        self.filesystem.write_state(f"{root}/current-evidence.v1.json", json.dumps({
            "evidence_digest": digest, "outcome": outcome,
        }).encode(), replace=False)
        return digest

    def multi_qualification(self, handoff: ApplicationHandoffRecord, accepted_platform: str) -> None:
        """Publish a passing Candidate result for both closed attachments."""

        targets = sorted(
            FixtureQualificationTarget(target.attachment_id, "/api" if target.attachment_id == "api" else "/",
                                       _reference(target.service_name), "")
            for target in _TARGETS if target.application_id == _MULTI
        )
        value = {
            "application_id": _MULTI,
            "attachment_bundle_digest": handoff.attachment_bundle_digest,
            "document_kind": "fixture-qualification-result",
            "environment": "staging",
            "fixture_source_revision": handoff.application_source_revision,
            "format_version": 1,
            "integration_bundle_digest": handoff.integration_bundle_digest,
            "platform_qualification_digest": accepted_platform,
            "registration_generation": handoff.registration_generation,
            "registration_generation_digest": handoff.registration_generation_digest,
            "source_authority": "candidate",
            "targets": [{
                "attachment_id": target.attachment_id, "mount_path": target.mount_path,
                "target_reference_digest": target.resource_reference_digest,
            } for target in targets],
            "verdict": "qualified",
        }
        payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        digest = "sha256:" + hashlib.sha256(payload).hexdigest()
        LocalFixtureQualificationEvidence(self.filesystem).publish(value, digest)


def _request(generation: int = 2) -> FixtureApplicationDeployRequest:
    """Bind the selected fixture and candidate image to its verified staging connection."""

    return FixtureApplicationDeployRequest(
        "staging", "fixture-public", "public", "listed", _source(_NEW),
        FixtureImageReadback(f"{_PACKAGE}@{_digest(_NEW)}", _source(_NEW)),
        {
            "application_project": {"project_id": _CONNECTION.project_id, "project_number": _CONNECTION.project_number},
            "network": {key: getattr(_CONNECTION, key) for key in (
                "host_project_id", "host_project_number", "region", "network_reference", "subnetwork_reference", "egress_mode",
            )},
            "generation": generation,
            "platform_source_revision": "a" * 40,
        },
        source_authority="candidate",
    )


class LocalFixtureArtifactRetentionTests(unittest.TestCase):
    def test_backfill_reuses_preparation_and_retains_verified_publication(self) -> None:
        """Replay the reviewed bindings without relying on an image or build still being live."""

        with TemporaryDirectory() as directory:
            state = _State(directory, use_deployment_bindings=True)
            preparation = {
                "format_version": 1, "application_id": "fixture-public", "environment": "staging",
                "source_authority": "candidate", "fixture_source_revision": _source(1),
                "image_reference": f"{_PACKAGE}@{_digest(1)}",
            }
            digest = hashlib.sha256(json.dumps(preparation, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            preparation["preparation_digest"] = f"sha256:{digest}"
            path = f"environments/staging/fixtures/fixture-public/preparations/{digest}/preparation.v1.json"
            state.filesystem.write_state(
                path, json.dumps(preparation, sort_keys=True, separators=(",", ":")).encode() + b"\n", replace=False,
            )
            rows = [
                {"build_id": "11111111-1111-1111-1111-111111111111", "preparation": path},
                {"build_id": "22222222-2222-2222-2222-222222222222",
                 "source_revision": _source(2), "image_digest": _digest(2)},
            ]
            builds = []
            for number, row in enumerate(rows, 1):
                tag = f"{_PACKAGE}:source-{_source(number)}"
                root = f"projects/{_PROJECT}/locations/us-west1/repositories/app-platform-images/packages/fixture"
                builds.append({
                    "id": row["build_id"], "status": "SUCCESS",
                    "substitutions": {"_IMAGE": tag, "_SOURCE_REVISION": _source(number)},
                    "results": {"images": [
                        {"name": tag, "digest": _digest(number),
                         "artifactRegistryPackage": f"{root}/versions/{_digest(number)}"},
                    ]},
                })
            lease = Mock(package=_PACKAGE)
            inventory = state.provider.read_fixture_registry(_CONNECTION)
            conflict = {**builds[1], "id": "33333333-3333-3333-3333-333333333333"}
            output = builds[1]["results"]["images"][0]
            conflict["results"] = {"images": [{**output, "digest": _digest(3)}]}
            with self.assertRaisesRegex(ValueError, "^RETENTION_FIXTURE_BACKFILL_INVALID$"):
                record_fixture_backfill(
                    state.filesystem, inventory, _PROJECT, rows, builds + [conflict],
                    state.read_bindings().verify_publication, lease,
                )
            state.read_bindings().verify_publication(_source(1), None)
            args = (state.filesystem, inventory, _PROJECT, rows, builds)
            saved = record_fixture_backfill(*args, state.read_bindings().verify_publication, lease)
            self.assertEqual(saved, record_fixture_backfill(*args, state.read_bindings().verify_publication, lease))
            bindings = state.read_bindings()
            for number in (1, 2):
                bindings.verify_publication(_source(number), f"{_PACKAGE}@{_digest(number)}")
                with self.assertRaisesRegex(ValueError, "^IMAGE_SOURCE_BINDING_TAG_MISSING$"):
                    bindings.verify_publication(_source(number), None)
            state.publish_generation(1, ())
            preview = state.review.preview_package("staging")
            self.assertEqual([r.image.digest for r in preview.proposed_removals], [_digest(1), _digest(2)])

    """Verify suite safety, historical digests, and the standalone private review output."""

    def test_runtime_recovery_and_source_qualified_pins_are_kept_across_the_suite(self) -> None:
        """Protect retained handoffs independently of the chosen fixture and its live images."""

        with TemporaryDirectory() as directory:
            state = _State(directory)
            state.publish_generation(1, _APPLICATIONS)
            state.publish_generation(2, _APPLICATIONS)
            for application in _APPLICATIONS:
                state.handoff(application, 6, 1)
            accepted = tuple(state.handoff(application, 7, 2) for application in _APPLICATIONS[:3])
            multi_candidate = state.handoff(_MULTI, 8, 2)
            state.handoff(_MULTI, 7, 2, attachment_revision=2)
            accepted_digest = state.platform_qualification("accepted", accepted)
            state.multi_qualification(multi_candidate, accepted_digest)
            state.deployment(_MULTI, 9)
            state.run_all()

            preview = state.review.preview(_request())
            self.assertIsNone(preview.blocker)
            protected = {row.image.digest: row.reasons for row in preview.protected_versions}
            self.assertIn(ProtectionReason.REVIEWED_ROLLBACK, protected[_digest(6)])
            self.assertIn(ProtectionReason.RECOVERY, protected[_digest(7)])
            self.assertIn(ProtectionReason.CANDIDATE, protected[_digest(8)])
            self.assertIn(ProtectionReason.RETAINED_FIXTURE_SOURCE, protected[_digest(9)])
            self.assertIn(ProtectionReason.ACTIVE_TRAFFIC, protected[_digest(5)])
            self.assertIn(ProtectionReason.TAGGED_REVISION, protected[_digest(10)])
            self.assertEqual([row.image.digest for row in preview.proposed_removals], [_digest(11)])

            standalone = state.review.preview_package("staging")
            self.assertIsNone(standalone.blocker)
            self.assertEqual(
                tuple(row for row in preview.protected_versions if row.image.digest != _digest(_NEW)),
                standalone.protected_versions,
            )
            LocalRetentionReview(state.filesystem, state.terminal).review_batch(
                RetentionRequest("staging"), (RetentionReviewItem(standalone, "Fixture suite", "fixture/package"),),
            )
            record = next(Path(directory).glob("environments/staging/retention-previews/fixture/package/*.json"))
            self.assertIsNone(json.loads(record.read_bytes())["image_digest"])
            output = state.terminal.messages[0]
            self.assertEqual(output.count(_PACKAGE), 1)
            self.assertIn(
                "Proposed removal (blocked by immutable tags)\n"
                f"fixture@{_digest(12)} · 1970-01-01T00:00:00.000000012Z · source-{_source(12)}\n"
                f"fixture@{_digest(11)} · 1970-01-01T00:00:00.000000011Z · source-{_source(11)}",
                output,
            )

            state.provider.images = tuple(image for image in state.provider.images if image.digest != _digest(6))
            blocked = state.review.preview_package("staging")
            self.assertEqual(blocked.blocker, "RETENTION_FIXTURE_SOURCE_TAG_MISSING")
            self.assertEqual(blocked.proposed_removals, ())

    def test_first_deployment_reviews_the_inventory_and_saves_a_private_skip(self) -> None:
        """Allow corroborated first-deployment absence and keep the evidence outside handoffs."""

        with TemporaryDirectory() as directory:
            state = _State(directory)
            state.publish_generation(1, ())
            request = _request(1)
            state.review.review(request, _digest(99))
            root = Path(directory) / "environments/staging/retention-previews/fixture/fixture-public"
            files = tuple(root.glob("*.json"))
            self.assertEqual(len(files), 1)
            recorded = json.loads(files[0].read_bytes())
            self.assertEqual(recorded["source_authority"], "candidate")
            self.assertEqual(recorded["application_id"], "fixture-public")
            self.assertEqual(recorded["source_revision"], request.source_revision)
            self.assertEqual(recorded["specification_digest"], _digest(99))
            review = json.loads(next((root / "reviews").glob("*.json")).read_bytes())
            self.assertEqual(review["decision"], "skipped")
            self.assertEqual(state.terminal.prompts, [""])

    def test_fixture_preview_reads_preserved_publication_and_keeps_unbound_images(self) -> None:
        """Use verified fixture publication evidence even without a completed deployment."""

        with TemporaryDirectory() as directory:
            state = _State(directory, use_deployment_bindings=True)
            state.publish_generation(1, ())
            request = replace(
                _request(1), source_revision=_source(1), image=FixtureImageReadback(f"{_PACKAGE}@{_digest(1)}", _source(1)),
            )
            state.review.review(request, _digest(99))
            bindings = state.read_bindings()
            bindings.verify_publication(_source(1), f"{_PACKAGE}@{_digest(1)}")
            with self.assertRaisesRegex(ValueError, "^IMAGE_SOURCE_BINDING_TAG_MISSING$"):
                bindings.verify_publication(_source(1), None)
            preview = state.review.preview_package("staging")
            self.assertEqual([item.image.digest for item in preview.proposed_removals], [_digest(1)])
            self.assertIn((_digest(2), "missing source binding"), [
                (item.image.digest, item.reason) for item in preview.retained_by_source_binding
            ])
            path = next(Path(directory).glob("environments/staging/retention-previews/fixture/fixture-public/*.json"))
            path.write_bytes(path.read_bytes() + b" ")
            self.assertEqual(state.review.preview_package("staging").blocker, "RETENTION_SOURCE_BINDING_HISTORY_INVALID")

    def test_fixture_binding_survives_interruption_before_the_preview(self) -> None:
        """Preserve a verified source even when the deployment cannot review retention."""

        with TemporaryDirectory() as directory:
            state = _State(directory, use_deployment_bindings=True)
            request = _request(1)
            with patch.object(state.review, "preview", side_effect=KeyboardInterrupt):
                with self.assertRaises(OperatorInterrupted):
                    state.review.review(request, _digest(99))
            bindings = state.read_bindings()
            bindings.verify_publication(request.source_revision, request.image.reference)
            with self.assertRaisesRegex(ValueError, "^IMAGE_SOURCE_BINDING_TAG_MISSING$"):
                bindings.verify_publication(request.source_revision, None)

    def test_required_fixture_image_evidence_fails_closed_before_apply(self) -> None:
        """Return a fixture blocker if the existing deployment evidence cannot be saved."""

        with TemporaryDirectory() as directory:
            state = _State(directory)
            state.publish_generation(1, ())
            with patch.object(state.filesystem, "write_state", side_effect=OSError):
                with self.assertRaisesRegex(FixtureCommandError, "^RETENTION_FIXTURE_IMAGE_EVIDENCE_WRITE_FAILED$"):
                    state.review.review(_request(1), _digest(99))

    def test_fixture_cleanup_review_precedes_terraform_and_pending_recovery_stops_it(self) -> None:
        """Persist fixture image evidence before approvals and gate the Terraform stage."""

        for pending in (False, True):
            with self.subTest(pending=pending), TemporaryDirectory() as directory:
                executor = Mock()
                state = _State(directory, cleanup=lambda _: executor)
                state.publish_generation(1, ())
                terraform = Mock()
                terraform.execute.side_effect = FixtureCommandError("TEST_TERRAFORM_REACHED")

                def execute(_request, preview, package, terminal):
                    self.assertIs(terminal, state.terminal)
                    self.assertEqual(package, _PACKAGE)
                    self.assertTrue(preview.proposed_removals)
                    self.assertTrue(tuple(Path(directory).glob("environments/staging/retention-previews/fixture/*/*.json")))
                    terraform.execute.assert_not_called()
                    return ImageCleanupResult("restoration-pending", "RETENTION_CLEANUP_RESTORATION_PENDING") if pending else (
                        ImageCleanupResult("declined")
                    )

                executor.execute.side_effect = execute
                commands = LocalFixtureLifecycleCommands(
                    Mock(), Mock(), terraform, retention_review=state.review.review,
                )
                expected = "RETENTION_CLEANUP_RESTORATION_PENDING" if pending else "TEST_TERRAFORM_REACHED"
                with self.assertRaisesRegex(FixtureCommandError, f"^{expected}$"):
                    commands.deploy_application(_request(1))
                self.assertEqual(terraform.execute.call_count, 0 if pending else 1)

    def test_incomplete_multi_attachment_and_changed_inventory_block_preview(self) -> None:
        """Suppress proposals when the API target is absent or the registry changes."""

        with TemporaryDirectory() as directory:
            state = _State(directory)
            state.publish_generation(1, ())
            state.run_all()
            for application in _APPLICATIONS:
                state.deployment(application, 1)
            state.provider.runtime = (*state.provider.runtime[:-1], FixtureRuntimeReadback(_TARGETS[-1], None))
            blocked = state.review.preview(_request(1))
            self.assertEqual(blocked.blocker, "RETENTION_FIXTURE_RUNTIME_COVERAGE_INCOMPLETE")
            self.assertEqual(blocked.proposed_removals, ())

            state.run_all()
            state.provider.change_inventory = True
            state.provider.inventory_reads = 0
            blocked = state.review.preview(_request(1))
            self.assertEqual(blocked.blocker, "RETENTION_READBACK_CHANGED")
            self.assertEqual(blocked.proposed_removals, ())
