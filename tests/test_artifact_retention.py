"""Deterministic tests for the artifact retention calculation."""

from dataclasses import replace
import unittest

from infrastructure.operator.artifact_retention import (
    ImageProtection,
    ProtectionReason,
    RegistryImage,
    RetainedDeploymentImage,
    RetentionPreview,
    calculate_retention_preview,
)
from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings


_PACKAGE = "us-central1-docker.pkg.dev/test-project/app-platform-images/shared-edge"
_OTHER_PACKAGE = "us-central1-docker.pkg.dev/other-project/app-platform-images/shared-edge"


def _digest(version: int) -> str:
    """Return a synthetic canonical image digest for one test version."""

    return f"sha256:{version:064x}"


def _image(
    version: int,
    *,
    uploaded_at_ns: int | None = None,
    tags: tuple[str, ...] = (),
    children: tuple[int, ...] = (),
    deployable: bool = True,
) -> RegistryImage:
    """Build one synthetic inventory row without reading a registry."""

    return RegistryImage(
        package=_PACKAGE,
        digest=_digest(version),
        uploaded_at_ns=version if uploaded_at_ns is None else uploaded_at_ns,
        deployable=deployable,
        tags=tags,
        manifests=tuple(_digest(child) for child in children),
    )


class ArtifactRetentionTests(unittest.TestCase):
    """Exercise package scoping, version ranking, and fail-closed output."""

    def test_source_bindings_filter_batch_and_keep_unverified_image_manifests(self) -> None:
        """Keep missing or conflicting excess images and take the ten oldest eligible ones."""

        def source(version: int) -> str:
            return f"{version:040x}"

        records = [
            RetainedDeploymentImage("accepted", source(version), f"{_PACKAGE}@{_digest(version)}")
            for version in range(2, 20)
            if version != 4
        ]
        records.extend((
            RetainedDeploymentImage("candidate", source(2), f"{_PACKAGE}@{_digest(40)}"),
            RetainedDeploymentImage("accepted", source(4), f"{_PACKAGE}@{_digest(41)}"),
        ))
        bindings = DeploymentImageBindings(_PACKAGE, records)
        images = [_image(version, tags=(f"source-{source(version)}",)) for version in range(1, 20)]
        images[0] = _image(1, children=(20,))
        images[2] = _image(3)
        images.append(_image(20))

        preview = calculate_retention_preview(
            _PACKAGE, None, images, (), immutable_tags=True, removal_binding_blocker=bindings.removal_blocker,
        )

        self.assertEqual([row.image.digest for row in preview.proposed_removals], [
            _digest(version) for version in (3, *range(5, 14))
        ])
        self.assertEqual([(row.image.digest, row.reason) for row in preview.retained_by_source_binding], [
            (_digest(1), "missing source binding"),
            (_digest(2), "conflicting source binding"),
            (_digest(4), "mismatched source binding"),
        ])
        self.assertEqual([row.image.digest for row in preview.protected_manifests], [_digest(20)])

    def test_protected_versions_consume_slots_before_recency(self) -> None:
        """Keep older protected digests before filling the remaining slots."""

        preview = calculate_retention_preview(
            _PACKAGE,
            _digest(8),
            [_image(version) for version in range(1, 9)],
            [
                ImageProtection(_PACKAGE, _digest(1), ProtectionReason.REVIEWED_ROLLBACK),
                ImageProtection(_PACKAGE, _digest(1), ProtectionReason.RECOVERY),
                ImageProtection(_PACKAGE, _digest(2), ProtectionReason.CANDIDATE),
                ImageProtection(_PACKAGE, _digest(3), ProtectionReason.TAGGED_REVISION),
            ],
            immutable_tags=True,
        )

        self.assertIsNone(preview.blocker)
        self.assertEqual(preview.protected_overflow, 0)
        self.assertEqual(
            [entry.image.digest for entry in preview.protected_versions],
            [_digest(8), _digest(3), _digest(2), _digest(1)],
        )
        self.assertEqual(
            preview.protected_versions[-1].reasons,
            (ProtectionReason.RECOVERY, ProtectionReason.REVIEWED_ROLLBACK),
        )
        self.assertEqual([entry.digest for entry in preview.retained_recent], [_digest(7)])
        self.assertEqual(
            [entry.image.digest for entry in preview.proposed_removals],
            [_digest(4), _digest(5), _digest(6)],
        )

    def test_protected_overflow_and_tag_immutability_are_distinct(self) -> None:
        """Keep all six protected versions and mark each excess row's tag restriction."""

        inventory = [_image(version) for version in range(1, 8)]
        inventory.append(_image(8, tags=("source-old",)))
        protections = [
            ImageProtection(_PACKAGE, _digest(version), ProtectionReason.ACTIVE_TRAFFIC)
            for version in range(1, 6)
        ]

        for immutable_tags in (True, False):
            with self.subTest(immutable_tags=immutable_tags):
                preview = calculate_retention_preview(
                    _PACKAGE, _digest(6), inventory, protections, immutable_tags=immutable_tags
                )

                self.assertIsNone(preview.blocker)
                self.assertEqual(preview.protected_overflow, 1)
                self.assertEqual(len(preview.protected_versions), 6)
                self.assertEqual(preview.retained_recent, ())
                self.assertEqual(
                    [entry.image.digest for entry in preview.proposed_removals], [_digest(7), _digest(8)]
                )
                self.assertEqual(
                    [entry.blocked_by_immutable_tags for entry in preview.proposed_removals],
                    [False, immutable_tags],
                )

    def test_upload_order_preserves_nanoseconds_and_breaks_ties_by_digest(self) -> None:
        """Make the cutoff independent of input order and pagination boundaries."""

        timestamp = 1_799_999_999_000_000_000
        inventory = [
            _image(1, uploaded_at_ns=timestamp + 1),
            _image(2, uploaded_at_ns=timestamp),
            _image(3, uploaded_at_ns=timestamp),
            _image(4, uploaded_at_ns=timestamp),
            _image(5, uploaded_at_ns=timestamp),
            _image(6, uploaded_at_ns=timestamp + 2),
            _image(7, uploaded_at_ns=timestamp),
        ]

        preview = calculate_retention_preview(
            _PACKAGE, _digest(7), inventory, (), immutable_tags=False
        )
        reversed_preview = calculate_retention_preview(
            _PACKAGE, _digest(7), reversed(inventory), (), immutable_tags=False
        )

        self.assertEqual(preview, reversed_preview)
        self.assertEqual(
            [entry.digest for entry in preview.retained_recent], [_digest(n) for n in (6, 1, 2, 3)]
        )
        self.assertEqual(
            [entry.image.digest for entry in preview.proposed_removals], [_digest(4), _digest(5)]
        )

    def test_shared_nested_manifests_remain_protected_outside_the_version_count(self) -> None:
        """Keep nested children of protected and recent images, including shared manifests."""

        inventory = [
            _image(1, children=(8, 11)),
            _image(2),
            _image(3),
            _image(4),
            _image(5),
            _image(6, children=(9,)),
            _image(7, children=(8,)),
            _image(8, children=(10,)),
            _image(9, deployable=False),
            _image(10, deployable=False),
            _image(11),
            _image(12, deployable=False),
        ]

        preview = calculate_retention_preview(
            _PACKAGE, _digest(7), inventory, (), immutable_tags=True
        )

        self.assertIsNone(preview.blocker)
        self.assertEqual([entry.image.digest for entry in preview.protected_versions], [_digest(7)])
        self.assertEqual(
            [entry.image.digest for entry in preview.protected_manifests], [_digest(n) for n in (10, 9, 8)]
        )
        self.assertTrue(
            all(entry.reasons == (ProtectionReason.REQUIRED_MANIFEST,) for entry in preview.protected_manifests)
        )
        self.assertEqual(len(preview.retained_recent), 4)
        self.assertEqual(
            [entry.image.digest for entry in preview.proposed_removals], [_digest(1), _digest(2)]
        )

    def test_oldest_batch_advances_when_previous_proposals_leave_the_inventory(self) -> None:
        """Keep protected and recent versions while batching excess roots and their manifests."""

        package_labels = (_PACKAGE, _PACKAGE.rsplit("/", 1)[0] + "/fixture")
        versions = [
            _image(
                version,
                uploaded_at_ns=11 if version == 12 else version,
                children=(28,) if version == 12 else (),
            )
            for version in range(1, 28)
        ]
        versions.append(_image(28, deployable=False))
        for package in package_labels:
            with self.subTest(package=package):
                inventory = [replace(image, package=package) for image in reversed(versions)]
                protections = (ImageProtection(package, _digest(1), ProtectionReason.REVIEWED_ROLLBACK),)
                for start, end in ((2, 12), (12, 22), (22, 24), (24, 24)):
                    preview = calculate_retention_preview(
                        package, _digest(27), inventory, protections, immutable_tags=False,
                    )
                    self.assertIsNone(preview.blocker)
                    self.assertEqual(
                        [row.image.digest for row in preview.protected_versions], [_digest(27), _digest(1)],
                    )
                    self.assertEqual(
                        [image.digest for image in preview.retained_recent], [_digest(n) for n in (26, 25, 24)],
                    )
                    self.assertEqual(
                        [row.image.digest for row in preview.proposed_removals], [_digest(n) for n in range(start, end)],
                    )
                    self.assertEqual(
                        [image.digest for image in preview.retained_for_later], [_digest(n) for n in range(end, 24)],
                    )
                    if start == 2:
                        self.assertEqual(
                            [row.image.digest for row in preview.protected_manifests], [_digest(28)],
                        )
                    removed = {row.image.digest for row in preview.proposed_removals}
                    inventory = [image for image in inventory if image.digest not in removed]

    def test_equivalent_rows_for_the_same_digest_count_once(self) -> None:
        """Canonicalize unordered tags and retain one row for repeated identical inventory."""

        inventory = [_image(1, tags=("stable", "source-test")), _image(1, tags=("source-test", "stable"))]
        inventory.extend(_image(version) for version in range(2, 6))

        preview = calculate_retention_preview(
            _PACKAGE, _digest(1), inventory, (), immutable_tags=True
        )

        self.assertIsNone(preview.blocker)
        self.assertEqual(len(preview.protected_versions), 1)
        self.assertEqual(preview.protected_versions[0].image.tags, ("source-test", "stable"))
        self.assertEqual(len(preview.retained_recent), 4)
        self.assertEqual(preview.proposed_removals, ())

    def test_invalid_inventory_or_protection_produces_only_a_blocker(self) -> None:
        """Suppress all proposed removals when package, snapshot, or dependency facts disagree."""

        inventory = [_image(version) for version in range(1, 8)]
        cases = (
            ("RETENTION_PACKAGE_MISMATCH", [replace(_image(1), package=_OTHER_PACKAGE)], ()),
            (
                "RETENTION_PACKAGE_MISMATCH",
                [],
                (ImageProtection(_OTHER_PACKAGE, _digest(1), ProtectionReason.CANDIDATE),),
            ),
            ("RETENTION_INVENTORY_INVALID", [replace(_image(8), digest="invalid")], ()),
            ("RETENTION_INVENTORY_CONFLICT", [_image(1, uploaded_at_ns=8)], ()),
            ("RETENTION_TAG_CONFLICT", [_image(8, tags=("source-one",)), _image(9, tags=("source-one",))], ()),
            ("RETENTION_MANIFEST_MISSING", [_image(8, children=(9,))], ()),
            ("RETENTION_MANIFEST_CYCLE", [_image(8, children=(9,)), _image(9, children=(8,))], ()),
            (
                "RETENTION_PROTECTED_IMAGE_MISSING",
                [],
                (ImageProtection(_PACKAGE, _digest(8), ProtectionReason.CANDIDATE),),
            ),
        )

        for blocker, extra_inventory, protections in cases:
            with self.subTest(blocker=blocker, extra_inventory=extra_inventory):
                preview = calculate_retention_preview(
                    _PACKAGE, _digest(7), [*inventory, *extra_inventory], protections, immutable_tags=True
                )
                self.assertEqual(preview, RetentionPreview(_PACKAGE, blocker=blocker))

    def test_missing_current_image_blocks_even_with_no_other_protections(self) -> None:
        """Require the deployed digest even when no other protected binding exists."""

        preview = calculate_retention_preview(
            _PACKAGE, _digest(2), [_image(1)], (), immutable_tags=True
        )

        self.assertEqual(preview, RetentionPreview(_PACKAGE, blocker="RETENTION_PROTECTED_IMAGE_MISSING"))
