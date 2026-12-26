"""Verify the staging source-binding baseline without provider credentials."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from infrastructure.operator.artifact_registry import ArtifactRegistryInventory
from infrastructure.operator.artifact_retention import RegistryImage
from infrastructure.operator.cli import main
from infrastructure.operator.image_source_bindings import plan_image_source_bindings
from infrastructure.operator.local import LocalFilesystem


_SHARED_EDGE = "us-west1-docker.pkg.dev/comfforts-platform-non-prod/app-platform-images/shared-edge"
_FIXTURE_PROJECT = "test-fixture-project"
_FIXTURE = f"us-west1-docker.pkg.dev/{_FIXTURE_PROJECT}/app-platform-images/fixture"
_SOURCE = "a" * 40
_DIGEST = "sha256:" + "b" * 64


def _inventory(package: str) -> ArtifactRegistryInventory:
    """Supply one source-tagged image and an unrelated tag with no binding."""

    return ArtifactRegistryInventory(
        package,
        (RegistryImage(package, _DIGEST, 1, True, ("custom", f"source-{_SOURCE}")),),
        immutable_tags=True,
    )


class ImageSourceBindingPlanTest(unittest.TestCase):
    """Exercise stable private plans scoped to immutable staging inventories."""

    def test_repeated_snapshot_writes_the_same_package_plan(self) -> None:
        """Capture only canonical source bindings and reuse identical private evidence."""

        with TemporaryDirectory() as directory:
            root = Path(directory)
            filesystem = LocalFilesystem(Path.cwd(), root)
            for package in (_SHARED_EDGE, _FIXTURE):
                with self.subTest(package=package):
                    read_inventory = Mock(return_value=_inventory(package))
                    plan = plan_image_source_bindings(filesystem, package, read_inventory)
                    self.assertIsNone(plan.blocker)
                    self.assertEqual(read_inventory.call_count, 2)
                    self.assertEqual(plan.binding_count, 1)
                    assert plan.path is not None
                    payload = (root / plan.path).read_bytes()
                    self.assertEqual(plan.digest, f"sha256:{hashlib.sha256(payload).hexdigest()}")
                    self.assertEqual(
                        json.loads(payload),
                        {
                            "binding_plan_version": 1,
                            "environment": "staging",
                            "package": package,
                            "bindings": [{"source_revision": _SOURCE, "image_digest": _DIGEST}],
                        },
                    )
                    self.assertEqual(plan, plan_image_source_bindings(filesystem, package, read_inventory))

    def test_wrong_policy_or_inconsistent_source_tags_block_the_plan(self) -> None:
        """Refuse to record a baseline when tag stability or package identity is unproven."""

        inventory = _inventory(_SHARED_EDGE)
        different = replace(inventory.images[0], digest="sha256:" + "c" * 64)
        for inventories, blocker in (
            ([_inventory(_FIXTURE)], "IMAGE_BINDING_PACKAGE_MISMATCH"),
            ([replace(inventory, immutable_tags=False)], "IMAGE_BINDING_IMMUTABLE_TAGS_REQUIRED"),
            ([replace(inventory, images=(*inventory.images, different))], "IMAGE_BINDING_SOURCE_TAG_CONFLICT"),
            ([replace(inventory, images=(replace(different, tags=("source-short",)),))], "IMAGE_BINDING_SOURCE_TAG_INVALID"),
            ([inventory, replace(inventory, images=(different,))], "IMAGE_BINDING_PLAN_READBACK_CHANGED"),
        ):
            with self.subTest(blocker=blocker), TemporaryDirectory() as directory:
                filesystem = LocalFilesystem(Path.cwd(), Path(directory))
                plan = plan_image_source_bindings(filesystem, _SHARED_EDGE, Mock(side_effect=inventories))
                self.assertEqual(plan.blocker, blocker)
                self.assertIsNone(plan.path)
                self.assertFalse(list(Path(directory).rglob("*.json")))

    def test_cli_plans_both_packages_with_one_verified_readback_session(self) -> None:
        """Exercise the normal command using fake immutable registries and a fixture connection."""

        provider = Mock(
            shared_edge_image_package=_SHARED_EDGE,
            fixture_image_package=_FIXTURE,
        )
        provider.read_shared_edge_registry.return_value = _inventory(_SHARED_EDGE)
        provider.read_fixture_registry.return_value = _inventory(_FIXTURE)
        connection = Mock()
        with (
            TemporaryDirectory() as directory,
            patch(
                "infrastructure.operator.local._verified_staging_image_session",
                return_value=Mock(state_root=Path(directory)),
            ) as verify,
            patch("infrastructure.operator.local._verified_image_provider", return_value=provider),
            patch("infrastructure.operator.local.fixtures_project_id", return_value=_FIXTURE_PROJECT),
            patch(
                "infrastructure.operator.local_project_connections.LocalProjectConnectionStore.read_connection",
                return_value=connection,
            ) as read_connection,
            redirect_stdout(StringIO()) as output,
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(main(["image-binding-plan", "--environment", "staging"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["outcome"], "planned")
            self.assertEqual(set(result["packages"]), {"shared-edge", "fixture"})
            for plan in result["packages"].values():
                self.assertEqual(plan["binding_count"], 1)
                self.assertTrue((Path(directory) / plan["plan_path"]).is_file())
        verify.assert_called_once()
        self.assertEqual(provider.read_shared_edge_registry.call_count, 2)
        self.assertEqual(read_connection.call_count, 2)
        self.assertEqual(provider.read_fixture_registry.call_count, 2)
        provider.read_fixture_registry.assert_called_with(connection)

    def test_production_is_blocked_before_opening_a_session(self) -> None:
        """Keep the migration planner confined to the two staging package scopes."""

        with (
            patch("infrastructure.operator.local._verified_staging_image_session") as verify,
            redirect_stdout(StringIO()) as output,
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(main(["image-binding-plan", "--environment", "production"]), 2)
        verify.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["blockers"], ["RETENTION_ENVIRONMENT_UNSUPPORTED"])
