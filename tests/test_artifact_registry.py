"""Credential-free tests for the Artifact Registry retention inventory boundary."""

from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import httpx

from infrastructure.operator.artifact_registry import (
    ArtifactRegistryInventory,
    ArtifactRegistryReadbackError,
    read_artifact_registry_inventory,
)
from infrastructure.operator.deployment_provider import (
    ClosedDeploymentGcloudRunner,
    DeploymentProviderError,
    GcloudDeploymentProvider,
)
from infrastructure.operator.local_deployment import OperatorSessionFacts
from infrastructure.operator.provider_commands import ProviderCommandRequest


_PROJECT = "test-platform-project"
_PROJECT_NUMBER = "123456789"
_REGION = "us-west1"
_REPOSITORY = f"projects/{_PROJECT}/locations/{_REGION}/repositories/app-platform-images"
_PACKAGE = f"{_REGION}-docker.pkg.dev/{_PROJECT}/app-platform-images/shared-edge"
_PACKAGE_RESOURCE = f"{_REPOSITORY}/packages/shared-edge"
_IMAGES_PATH = f"{_REPOSITORY}/dockerImages"
_TAGS_PATH = f"{_PACKAGE_RESOURCE}/tags"
_LABELS = {"environment": "staging", "managed_by": "terraform", "state_owner": "platform"}
_TIMESTAMP = "2026-12-01T12:00:00.123456789Z"
_IMAGE_TYPE = "application/vnd.oci.image.manifest.v1+json"
_INDEX_TYPE = "application/vnd.oci.image.index.v1+json"


def _digest(version: int) -> str:
    """Return a synthetic canonical digest for a registry test image."""

    return f"sha256:{version:064x}"


def _repository(**overrides: object) -> dict[str, object]:
    """Return the expected staging repository with optional test mutations."""

    return {
        "name": _REPOSITORY.replace(_PROJECT, _PROJECT_NUMBER),
        "format": "DOCKER",
        "mode": "STANDARD_REPOSITORY",
        "labels": dict(_LABELS),
        "dockerConfig": {"immutableTags": True},
        "cleanupPolicyDryRun": True,
        "updateTime": _TIMESTAMP,
        **overrides,
    }


def _image(version: int, name: str = "shared-edge", **overrides: object) -> dict[str, object]:
    """Build a fixture for one Docker image metadata response."""

    return {
        "name": f"{_IMAGES_PATH}/{name}@{_digest(version)}",
        "uri": f"{_PACKAGE.rsplit('/', 1)[0]}/{name}@{_digest(version)}",
        "uploadTime": _TIMESTAMP,
        "mediaType": _IMAGE_TYPE,
        **overrides,
    }


def _tag(name: str, version: int) -> dict[str, str]:
    """Build a fixture for a scoped registry tag binding."""

    return {
        "name": f"{_TAGS_PATH}/{name}",
        "version": f"{_PACKAGE_RESOURCE}/versions/{_digest(version)}",
    }


class ArtifactRegistryTests(unittest.TestCase):
    """Verify provider parsing and read-only request boundaries through HTTP fakes."""

    def _read(self, *pages: tuple[str, str, object]) -> ArtifactRegistryInventory:
        """Check every request against the supplied path, page token, and response."""

        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            """Return a scripted fixture only for the expected fixed HTTPS GET."""

            self.assertLess(len(requests), len(pages))
            path, token, payload = pages[len(requests)]
            requests.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.scheme, "https")
            self.assertEqual(request.url.host, "artifactregistry.googleapis.com")
            self.assertEqual(request.url.path, f"/v1/{path}")
            self.assertEqual(request.url.params.get("pageToken", ""), token)
            self.assertEqual(request.content, b"")
            if isinstance(payload, httpx.Response):
                return payload
            return httpx.Response(200, json=payload)

        try:
            with httpx.Client(transport=httpx.MockTransport(respond)) as client:
                return read_artifact_registry_inventory(
                    client,
                    package=_PACKAGE,
                    project_number=_PROJECT_NUMBER,
                    labels=_LABELS,
                    require_cleanup_dry_run=True,
                )
        finally:
            self.assertEqual(len(requests), len(pages))

    def test_paginates_exact_images_and_tags_with_manifest_and_upload_metadata(self) -> None:
        """Take full tag bindings, retain only the selected package, and preserve timing precision."""

        index = _image(2, mediaType=_INDEX_TYPE, imageManifests=[{"digest": _digest(1)}])
        layer = _image(1, uploadTime="2026-12-01T07:00:00.123456788-05:00")
        attachment = _image(3, artifactType="application/vnd.example.attestation")
        preview = self._read(
            (_REPOSITORY, "", _repository()),
            (_IMAGES_PATH, "", {
                "dockerImages": [index, _image(4, "shared-edge-sidecar", mediaType=None)],
                "nextPageToken": "images+page/2",
            }),
            (_IMAGES_PATH, "images+page/2", {"dockerImages": [layer, attachment]}),
            (_TAGS_PATH, "", {"tags": [_tag("stable", 2)], "nextPageToken": "tags-page-2"}),
            (_TAGS_PATH, "tags-page-2", {"tags": [_tag("source-123", 2)]}),
            (_REPOSITORY, "", _repository()),
        )

        self.assertEqual(preview.package, _PACKAGE)
        self.assertTrue(preview.immutable_tags)
        self.assertEqual([image.digest for image in preview.images], [_digest(1), _digest(2), _digest(3)])
        layer_readback, index_readback, attachment_readback = preview.images
        self.assertEqual(index_readback.uploaded_at_ns - layer_readback.uploaded_at_ns, 1)
        self.assertEqual(index_readback.manifests, (_digest(1),))
        self.assertEqual(index_readback.tags, ("source-123", "stable"))
        self.assertFalse(attachment_readback.deployable)

    def test_rejects_repository_ownership_and_policy_mismatches_before_listing(self) -> None:
        """Require the exact platform repository, labels, immutable tags, and dry-run policy."""

        cases = (
            ("RETENTION_REGISTRY_SCOPE_MISMATCH", _repository(name=_REPOSITORY + "-other")),
            ("RETENTION_REGISTRY_OWNER_MISMATCH", _repository(labels={**_LABELS, "state_owner": "app"})),
            ("RETENTION_REGISTRY_POLICY_MISMATCH", _repository(dockerConfig={"immutableTags": False})),
            ("RETENTION_REGISTRY_POLICY_MISMATCH", _repository(cleanupPolicyDryRun=False)),
        )
        for blocker, repository in cases:
            with self.subTest(blocker=blocker, repository=repository):
                with self.assertRaisesRegex(ArtifactRegistryReadbackError, f"^{blocker}$"):
                    self._read((_REPOSITORY, "", repository))

    def test_repeated_page_token_blocks_a_partial_inventory(self) -> None:
        """Refuse a looping page sequence even when it has returned usable image rows."""

        with self.assertRaisesRegex(ArtifactRegistryReadbackError, "^RETENTION_REGISTRY_PAGINATION_INVALID$"):
            self._read(
                (_REPOSITORY, "", _repository()),
                (_IMAGES_PATH, "", {"dockerImages": [_image(1)], "nextPageToken": "loop"}),
                (_IMAGES_PATH, "loop", {"dockerImages": [_image(2)], "nextPageToken": "loop"}),
            )

    def test_blocks_incomplete_manifest_coverage(self) -> None:
        """Reject an incomplete multi-architecture inventory before consuming tags."""

        cases = (
            ("RETENTION_REGISTRY_MANIFEST_INVALID", _image(1, mediaType=_INDEX_TYPE)),
            (
                "RETENTION_REGISTRY_MANIFEST_MISSING",
                _image(1, mediaType=_INDEX_TYPE, imageManifests=[{"digest": _digest(2)}]),
            ),
        )
        for blocker, row in cases:
            with self.subTest(blocker=blocker):
                with self.assertRaisesRegex(ArtifactRegistryReadbackError, f"^{blocker}$"):
                    self._read((_REPOSITORY, "", _repository()), (_IMAGES_PATH, "", {"dockerImages": [row]}))

    def test_rejects_malformed_or_conflicting_image_rows(self) -> None:
        """Keep inventory consistent across its name, URI, time, and duplicate records."""

        cases = (
            ("RETENTION_REGISTRY_IMAGE_INVALID", [_image(1, uri=f"{_PACKAGE}@{_digest(2)}")]),
            ("RETENTION_REGISTRY_UPLOAD_TIME_INVALID", [_image(1, uploadTime="invalid")]),
            ("RETENTION_REGISTRY_IMAGE_CONFLICT", [_image(1), _image(1, uploadTime="2026-12-01T12:00:01Z")]),
            ("RETENTION_REGISTRY_PACKAGE_MISSING", [_image(1, "another-package")]),
        )
        for blocker, rows in cases:
            with self.subTest(blocker=blocker):
                with self.assertRaisesRegex(ArtifactRegistryReadbackError, f"^{blocker}$"):
                    self._read((_REPOSITORY, "", _repository()), (_IMAGES_PATH, "", {"dockerImages": rows}))

    def test_tags_must_target_a_single_known_version_of_the_selected_package(self) -> None:
        """Reject cross-package, missing, and contradictory tag bindings."""

        wrong_package = {**_tag("source-123", 1), "name": f"{_REPOSITORY}/packages/other/tags/source-123"}
        cases = (
            ("RETENTION_REGISTRY_SCOPE_MISMATCH", [wrong_package]),
            ("RETENTION_REGISTRY_TAG_INVALID", [_tag("source-123", 3)]),
            ("RETENTION_REGISTRY_TAG_CONFLICT", [_tag("source-123", 1), _tag("source-123", 2)]),
        )
        for blocker, tags in cases:
            with self.subTest(blocker=blocker):
                with self.assertRaisesRegex(ArtifactRegistryReadbackError, f"^{blocker}$"):
                    self._read(
                        (_REPOSITORY, "", _repository()),
                        (_IMAGES_PATH, "", {"dockerImages": [_image(1), _image(2)]}),
                        (_TAGS_PATH, "", {"tags": tags}),
                    )

    def test_policy_change_rejects_the_collected_inventory(self) -> None:
        """Deliver no snapshot if the repository update marker changes during readback."""

        with self.assertRaisesRegex(ArtifactRegistryReadbackError, "^RETENTION_REGISTRY_POLICY_CHANGED$"):
            self._read(
                (_REPOSITORY, "", _repository()),
                (_IMAGES_PATH, "", {"dockerImages": [_image(1)]}),
                (_TAGS_PATH, "", {}),
                (_REPOSITORY, "", _repository(updateTime="2026-12-01T12:00:01Z")),
            )

    def test_provider_errors_never_return_payloads_or_follow_redirects(self) -> None:
        """Use only safe blocker codes for unsuccessful or ambiguous HTTP responses."""

        cases = (
            ("RETENTION_REGISTRY_READBACK_FAILED", httpx.Response(403, content=b"private-provider-body")),
            (
                "RETENTION_REGISTRY_READBACK_FAILED",
                httpx.Response(302, headers={"Location": "https://example.com/other"}),
            ),
            (
                "RETENTION_REGISTRY_RESPONSE_INVALID",
                httpx.Response(200, content=b'{"name":"private-provider-body","name":"other"}'),
            ),
        )
        for blocker, response in cases:
            with self.subTest(status=response.status_code):
                with self.assertRaisesRegex(ArtifactRegistryReadbackError, f"^{blocker}$"):
                    self._read((_REPOSITORY, "", response))


class ArtifactRegistrySessionTests(unittest.TestCase):
    """Verify the provider composition without invoking an SDK or network."""

    def test_closed_runner_only_mints_for_the_verified_account(self) -> None:
        """Use one exact human, project, and command, with no alternate credential source."""

        session = OperatorSessionFacts(
            "owner@example.com", "billingAccounts/123456-123456-123456",
            "https://accounts.google.com", "12345678",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "gcloud"
            executable.touch()
            configuration = root / "cloud-sdk"
            configuration.mkdir()
            runner = ClosedDeploymentGcloudRunner(executable, root, configuration, session=session)
            provider = GcloudDeploymentProvider(
                executable=executable,
                cloud_sdk_configuration=configuration,
                working_root=root,
                runner=runner,
                fixture_project_id="test-fixture-project",
                session=session,
            )

            with (
                patch(
                    "infrastructure.operator.deployment_provider.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, b"synthetic-token\n", b""),
                ) as sdk,
                patch(
                    "infrastructure.operator.deployment_provider.read_artifact_registry_inventory",
                    return_value=ArtifactRegistryInventory(_PACKAGE, (), True),
                ) as read,
            ):
                provider.read_shared_edge_registry()

            sdk.assert_called_once()
            self.assertEqual(sdk.call_args.args[0][1:], [
                "auth", "print-access-token", "owner@example.com",
                "--project=comfforts-platform-non-prod", "--quiet", "--verbosity=error",
            ])
            self.assertEqual(read.call_args.args[0].headers["Authorization"], "Bearer synthetic-token")
            self.assertTrue(read.call_args.kwargs["require_cleanup_dry_run"])
            self.assertEqual(read.call_args.kwargs["labels"], _LABELS)
            self.assertEqual(
                read.call_args.kwargs["package"],
                "us-west1-docker.pkg.dev/comfforts-platform-non-prod/app-platform-images/shared-edge",
            )
            request = ProviderCommandRequest(
                tuple(sdk.call_args.args[0]), root, tuple(sdk.call_args.kwargs["env"].items())
            )
            other_account = (*request.argv[:3], "other@example.com", *request.argv[4:])
            with self.assertRaises(ValueError):
                runner.validate(replace(request, argv=other_account))
            with self.assertRaises(ValueError):
                runner.validate(replace(request, argv=(*request.argv, "--configuration=other")))
            unverified = ClosedDeploymentGcloudRunner(executable, root, configuration)
            with self.assertRaises(ValueError):
                unverified.validate(request)

            with (
                patch(
                    "infrastructure.operator.deployment_provider.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, b"unexpected token output", b""),
                ),
                patch("infrastructure.operator.deployment_provider.httpx.Client") as client,
            ):
                with self.assertRaisesRegex(DeploymentProviderError, "^RETENTION_REGISTRY_SESSION_INVALID$"):
                    provider.read_shared_edge_registry()
                client.assert_not_called()

            with patch("infrastructure.operator.deployment_provider.subprocess.run") as sdk:
                unverified_provider = GcloudDeploymentProvider(
                    executable=executable,
                    cloud_sdk_configuration=configuration,
                    working_root=root,
                    runner=unverified,
                    fixture_project_id="test-fixture-project",
                )
                with self.assertRaisesRegex(DeploymentProviderError, "^RETENTION_REGISTRY_SESSION_UNAVAILABLE$"):
                    unverified_provider.read_shared_edge_registry()
                sdk.assert_not_called()
