"""Deterministic coverage for Shared Edge runtime protection and the local preview."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import httpx

from contracts.lifecycle import canonical_lifecycle_bytes, lifecycle_digest
from infrastructure.operator.artifact_registry import ArtifactRegistryInventory
from infrastructure.operator.artifact_retention import (
    ImageProtection,
    ProtectionReason,
    RegistryImage,
    RetainedDeploymentImage,
    RetentionDeploymentHistory,
    RetentionPreview,
    RetentionRequest,
    calculate_retention_preview,
)
from infrastructure.operator.cloud_run_retention import (
    RetentionRevision,
    RetentionRuntimeError,
    RetentionService,
    RetentionTraffic,
    read_cloud_run_retention_service,
    retention_revision,
    retention_service,
)
from infrastructure.operator.cli import main
from infrastructure.operator.local import LocalFilesystem, review_local_image_retention
from infrastructure.operator.local_artifact_retention import LocalArtifactRetention, LocalRetentionReview
from infrastructure.operator.local_fixture_retention import LocalFixtureArtifactRetention
from infrastructure.operator.local_generation import ProviderGenerationBinding, RetentionGenerationBindings
from infrastructure.operator.provider_commands import (
    GcloudGenerationProvider,
)


_PACKAGE = "us-west1-docker.pkg.dev/comfforts-platform-non-prod/app-platform-images/shared-edge"
_ENVIRONMENT = "staging"
_SERVICE = "app-platform-edge"
_PROJECT = "comfforts-platform-non-prod"
_NUMBER = "455651441682"


def _digest(number: int) -> str:
    """Create a synthetic canonical digest for a test image."""

    return f"sha256:{number:064x}"


def _source(number: int) -> str:
    """Create a synthetic canonical source revision."""

    return f"{number:040x}"


def _runtime_name(number: int) -> str:
    """Return the name of a test revision on the Shared Edge service."""

    return f"{_SERVICE}-g{number}-runtime"


def _image(number: int, *, children: tuple[int, ...] = ()) -> RegistryImage:
    """Declare one registry image with exact source tag and manifest bindings."""

    return RegistryImage(_PACKAGE, _digest(number), number, True, (f"source-{_source(number)}",),
                         tuple(_digest(child) for child in children))


def _binding(number: int) -> ProviderGenerationBinding:
    """Declare one already corroborated generation and its pinned image."""

    return ProviderGenerationBinding(
        _ENVIRONMENT, _runtime_name(number), _source(number), f"{_PACKAGE}@{_digest(number)}",
        number, _digest(number), _digest(number), "compiled.json", number,
    )


def _request() -> RetentionRequest:
    """Bind the preview to the newly published synthetic Candidate image."""

    return RetentionRequest(_ENVIRONMENT, "candidate", _source(8), _digest(99), f"{_PACKAGE}@{_digest(8)}")


class _Runtime:
    """Deterministic traffic across active, tagged, pending, and rollback revisions."""

    def __init__(self) -> None:
        self.service = RetentionService("service-uid", "1", (
            RetentionTraffic(_runtime_name(1), 60), RetentionTraffic(_runtime_name(2), 40),
            RetentionTraffic(_runtime_name(3), 0, "candidate"),
        ), _runtime_name(2), _runtime_name(5))
        self.revisions = {
            _runtime_name(number): RetentionRevision(_runtime_name(number), str(number), _digest(number), _digest(number))
            for number in range(1, 6)
        }

    def read_retention_service(self, environment):
        """Return observed Cloud Run traffic without a provider call."""

        return self.service

    def read_retention_revision(self, environment, name, package):
        """Return the selected immutable Cloud Run revision."""

        return self.revisions[name]

    def read_active_binding(self, environment):
        """Return the corroborated initial deployment binding."""

        return _binding(1)


class _Terminal:
    """Record review wording and select a deterministic acknowledgement."""

    def __init__(self, acknowledge: bool) -> None:
        self.acknowledge = acknowledge
        self.messages: list[str] = []
        self.prompts: list[str] = []

    def write(self, message: str) -> None:
        """Capture the least-data preview transcript."""

        self.messages.append(message)

    def confirm(self, prompt: str) -> bool:
        """Capture the optional acknowledgement without granting mutation authority."""

        self.prompts.append(prompt)
        return self.acknowledge


class LocalArtifactRetentionTest(unittest.TestCase):
    """Check protection classification, drift refusal, and private review evidence."""

    def _inventory(self) -> ArtifactRegistryInventory:
        """Build inventory with an index and a resolved platform child manifest."""

        images = [_image(number) for number in range(1, 11)]
        images[0] = _image(1, children=(9,))
        return ArtifactRegistryInventory(_PACKAGE, tuple(images), True)

    def _history(self) -> RetentionDeploymentHistory:
        """Return an Accepted recovery image outside current Cloud Run traffic."""

        return RetentionDeploymentHistory(
            RetainedDeploymentImage("accepted", _source(6), f"{_PACKAGE}@{_digest(6)}"), True
        )

    def _checkpoint(
        self, state: str, runtime: _Runtime, terminal: _Terminal, registry=None,
        pending: tuple[ProviderGenerationBinding, ...] = (),
    ) -> LocalArtifactRetention:
        """Build the Shared Edge preview without real provider or credential use."""

        return LocalArtifactRetention(
            _PACKAGE, registry or self._inventory, runtime.read_retention_service, runtime,
            lambda _: RetentionGenerationBindings((_binding(2), _binding(4)), pending),
            LocalFilesystem(Path.cwd(), Path(state)), terminal,
        )

    def test_pins_serving_tagged_pending_reviewed_and_candidate_digests(self) -> None:
        """Treat resolved platform children and their configured multi-arch roots as protected."""

        runtime = _Runtime()
        runtime.revisions[_runtime_name(1)] = replace(runtime.revisions[_runtime_name(1)], resolved_digest=_digest(9))
        runtime.revisions[_runtime_name(7)] = RetentionRevision(_runtime_name(7), "7", _digest(7), _digest(7))
        with TemporaryDirectory() as state:
            preview = self._checkpoint(state, runtime, _Terminal(False), pending=(_binding(7),)).preview(
                _request(), self._history
            )

        self.assertIsNone(preview.blocker)
        protected = {row.image.digest: set(row.reasons) for row in preview.protected_versions}
        self.assertEqual(protected[_digest(1)], {ProtectionReason.ACTIVE_TRAFFIC})
        self.assertEqual(protected[_digest(3)], {ProtectionReason.TAGGED_REVISION})
        self.assertEqual(protected[_digest(4)], {ProtectionReason.REVIEWED_ROLLBACK})
        self.assertEqual(protected[_digest(5)], {ProtectionReason.IN_FLIGHT_DEPLOYMENT})
        self.assertEqual(protected[_digest(6)], {ProtectionReason.RECOVERY})
        self.assertEqual(protected[_digest(7)], {ProtectionReason.IN_FLIGHT_DEPLOYMENT})
        self.assertEqual(protected[_digest(8)], {ProtectionReason.CURRENT_IMAGE})
        self.assertEqual([row.image.digest for row in preview.protected_manifests], [_digest(9)])
        self.assertEqual([row.image.digest for row in preview.proposed_removals], [_digest(10)])
        self.assertEqual(preview.protected_overflow, 3)

    def test_drift_or_unrelated_resolved_digest_blocks_all_proposals(self) -> None:
        """Withhold proposals when a source snapshot or an image resolution disagrees."""

        runtime = _Runtime()
        changed_images = iter((self._inventory(), replace(self._inventory(), images=self._inventory().images[:-1])))
        with TemporaryDirectory() as state:
            changed = self._checkpoint(state, runtime, _Terminal(False), lambda: next(changed_images))
            preview = changed.preview(_request(), self._history)
            self.assertEqual(preview.blocker, "RETENTION_READBACK_CHANGED")
            self.assertEqual(preview.proposed_removals, ())

            runtime.revisions[_runtime_name(1)] = replace(runtime.revisions[_runtime_name(1)], resolved_digest=_digest(10))
            preview = self._checkpoint(state, runtime, _Terminal(False)).preview(_request(), self._history)
            self.assertEqual(preview.blocker, "RETENTION_RUNTIME_DIGEST_MISMATCH")
            self.assertEqual(preview.proposed_removals, ())

    def test_missing_runtime_is_only_usable_for_an_agreed_first_deployment(self) -> None:
        """Require a successful absence read and no contradictory private runtime history."""

        runtime = _Runtime()
        runtime.service = None
        with TemporaryDirectory() as state:
            checkpoint = LocalArtifactRetention(
                _PACKAGE, self._inventory, runtime.read_retention_service, runtime,
                lambda _: RetentionGenerationBindings(),
                LocalFilesystem(Path.cwd(), Path(state)),
                _Terminal(False),
            )
            result = checkpoint.preview(_request(), lambda: RetentionDeploymentHistory(None, False))
            self.assertIsNone(result.blocker)
            self.assertEqual(result.protected_versions[0].image.digest, _digest(8))
            self.assertEqual(checkpoint.preview(_request(), self._history).blocker, "RETENTION_RUNTIME_ABSENCE_UNCORROBORATED")

    def test_candidate_qualification_pins_a_source_independently_of_deployment_history(self) -> None:
        """Match the candidate pointer, evidence digest, and source tag before protecting its image."""

        vector = Path("contracts/lifecycle/test-vectors/valid/qualification-evidence.staging.synthetic.v1.json")
        evidence = json.loads(vector.read_bytes())
        evidence["source_authority"] = "candidate"
        evidence["source_revision"] = _source(7)
        for item in evidence["component_revisions"]:
            if item["name"] == "shared-edge-image":
                item["digest"] = _digest(7)
        digest = lifecycle_digest(evidence, "qualification-evidence")
        root = "environments/staging/qualification/candidates"
        with TemporaryDirectory() as state:
            filesystem = LocalFilesystem(Path.cwd(), Path(state))
            filesystem.write_state(
                f"{root}/evidence/{digest[7:]}.v1.json",
                canonical_lifecycle_bytes(evidence, "qualification-evidence") + b"\n",
                replace=False,
            )
            pointer = f"{root}/current-evidence.v1.json"
            filesystem.write_state(pointer, json.dumps({"evidence_digest": digest, "outcome": "candidate-qualified"}).encode(), replace=False)
            checkpoint = self._checkpoint(state, _Runtime(), _Terminal(False))
            preview = checkpoint.preview(_request(), self._history)
            self.assertIsNone(preview.blocker)
            protected = {row.image.digest: row.reasons for row in preview.protected_versions}
            self.assertEqual(protected[_digest(7)], (ProtectionReason.CANDIDATE,))

            filesystem.write_state(pointer, json.dumps({"evidence_digest": _digest(98), "outcome": "candidate-qualified"}).encode(), replace=True)
            preview = checkpoint.preview(_request(), self._history)
            self.assertEqual(preview.blocker, "RETENTION_QUALIFICATION_READBACK_INVALID")
            self.assertEqual(preview.proposed_removals, ())

    def test_review_writes_only_a_private_acknowledged_skipped_or_blocked_record(self) -> None:
        """Show compact rows with grouped decisions and prompt only for a complete preview."""

        inventory = self._inventory()
        inventory = replace(
            inventory,
            images=tuple(replace(image, tags=()) if image.digest == _digest(7) else image for image in inventory.images),
        )
        for expected in ("acknowledged", "skipped", "blocked"):
            with self.subTest(decision=expected), TemporaryDirectory() as state:
                terminal = _Terminal(expected == "acknowledged")
                runtime = _Runtime()
                if expected == "blocked":
                    runtime.service = None
                self._checkpoint(state, runtime, terminal, registry=lambda: inventory).review(_request(), self._history)
                files = list(Path(state).rglob("*.json"))
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].parent.name, "shared-edge")
                saved = json.loads(files[0].read_bytes())
                self.assertEqual(saved["decision"], expected)
                self.assertEqual(saved["image_digest"], _digest(8))
                self.assertEqual(len(terminal.prompts), int(expected != "blocked"))
                if expected != "blocked":
                    self.assertEqual(terminal.prompts, [""])
                    self.assertIn("[y/N]", terminal.messages[-1])
                    output = terminal.messages[0]
                    self.assertEqual(output.count(_PACKAGE), 1)
                    self.assertIn(
                        f"Keep (recovery)\nshared-edge@{_digest(6)} · 1970-01-01T00:00:00.000000006Z · source-{_source(6)}\n",
                        output,
                    )
                    self.assertIn(
                        "Proposed removal (preview only)\n"
                        f"shared-edge@{_digest(7)} · 1970-01-01T00:00:00.000000007Z · (no tags)\n",
                        output,
                    )
                    self.assertTrue(output.endswith(
                        "Proposed removal (blocked by immutable tags)\n"
                        f"shared-edge@{_digest(10)} · 1970-01-01T00:00:00.000000010Z · source-{_source(10)}"
                    ))
                else:
                    self.assertEqual(saved["proposed"], [])

    def test_standalone_review_uses_history_without_a_publication_for_the_checked_out_source(self) -> None:
        """Show candidates while protecting a different source's unfinished deployment image."""

        history = replace(
            self._history(),
            in_flight_image=RetainedDeploymentImage("accepted", _source(7), f"{_PACKAGE}@{_digest(7)}"),
        )
        with TemporaryDirectory() as state:
            terminal = _Terminal(True)
            request = RetentionRequest(_ENVIRONMENT)
            checkpoint = self._checkpoint(state, _Runtime(), terminal)
            preview = checkpoint.review(request, lambda: history)
            protected = {row.image.digest: row.reasons for row in preview.protected_versions}
            self.assertEqual(protected[_digest(7)], (ProtectionReason.IN_FLIGHT_DEPLOYMENT,))
            self.assertIn(f"shared-edge@{_digest(10)} · ", terminal.messages[0])
            record = json.loads(next(Path(state).rglob("*.json")).read_bytes())
            self.assertIsNone(record["source_authority"])
            self.assertIsNone(record["source_revision"])
            self.assertIsNone(record["specification_digest"])
            self.assertIsNone(record["image_digest"])

    def test_review_lists_later_batches_under_retained(self) -> None:
        """Display and privately record deferred images separately from the removal batch."""

        inventory = self._inventory()
        inventory = replace(inventory, images=(*inventory.images, *(_image(n) for n in range(11, 27))))
        with TemporaryDirectory() as state:
            terminal = _Terminal(False)
            self._checkpoint(state, _Runtime(), terminal, registry=lambda: inventory).review(_request(), self._history)
            output = terminal.messages[0]
            later, proposed = output.split("Retained (later removal batch)\n", 1)[1].split("\n\nProposed removal", 1)
            self.assertLess(later.index(f"shared-edge@{_digest(26)} · "), later.index(f"shared-edge@{_digest(19)} · "))
            self.assertNotIn(f"shared-edge@{_digest(19)} · ", proposed)
            self.assertLess(proposed.index(f"shared-edge@{_digest(18)} · "), proposed.index(f"shared-edge@{_digest(7)} · "))
            evidence = json.loads(next(Path(state).rglob("*.json")).read_bytes())
            self.assertEqual(evidence["retained_for_later"], [_digest(n) for n in range(19, 27)])
            self.assertEqual(len(evidence["proposed"]), 10)

    def test_qualified_release_is_protected_and_labelled(self) -> None:
        """Show the separate release protection on an image outside current runtime."""

        release = RetainedDeploymentImage("accepted", _source(7), f"{_PACKAGE}@{_digest(7)}")
        history = replace(self._history(), qualified_release_images=(release,))
        with TemporaryDirectory() as state:
            terminal = _Terminal(False)
            preview = self._checkpoint(state, _Runtime(), terminal).review(_request(), lambda: history)
            self.assertIsNone(preview.blocker)
            self.assertIn(f"Keep (qualified-release)\nshared-edge@{_digest(7)} · ", terminal.messages[0])
            self.assertEqual([row.image.digest for row in preview.proposed_removals], [_digest(10)])

    def test_summary_reports_latest_versions_kept_and_older_protected_count(self) -> None:
        """Describe what the policy keeps even when older versions take recent slots."""

        inventory = [_image(n) for n in range(1, 10)]
        cases = (
            (inventory, (), "Latest 5 versions kept. No other older versions need protection."),
            (inventory, range(4, 10), "Latest 5 versions kept. 1 other older version needs protection."),
            (inventory, range(3, 10), "Latest 5 versions kept. 2 other older versions need protection."),
            (inventory, (1,), "4 of the latest 5 versions kept. 1 older version needs protection."),
            (inventory[:2], (), "Latest 2 versions kept. No other older versions need protection."),
            ([], (), "No versions available."),
        )
        for images, protected, expected in cases:
            with self.subTest(expected=expected), TemporaryDirectory() as state:
                preview = calculate_retention_preview(
                    _PACKAGE, None, images,
                    (ImageProtection(_PACKAGE, _digest(n), ProtectionReason.RECOVERY) for n in protected),
                    immutable_tags=True,
                )
                terminal = _Terminal(False)
                review = LocalRetentionReview(LocalFilesystem(Path.cwd(), Path(state)), terminal)
                review.review(
                    RetentionRequest(_ENVIRONMENT),
                    lambda: preview,
                    subject="Shared Edge",
                    namespace="shared-edge",
                )
                self.assertEqual(terminal.messages[0].splitlines()[1], expected)


class ImageRetentionCliTest(unittest.TestCase):
    """Exercise standalone CLI dispatch without building a deployment executor."""

    def test_dispatches_the_selected_package_and_reports_blockers(self) -> None:
        """Keep the single-package result for either explicit selector."""

        flags = ["image-retention", "--environment", "staging"]
        for package, selection, blocker in (
            ("shared-edge", ["--retention-package", "shared-edge"], None),
            ("fixture", ["--retention-package", "fixture", "--source-authority", "candidate"], "RETENTION_READBACK_CHANGED"),
        ):
            with self.subTest(package=package), redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
                review = Mock(return_value={package: RetentionPreview(package, blocker=blocker)})
                deploy = Mock(side_effect=AssertionError("standalone preview armed deployment"))
                code = main([*flags, *selection], retention_review=review, operator_factory=deploy)
                self.assertEqual(review.call_args.args[2:], ("staging", package))
                deploy.assert_not_called()
                self.assertEqual(code, 2 if blocker else 0)
                result = json.loads(stdout.getvalue())
                self.assertNotIn("source_authority", result)
                self.assertNotIn("source authority", stderr.getvalue())
                self.assertEqual(result["outcome"], "blocked" if blocker else "previewed")
                self.assertEqual(result["package"], package)
                self.assertNotIn("packages", result)

    def test_standalone_groups_both_package_results_in_one_verified_session_without_git(self) -> None:
        """Display both packages before asking once and record each decision separately."""

        shared_blocker = "RETENTION_DEPLOYMENT_PROGRESS_UNAVAILABLE"
        fixture_blocker = "RETENTION_FIXTURE_CONNECTION_MISMATCH"
        for shared_error, fixture_error in ((None, None), (shared_blocker, None), (shared_blocker, fixture_blocker)):
            terminal = _Terminal(True)
            with (
                self.subTest(shared=shared_error, fixture=fixture_error),
                TemporaryDirectory() as directory,
                patch("infrastructure.operator.local.LocalGit.inspect", side_effect=AssertionError("queried Git")) as git,
                patch(
                    "infrastructure.operator.local._verified_gcp_session",
                    return_value=Mock(state_root=Path(directory)),
                ) as verify,
                patch("infrastructure.operator.local.ConsoleTerminal", return_value=terminal),
                patch("infrastructure.operator.local._verified_image_provider"),
                patch("infrastructure.operator.local._local_generation_provider"),
                patch.object(
                    LocalArtifactRetention, "preview", return_value=RetentionPreview(_PACKAGE, blocker=shared_error),
                ) as shared,
                patch.object(
                    LocalFixtureArtifactRetention, "preview_package",
                    return_value=RetentionPreview("fixture", blocker=fixture_error),
                ) as fixture,
                redirect_stdout(StringIO()) as stdout,
                redirect_stderr(StringIO()),
            ):
                code = main(["image-retention", "--environment", "staging"])
                result = json.loads(stdout.getvalue())
                errors = sorted(error for error in (shared_error, fixture_error) if error)
                self.assertEqual(code, 2 if errors else 0)
                self.assertEqual(result["blockers"], errors)
                self.assertEqual(result["packages"]["shared-edge"]["package"], _PACKAGE)
                self.assertEqual(result["packages"]["shared-edge"]["outcome"], "blocked" if shared_error else "previewed")
                self.assertEqual(result["packages"]["fixture"]["outcome"], "blocked" if fixture_error else "previewed")
                git.assert_not_called()
                verify.assert_called_once()
                self.assertEqual(shared.call_args.args[0], RetentionRequest("staging"))
                fixture.assert_called_once_with("staging")

                self.assertTrue(terminal.messages[0].startswith("Shared Edge image retention preview"))
                self.assertTrue(terminal.messages[1].startswith("Fixture suite image retention preview"))
                if shared_error and fixture_error:
                    self.assertEqual(terminal.messages[2:], [])
                    self.assertEqual(terminal.prompts, [])
                else:
                    self.assertEqual(terminal.messages[2:], ["Acknowledge the read-only retention preview? [y/N]"])
                    self.assertEqual(terminal.prompts, [""])
                evidence_root = Path(directory) / "environments/staging/retention-previews"
                for namespace, error in (("shared-edge", shared_error), ("fixture/package", fixture_error)):
                    evidence = json.loads(next((evidence_root / namespace).glob("*.json")).read_bytes())
                    self.assertEqual(evidence["decision"], "blocked" if error else "acknowledged")

    def test_unfiltered_preview_succeeds_when_both_packages_are_ready(self) -> None:
        """Return grouped results even when the inventory reads complete for both packages."""

        review = Mock(return_value={
            "shared-edge": RetentionPreview(_PACKAGE),
            "fixture": RetentionPreview("fixture"),
        })
        with redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()):
            code = main(["image-retention", "--environment", "staging"], retention_review=review)
        self.assertEqual(code, 0)
        self.assertEqual(review.call_args.args[2:], ("staging", None))
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["outcome"], "previewed")
        self.assertEqual(set(result["packages"]), {"shared-edge", "fixture"})

    def test_production_is_blocked_before_authentication(self) -> None:
        """Refuse production repository readback without opening a Cloud SDK session."""

        with patch("infrastructure.operator.local._verified_gcp_session") as verify:
            results = review_local_image_retention(Path.cwd(), Path("unused"), "production")
        self.assertEqual(set(results), {"shared-edge", "fixture"})
        self.assertEqual({result.blocker for result in results.values()}, {"RETENTION_ENVIRONMENT_UNSUPPORTED"})
        verify.assert_not_called()


class CloudRunRetentionTest(unittest.TestCase):
    """Verify Cloud Run v1 payload and command boundaries."""

    def test_normalizes_split_and_tagged_traffic_and_resolves_a_tag_by_status(self) -> None:
        """Keep zero-percent tagged routes and use the immutable controller image digest."""

        service = {
            "metadata": {"name": _SERVICE, "namespace": _NUMBER, "generation": 4, "uid": "uid",
                         "labels": {"state_owner": "platform", "environment": "staging"}},
            "status": {"observedGeneration": 4, "latestCreatedRevisionName": _runtime_name(3),
                       "latestReadyRevisionName": _runtime_name(2),
                       "traffic": [{"revisionName": _runtime_name(1), "percent": 60},
                                   {"revisionName": _runtime_name(2), "percent": 40},
                                   {"revisionName": _runtime_name(3), "tag": "candidate"}]},
        }
        observed = retention_service(service, _SERVICE, (_PROJECT, _NUMBER))
        self.assertEqual(observed.traffic[-1], RetentionTraffic(_runtime_name(3), 0, "candidate"))
        service["status"]["observedGeneration"] = 3
        with self.assertRaisesRegex(RetentionRuntimeError, "RETENTION_RUNTIME_RECONCILING"):
            retention_service(service, _SERVICE, (_PROJECT, _NUMBER))

        revision = {
            "metadata": {"name": _runtime_name(3), "namespace": _NUMBER, "uid": "revision-uid",
                         "labels": {"serving.knative.dev/service": _SERVICE}},
            "spec": {"containers": [{"image": f"{_PACKAGE}:candidate"}]},
            "status": {"imageDigest": f"{_PACKAGE}@{_digest(3)}"},
        }
        binding = retention_revision(revision, _runtime_name(3), _SERVICE, (_PROJECT, _NUMBER), _PACKAGE)
        self.assertEqual(binding.resolved_digest, _digest(3))
        self.assertIsNone(binding.configured_digest)
        revision["status"] = {"containerStatuses": [{"imageDigest": _digest(3)}]}
        self.assertEqual(retention_revision(revision, _runtime_name(3), _SERVICE, (_PROJECT, _NUMBER), _PACKAGE), binding)
        revision["status"]["imageDigest"] = _digest(1)
        with self.assertRaisesRegex(RetentionRuntimeError, "RETENTION_RUNTIME_DIGEST_MISMATCH"):
            retention_revision(revision, _runtime_name(3), _SERVICE, (_PROJECT, _NUMBER), _PACKAGE)
        revision["status"]["imageDigest"] = f"{_PACKAGE}-other@{_digest(3)}"
        with self.assertRaisesRegex(RetentionRuntimeError, "RETENTION_RUNTIME_PACKAGE_MISMATCH"):
            retention_revision(revision, _runtime_name(3), _SERVICE, (_PROJECT, _NUMBER), _PACKAGE)

    def test_only_exact_service_not_found_can_prove_absence(self) -> None:
        """Do not treat permission failures or redirects as absence of a runtime."""

        for status in (404, 403, 302):
            with self.subTest(status=status):
                def response(request: httpx.Request) -> httpx.Response:
                    """Verify the exact scoped GET with no possible pagination or redirect."""

                    self.assertEqual(request.method, "GET")
                    self.assertEqual(request.url.host, "us-west1-run.googleapis.com")
                    self.assertEqual(
                        request.url.path,
                        f"/apis/serving.knative.dev/v1/namespaces/{_PROJECT}/services/{_SERVICE}",
                    )
                    return httpx.Response(status, headers={"Location": "https://example.com"})

                with httpx.Client(transport=httpx.MockTransport(response), follow_redirects=True) as client:
                    if status == 404:
                        self.assertIsNone(read_cloud_run_retention_service(
                            client, project=_PROJECT, project_number=_NUMBER, region="us-west1", service=_SERVICE,
                        ))
                    else:
                        with self.assertRaisesRegex(RetentionRuntimeError, "^RETENTION_RUNTIME_SERVICE_READBACK_FAILED$"):
                            read_cloud_run_retention_service(
                                client, project=_PROJECT, project_number=_NUMBER, region="us-west1", service=_SERVICE,
                            )

    def test_revision_read_rejects_another_service_before_calling_sdk(self) -> None:
        """A revision outside the exact service is never passed to a provider runner."""

        class Runner:
            """Reject any unexpected SDK call."""

            def run(self, request):
                """Capture one closed command without invoking a subprocess."""

                raise AssertionError(f"unexpected provider command: {request.argv[1:3]}")

        with TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "gcloud"
            executable.touch()
            provider = GcloudGenerationProvider(
                executable=executable, cloud_sdk_configuration=root, working_root=root,
                project_id=_PROJECT, project_number=_NUMBER, region="us-west1", service_name=_SERVICE,
                configuration_bucket="example-bucket", runner=Runner(),
            )
            with self.assertRaisesRegex(RetentionRuntimeError, "RETENTION_RUNTIME_REVISION_INVALID"):
                provider.read_retention_revision(_ENVIRONMENT, "other-service-g1", _PACKAGE)
