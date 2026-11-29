"""Least-data fixture handoff record tests."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from infrastructure.operator.local import LocalFilesystem
from infrastructure.operator.local_handoffs import LocalApplicationHandoffs


PROJECT_ROOT = Path(__file__).resolve().parents[1]
VECTORS = PROJECT_ROOT / "contracts/lifecycle/test-vectors/valid"
GENERATION_DIGEST = "sha256:" + ("7" * 64)


class LocalApplicationHandoffsTest(unittest.TestCase):
    def test_record_contains_only_qualification_revision_bindings(self) -> None:
        integration = json.loads(
            (
                VECTORS
                / "platform-integration-bundle.staging.synthetic.v2.json"
            ).read_text(encoding="utf-8")
        )
        attachment = json.loads(
            (
                VECTORS
                / "application-attachment-bundle.staging.synthetic.v2.json"
            ).read_text(encoding="utf-8")
        )
        with tempfile.TemporaryDirectory() as directory:
            handoffs = LocalApplicationHandoffs(
                LocalFilesystem(PROJECT_ROOT, Path(directory) / "operator")
            )
            record = handoffs.from_bundles(
                integration,
                attachment,
                7,
                GENERATION_DIGEST,
            )

            self.assertTrue(handoffs.record(record))
            observed = handoffs.read(
                "staging",
                "fixture-authenticated",
                GENERATION_DIGEST,
            )
            latest = handoffs.latest_for_application(
                "staging",
                "fixture-authenticated",
                8,
            )

        self.assertEqual(observed, record)
        self.assertEqual(observed.fixture_revision.application_id, record.application_id)
        self.assertEqual(latest, record)

    def test_bundle_binding_mismatch_is_rejected_before_state_write(self) -> None:
        integration = json.loads(
            (
                VECTORS
                / "platform-integration-bundle.staging.synthetic.v2.json"
            ).read_text(encoding="utf-8")
        )
        attachment = json.loads(
            (
                VECTORS
                / "application-attachment-bundle.staging.synthetic.v2.json"
            ).read_text(encoding="utf-8")
        )
        attachment["platform_integration_bundle_digest"] = (
            "sha256:" + ("f" * 64)
        )
        with self.assertRaises(ValueError):
            LocalApplicationHandoffs.from_bundles(
                integration,
                attachment,
                7,
                GENERATION_DIGEST,
            )

    def test_new_attachment_revision_shares_unchanged_registration_generation(
        self,
    ) -> None:
        integration = json.loads(
            (
                VECTORS
                / "platform-integration-bundle.staging.synthetic.v2.json"
            ).read_text(encoding="utf-8")
        )
        attachment = json.loads(
            (
                VECTORS
                / "application-attachment-bundle.staging.synthetic.v2.json"
            ).read_text(encoding="utf-8")
        )
        successor_attachment = dict(attachment)
        successor_attachment["application_source_revision"] = "c" * 40
        successor_attachment["attachment_revision"] = 2
        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(
                PROJECT_ROOT,
                Path(directory) / "operator",
            )
            handoffs = LocalApplicationHandoffs(filesystem)
            original = handoffs.from_bundles(
                integration,
                attachment,
                7,
                GENERATION_DIGEST,
            )
            successor = handoffs.from_bundles(
                integration,
                successor_attachment,
                7,
                GENERATION_DIGEST,
            )

            self.assertTrue(handoffs.record(original))
            self.assertTrue(handoffs.record(successor))
            self.assertTrue(handoffs.record(successor))
            observed = handoffs.read(
                "staging",
                "fixture-authenticated",
                GENERATION_DIGEST,
            )
            latest = handoffs.latest_for_application(
                "staging",
                "fixture-authenticated",
                7,
            )
            stored = tuple(
                filesystem.state_path(
                    "environments/staging/applications/"
                    "fixture-authenticated/handoffs"
                ).iterdir()
            )

        self.assertEqual(observed, successor)
        self.assertEqual(latest, successor)
        self.assertEqual(len(stored), 2)


if __name__ == "__main__":
    unittest.main()
