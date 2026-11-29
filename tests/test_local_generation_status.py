"""Credential-free private generation status tests."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from infrastructure.operator.cli import main
from infrastructure.operator.local import LocalFilesystem
from infrastructure.operator.local_generation_status import LocalGenerationStatus


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _digest(character: str) -> str:
    """Return one valid deterministic generation digest."""

    return "sha256:" + (character * 64)


def _store_generation_state(
    filesystem: LocalFilesystem,
    *,
    environment: str = "staging",
    progress_generation: int = 19,
    current_generation: int = 22,
    proposal_generation: int | None = None,
) -> None:
    """Write exact pointer inputs plus a non-authoritative proposal record."""

    digest = _digest("2")
    revision = f"app-platform-edge-g{current_generation}-222222222222"
    progress = {
        "environment": environment,
        "completed": [
            {
                "stage_id": "runtime-activation",
                "outputs": [
                    {
                        "name": "active-runtime-binding",
                        "value": json.dumps(
                            {"generation": progress_generation},
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    }
                ],
            }
        ],
    }
    proposal = {
        "compiled_configuration": {},
        "content_digest": _digest("f"),
        "environment": environment,
        "generation_digest": digest,
        "ownership_manifest": {},
        "registration_set": {
            "generation": (
                current_generation
                if proposal_generation is None
                else proposal_generation
            )
        },
    }
    for path, value in (
        (f"environments/{environment}/current-progress.v1.json", progress),
        (
            f"environments/{environment}/generations/current.v1.json",
            {"generation_digest": digest, "revision_name": revision},
        ),
        (
            f"environments/{environment}/generations/"
            f"{digest[7:]}.proposal.v1.json",
            proposal,
        ),
    ):
        filesystem.write_state(
            path,
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
            + b"\n",
            replace=False,
        )


class LocalGenerationStatusTest(unittest.TestCase):
    def test_reads_distinct_deployment_and_registration_generations(self) -> None:
        """Report a normal post-registration difference without a blocker."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            _store_generation_state(filesystem)

            result = LocalGenerationStatus(filesystem).read("staging")

        self.assertEqual(result.outcome, "read")
        self.assertEqual(result.current_progress_generation, 19)
        self.assertEqual(result.current_generation, 22)
        self.assertEqual(result.blockers, ())

    def test_environment_selects_an_independent_private_record_family(self) -> None:
        """Read the requested environment rather than a staging-only path."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            _store_generation_state(
                filesystem,
                environment="production",
                progress_generation=3,
                current_generation=4,
            )

            production = LocalGenerationStatus(filesystem).read("production")
            staging = LocalGenerationStatus(filesystem).read("staging")

        self.assertEqual(production.current_progress_generation, 3)
        self.assertEqual(production.current_generation, 4)
        self.assertEqual(production.outcome, "read")
        self.assertEqual(staging.outcome, "blocked")

    def test_each_unreadable_record_gets_an_independent_blocker(self) -> None:
        """Keep one readable value while failing closed on the other record."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            _store_generation_state(filesystem)
            filesystem.write_state(
                "environments/staging/current-progress.v1.json",
                b'{"completed":[],"environment":"staging"}\n',
                replace=True,
            )

            result = LocalGenerationStatus(filesystem).read("staging")

        self.assertEqual(result.outcome, "blocked")
        self.assertIsNone(result.current_progress_generation)
        self.assertEqual(result.current_generation, 22)
        self.assertEqual(
            result.blockers,
            ("CURRENT_PROGRESS_GENERATION_READBACK_FAILED",),
        )

    def test_duplicate_runtime_binding_is_not_selected_implicitly(self) -> None:
        """Reject an ambiguous deployment generation while preserving current."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            _store_generation_state(filesystem)
            duplicate = {
                "completed": [
                    {
                        "stage_id": "runtime-activation",
                        "outputs": [
                            {
                                "name": "active-runtime-binding",
                                "value": '{"generation":19}',
                            },
                            {
                                "name": "active-runtime-binding",
                                "value": '{"generation":18}',
                            },
                        ],
                    }
                ],
                "environment": "staging",
            }
            filesystem.write_state(
                "environments/staging/current-progress.v1.json",
                json.dumps(duplicate, sort_keys=True).encode() + b"\n",
                replace=True,
            )

            result = LocalGenerationStatus(filesystem).read("staging")

        self.assertIsNone(result.current_progress_generation)
        self.assertEqual(result.current_generation, 22)
        self.assertEqual(
            result.blockers,
            ("CURRENT_PROGRESS_GENERATION_READBACK_FAILED",),
        )

    def test_invalid_current_revision_does_not_hide_deployment_generation(self) -> None:
        """Reject an invalid pointer revision while retaining progress output."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            _store_generation_state(filesystem)
            filesystem.write_state(
                "environments/staging/generations/current.v1.json",
                json.dumps(
                    {
                        "generation_digest": _digest("2"),
                        "revision_name": "app-platform-edge-g22-unbound",
                    },
                    sort_keys=True,
                ).encode()
                + b"\n",
                replace=True,
            )

            result = LocalGenerationStatus(filesystem).read("staging")

        self.assertEqual(result.current_progress_generation, 19)
        self.assertIsNone(result.current_generation)
        self.assertEqual(
            result.blockers,
            ("CURRENT_GENERATION_READBACK_FAILED",),
        )

    def test_current_generation_comes_from_current_pointer_not_proposal(self) -> None:
        """Keep output bound to current.v1.json rather than reconciled state."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            _store_generation_state(
                filesystem,
                current_generation=22,
                proposal_generation=99,
            )

            result = LocalGenerationStatus(filesystem).read("staging")

        self.assertEqual(result.outcome, "read")
        self.assertEqual(result.current_generation, 22)

    def test_missing_progress_record_fails_before_current_is_read(self) -> None:
        """Fail immediately with neither value when progress does not exist."""

        with tempfile.TemporaryDirectory() as directory:
            result = LocalGenerationStatus(
                LocalFilesystem(PROJECT_ROOT, Path(directory))
            ).read("staging")

        self.assertEqual(result.outcome, "blocked")
        self.assertIsNone(result.current_progress_generation)
        self.assertIsNone(result.current_generation)
        self.assertEqual(
            result.blockers,
            ("CURRENT_PROGRESS_GENERATION_RECORD_MISSING",),
        )

    def test_missing_current_pointer_fails_before_values_are_parsed(self) -> None:
        """Fail immediately with neither value when the current pointer is absent."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            progress = {
                "completed": [
                    {
                        "stage_id": "runtime-activation",
                        "outputs": [
                            {
                                "name": "active-runtime-binding",
                                "value": '{"generation":19}',
                            }
                        ],
                    }
                ],
                "environment": "staging",
            }
            filesystem.write_state(
                "environments/staging/current-progress.v1.json",
                json.dumps(progress, sort_keys=True).encode() + b"\n",
                replace=False,
            )

            result = LocalGenerationStatus(filesystem).read("staging")

        self.assertEqual(result.outcome, "blocked")
        self.assertIsNone(result.current_progress_generation)
        self.assertIsNone(result.current_generation)
        self.assertEqual(
            result.blockers,
            ("CURRENT_GENERATION_POINTER_MISSING",),
        )

    def test_cli_prints_both_named_generation_numbers(self) -> None:
        """Expose the two values through the operator command used by Make."""

        with tempfile.TemporaryDirectory() as directory:
            filesystem = LocalFilesystem(PROJECT_ROOT, Path(directory))
            _store_generation_state(
                filesystem,
                progress_generation=7,
                current_generation=9,
            )
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "generation-status",
                        "--environment",
                        "staging",
                        "--state-directory",
                        directory,
                    ]
                )

        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "blockers": [],
                "current_generation": 9,
                "current_progress_generation": 7,
                "environment": "staging",
                "outcome": "read",
                "source_authority": "accepted",
            },
        )


if __name__ == "__main__":
    unittest.main()
