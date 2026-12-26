"""Compose live registry operations with the validated staging cleanup flow."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from infrastructure.operator.artifact_registry import ArtifactRegistryMutationUncertain
from infrastructure.operator.artifact_retention import RegistryImage, RetentionPreview
from infrastructure.operator.deployment_image_bindings import DeploymentImageBindings
from infrastructure.operator.retention_cleanup import (
    CleanupBackendError,
    CleanupBatch,
    CleanupMutationUncertain,
    CoordinatedCleanupBackend,
    StagingImageRetentionCleanup,
)

if TYPE_CHECKING:
    from infrastructure.operator.deployment_provider import GcloudDeploymentProvider


def build_registry_cleanup(
    provider: GcloudDeploymentProvider,
    read_preview: Callable[[], RetentionPreview],
    read_bindings: Callable[[], DeploymentImageBindings],
) -> StagingImageRetentionCleanup:
    """Use the same staging coordinator, protections, and deployment records as publishing."""

    @contextmanager
    def open_operations(batch: CleanupBatch) -> Iterator[_RegistryCleanupOperations]:
        """Bind the live operations to the exact approved repository and digests."""

        if batch.package not in {provider.shared_edge_image_package, provider.fixture_image_package}:
            raise CleanupBackendError("RETENTION_LOCK_SCOPE_INVALID")
        yield _RegistryCleanupOperations(provider, batch, read_preview, read_bindings)

    return StagingImageRetentionCleanup(
        CoordinatedCleanupBackend(provider.registry_coordination(), open_operations, bind_history=True),
    )


class _RegistryCleanupOperations:
    """Provide the minimal verified mutation and readback surface for a reviewed batch."""

    def __init__(
        self,
        provider: GcloudDeploymentProvider,
        batch: CleanupBatch,
        read_preview: Callable[[], RetentionPreview],
        read_bindings: Callable[[], DeploymentImageBindings],
    ) -> None:
        """Close every operation over the approved package and tag sets."""

        self._provider = provider
        self._package = batch.package
        self._tags = {item.digest: item.tags for item in batch.targets}
        self.read_preview = read_preview
        self._read_bindings = read_bindings

    def verify_source_bindings(self, batch: CleanupBatch) -> None:
        """Recheck exact digest-to-source evidence and reject missing or changed bindings."""

        try:
            bindings = self._read_bindings()
            if batch.package != self._package or bindings.package != self._package:
                raise ValueError("binding package mismatch")
            for item in batch.targets:
                image = RegistryImage(self._package, item.digest, 0, True, item.tags)
                if self._tags.get(item.digest) != item.tags or bindings.removal_blocker(image):
                    raise ValueError("binding unverified")
        except (OSError, RuntimeError, ValueError) as error:
            raise CleanupBackendError("RETENTION_CLEANUP_BINDINGS_UNVERIFIED") from error

    def read_immutability(self) -> bool:
        """Read the exact repository tag setting through the verified session."""

        try:
            return self._provider.read_immutability(self._package)
        except (OSError, RuntimeError, ValueError) as error:
            raise CleanupBackendError("RETENTION_CLEANUP_SETTINGS_READBACK_FAILED") from error

    def set_immutability(self, enabled: bool) -> None:
        """Apply the approved tag setting and preserve an uncertain update for recovery."""

        self._write(lambda: self._provider.write_retention_immutability(self._package, enabled))

    def delete_version(self, digest: str) -> None:
        """Delete the exact approved digest with the exact reviewed tag set."""

        if digest not in self._tags:
            raise CleanupBackendError("RETENTION_CLEANUP_DIGEST_UNAPPROVED")
        self._write(lambda: self._provider.delete_retention_version(self._package, digest, self._tags[digest]))

    def version_exists(self, digest: str) -> bool:
        """Require authoritative presence or absence of the exact approved digest."""

        try:
            return self._provider.retention_version_exists(self._package, digest, self._tags[digest])
        except (OSError, RuntimeError, ValueError) as error:
            raise CleanupBackendError("RETENTION_CLEANUP_VERSION_READBACK_FAILED") from error

    @staticmethod
    def _write(operation: Callable[[], None]) -> None:
        """Keep provider failures within the cleanup boundary."""

        try:
            operation()
        except ArtifactRegistryMutationUncertain as error:
            raise CleanupMutationUncertain("RETENTION_CLEANUP_PROVIDER_UNCERTAIN") from error
        except (OSError, RuntimeError, ValueError) as error:
            raise CleanupBackendError("RETENTION_CLEANUP_PROVIDER_REJECTED") from error
