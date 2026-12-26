"""Verify staging source tags against existing private deployment evidence."""

from __future__ import annotations

from collections.abc import Iterable
import hashlib
import json
import re

from infrastructure.operator._interfaces import FilesystemAdapter
from infrastructure.operator.artifact_retention import RegistryImage, RetainedDeploymentImage, retention_image_digest
from infrastructure.operator.fixture_lifecycle import fixture_runtime_targets


_SOURCE = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_INVALID_HISTORY = "RETENTION_SOURCE_BINDING_HISTORY_INVALID"


class DeploymentImageBindings:
    """Index exact publication results for one package across both source authorities."""

    def __init__(self, package: str, records: Iterable[RetainedDeploymentImage]) -> None:
        """Validate every supplied record and keep conflicts visible in the index."""

        self.package = package
        self._by_source: dict[str, set[str]] = {}
        for record in records:
            if record.source_authority not in {"accepted", "candidate"} or not _SOURCE.fullmatch(record.source_revision):
                raise ValueError(_INVALID_HISTORY)
            digest = retention_image_digest(package, record.image_reference)
            self._by_source.setdefault(record.source_revision, set()).add(digest)
        self._recorded_digests = set().union(*self._by_source.values())
        self._conflicted_digests = {
            digest for digests in self._by_source.values() if len(digests) > 1 for digest in digests
        }

    def __eq__(self, other: object) -> bool:
        """Compare the package and every observed source binding across readbacks."""

        if not isinstance(other, DeploymentImageBindings):
            return NotImplemented
        return self.package == other.package and self._by_source == other._by_source

    def verify_publication(self, source_revision: str, observed_reference: str | None) -> None:
        """Reject a conflicting tag or rebuilding a previously bound but absent tag."""

        if not _SOURCE.fullmatch(source_revision):
            raise ValueError("IMAGE_SOURCE_REVISION_INVALID")
        digests = self._by_source.get(source_revision, set())
        if len(digests) > 1:
            raise ValueError("IMAGE_SOURCE_BINDING_CONFLICT")
        if observed_reference is None:
            if digests:
                raise ValueError("IMAGE_SOURCE_BINDING_TAG_MISSING")
            return
        digest = retention_image_digest(self.package, observed_reference)
        if digests and digest not in digests:
            raise ValueError("IMAGE_SOURCE_BINDING_MISMATCH")

    def removal_blocker(self, image: RegistryImage) -> str | None:
        """Require a verified digest and a matching record for each attached source tag."""

        if image.package != self.package:
            raise ValueError("RETENTION_PACKAGE_MISMATCH")
        if image.digest in self._conflicted_digests:
            return "conflicting source binding"
        for tag in image.tags:
            if not tag.startswith("source-"):
                continue
            source = tag.removeprefix("source-")
            if not _SOURCE.fullmatch(source):
                return "mismatched source binding"
            digests = self._by_source.get(source)
            if not digests:
                return "missing source binding"
            if len(digests) > 1:
                return "conflicting source binding"
            if image.digest not in digests:
                return "mismatched source binding"
        if image.digest not in self._recorded_digests:
            return "missing source binding"
        return None


def read_fixture_image_bindings(filesystem: FilesystemAdapter, package: str) -> DeploymentImageBindings:
    """Read verified image outputs already recorded by fixture deployment reviews.

    Standalone previews live outside the exact fixture application directories.
    The binding history uses existing content-addressed deployment review evidence
    and requires its exact staging package, application, source, and image fields.
    """

    records = []
    applications = dict.fromkeys(target.application_id for target in fixture_runtime_targets())
    for application in applications:
        directory = f"environments/staging/retention-previews/fixture/{application}"
        for path in filesystem.list_state(directory, suffix=".v1.json"):
            payload = filesystem.read_state(path)
            if payload is None or path != f"{directory}/{hashlib.sha256(payload).hexdigest()}.v1.json":
                raise ValueError(_INVALID_HISTORY)
            try:
                record = json.loads(payload)
            except (UnicodeError, ValueError) as error:
                raise ValueError(_INVALID_HISTORY) from error
            if (
                not isinstance(record, dict)
                or record.get("environment") != "staging"
                or record.get("application_id") != application
                or record.get("package") != package
                or not isinstance(record.get("specification_digest"), str)
                or not _DIGEST.fullmatch(record["specification_digest"])
                or not isinstance(record.get("source_authority"), str)
                or not isinstance(record.get("source_revision"), str)
                or not isinstance(record.get("image_digest"), str)
            ):
                raise ValueError(_INVALID_HISTORY)
            records.append(RetainedDeploymentImage(
                record["source_authority"], record["source_revision"], f"{package}@{record['image_digest']}",
            ))
    return DeploymentImageBindings(package, records)
