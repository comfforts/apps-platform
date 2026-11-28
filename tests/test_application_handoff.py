"""Deterministic coverage for the generic application handoff compiler."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest

from infrastructure.operator.application_handoff import ApplicationHandoffCompiler
from infrastructure.operator.local import LocalFilesystem
from infrastructure.operator.local_application_handoff import (
    LocalApplicationHandoffOperator,
    LocalApplicationHandoffStore,
)


ROOT = Path(__file__).resolve().parents[1]
VECTORS = ROOT / "contracts/lifecycle/test-vectors/valid"


def _vector(name: str) -> dict[str, object]:
    """Load one reviewed canonical test vector as an object."""

    value = json.loads((VECTORS / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


class ApplicationHandoffCompilerTest(unittest.TestCase):
    def test_check_uses_compiler_without_publishing_files(self) -> None:
        integration = _vector(
            "platform-integration-bundle.staging.synthetic.v3.json"
        )
        request = _vector(
            "application-handoff-request.staging.multi.synthetic.v1.json"
        )
        with tempfile.TemporaryDirectory() as temporary:
            store = LocalApplicationHandoffStore(
                LocalFilesystem(ROOT, Path(temporary))
            )
            operator = LocalApplicationHandoffOperator(
                ApplicationHandoffCompiler(),
                store,
            )

            result = operator.check(integration, request)
            current = store.read_current(
                "staging",
                "fixture-multi-attachment",
            )

        self.assertEqual(result.outcome, "ready")
        self.assertEqual(result.contract_version, 3)
        self.assertEqual(result.attachment_ids, ("web", "api"))
        self.assertIsNone(current)

    def test_check_reports_the_same_blockers_as_publication(self) -> None:
        integration = _vector(
            "platform-integration-bundle.staging.synthetic.v3.json"
        )
        request = _vector(
            "application-handoff-request.staging.multi.synthetic.v1.json"
        )
        request["application_id"] = "another-application"
        with tempfile.TemporaryDirectory() as temporary:
            operator = LocalApplicationHandoffOperator(
                ApplicationHandoffCompiler(),
                LocalApplicationHandoffStore(
                    LocalFilesystem(ROOT, Path(temporary))
                ),
            )

            checked = operator.check(integration, request)
            published = operator.prepare(integration, request)

        self.assertEqual(checked.outcome, "blocked")
        self.assertEqual(checked.blockers, published.blockers)
        self.assertTrue(checked.blockers)

    def test_compiles_multi_attachment_request_into_existing_v3_family(self) -> None:
        integration = _vector(
            "platform-integration-bundle.staging.synthetic.v3.json"
        )
        request = _vector(
            "application-handoff-request.staging.multi.synthetic.v1.json"
        )

        result = ApplicationHandoffCompiler().compile(integration, request)

        self.assertEqual(result.outcome, "compiled")
        self.assertEqual(
            result.attachment_bundle,
            _vector(
                "application-attachment-bundle.staging.multi.synthetic.v3.json"
            ),
        )
        self.assertEqual(
            result.registration_intent,
            _vector("registration-intent.staging.multi.synthetic.v3.json"),
        )

    def test_v2_accepts_root_and_rejects_additional_attachments(self) -> None:
        integration = _vector(
            "platform-integration-bundle.staging.synthetic.v2.json"
        )
        request = _vector(
            "application-handoff-request.staging.synthetic.v1.json"
        )

        root_only = ApplicationHandoffCompiler().compile(integration, request)
        self.assertEqual(root_only.outcome, "compiled")
        assert root_only.attachment_bundle is not None
        self.assertNotIn("additional_attachments", root_only.attachment_bundle)

        request["additional_attachments"] = copy.deepcopy(
            _vector(
                "application-handoff-request.staging.multi.synthetic.v1.json"
            )["additional_attachments"]
        )
        rejected = ApplicationHandoffCompiler().compile(integration, request)
        self.assertEqual(rejected.outcome, "blocked")
        self.assertEqual(
            rejected.blockers,
            ("APPLICATION_HANDOFF_VERSION_REQUIRES_V3",),
        )

    def test_binding_and_resource_posture_fail_atomically(self) -> None:
        integration = _vector(
            "platform-integration-bundle.staging.synthetic.v3.json"
        )
        request = _vector(
            "application-handoff-request.staging.multi.synthetic.v1.json"
        )
        wrong_application = copy.deepcopy(request)
        wrong_application["application_id"] = "different-application"
        self.assertEqual(
            ApplicationHandoffCompiler()
            .compile(integration, wrong_application)
            .blockers,
            ("APPLICATION_HANDOFF_REQUEST_BINDING_INVALID",),
        )

        wrong_project = copy.deepcopy(request)
        wrong_project["root_attachment"]["resource_reference"] = (  # type: ignore[index]
            "urn:comfforts:app-platform:gcp:cloud-run:999999999999:"
            "us-west1:fixture-multi-attachment-web"
        )
        result = ApplicationHandoffCompiler().compile(integration, wrong_project)
        self.assertEqual(result.outcome, "blocked")
        self.assertIsNone(result.attachment_bundle)
        self.assertIn(
            "APPLICATION_HANDOFF_FAMILY_ATTACHMENT_POSTURE_INVALID",
            result.blockers,
        )

    def test_local_operator_publishes_and_rereads_private_family(self) -> None:
        integration = _vector(
            "platform-integration-bundle.staging.synthetic.v3.json"
        )
        request = _vector(
            "application-handoff-request.staging.multi.synthetic.v1.json"
        )
        with tempfile.TemporaryDirectory() as temporary:
            filesystem = LocalFilesystem(ROOT, Path(temporary))
            store = LocalApplicationHandoffStore(filesystem)
            operator = LocalApplicationHandoffOperator(
                ApplicationHandoffCompiler(),
                store,
            )

            result = operator.prepare(integration, request)
            repeated = operator.prepare(integration, request)
            current = store.read_current(
                "staging",
                "fixture-multi-attachment",
            )

        self.assertEqual(result.outcome, "prepared")
        self.assertEqual(repeated, result)
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(current.request, request)
        self.assertEqual(
            current.attachment_bundle,
            _vector(
                "application-attachment-bundle.staging.multi.synthetic.v3.json"
            ),
        )
        self.assertTrue(result.attachment_bundle_path.endswith(".v3.json"))

    def test_store_rejects_a_family_not_compiled_from_its_request(self) -> None:
        integration = _vector(
            "platform-integration-bundle.staging.synthetic.v3.json"
        )
        request = _vector(
            "application-handoff-request.staging.multi.synthetic.v1.json"
        )
        compiled = ApplicationHandoffCompiler().compile(integration, request)
        assert compiled.attachment_bundle is not None
        assert compiled.registration_intent is not None
        changed_request = copy.deepcopy(request)
        changed_request["catalogue_title"] = "Different application title"

        with tempfile.TemporaryDirectory() as temporary:
            store = LocalApplicationHandoffStore(
                LocalFilesystem(ROOT, Path(temporary))
            )
            with self.assertRaisesRegex(ValueError, "family is invalid"):
                store.publish(
                    changed_request,
                    integration,
                    compiled.attachment_bundle,
                    compiled.registration_intent,
                )


if __name__ == "__main__":
    unittest.main()
