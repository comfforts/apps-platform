"""Credential-free coverage of the fixture package and all fixture attachment reads."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

import httpx

from infrastructure.operator.cloud_run_retention import RetentionRuntimeError
from infrastructure.operator.deployment_provider import DeploymentProviderError, GcloudDeploymentProvider
from infrastructure.operator.integration import ApplicationProjectConnection
from infrastructure.operator.project_connections import (
    NETWORK_REFERENCE,
    PLATFORM_PROJECT_ID,
    PLATFORM_PROJECT_NUMBER,
    REGION,
    SUBNETWORK_REFERENCE,
)


_PROJECT = "test-fixture-project"
_PROJECT_NUMBER = "123456789"
_REPOSITORY = f"projects/{_PROJECT}/locations/{REGION}/repositories/app-platform-images"
_PACKAGE = f"{REGION}-docker.pkg.dev/{_PROJECT}/app-platform-images/fixture"
_DIGEST = "sha256:" + "1" * 64
_TAGGED_DIGEST = "sha256:" + "2" * 64
_SOURCE_TAG = "source-" + "3" * 40
_STAMP = "2026-12-01T12:00:00.000000001Z"
_SERVICES = (
    ("fixture-public", "primary", "fixture-public"),
    ("fixture-authenticated", "primary", "fixture-authenticated"),
    ("fixture-restricted", "primary", "fixture-restricted"),
    ("fixture-multi-attachment", "web", "fixture-multi-attachment-web"),
    ("fixture-multi-attachment", "api", "fixture-multi-attachment-api"),
)
_CONNECTION = ApplicationProjectConnection(
    environment="staging",
    project_id=_PROJECT,
    project_number=_PROJECT_NUMBER,
    host_project_id=PLATFORM_PROJECT_ID,
    host_project_number=PLATFORM_PROJECT_NUMBER,
    region=REGION,
    network_reference=NETWORK_REFERENCE,
    subnetwork_reference=SUBNETWORK_REFERENCE,
    egress_mode="all-traffic",
)


class _NoSDK:
    """Prevent subprocess use in REST readback tests."""

    def run(self, request):
        """Fail if a test tries to invoke a real Cloud SDK command."""

        raise AssertionError(f"unexpected SDK operation {request.argv[1:3]}")


def _provider(directory: str) -> GcloudDeploymentProvider:
    """Construct the fixture provider with disposable local paths and no executable SDK."""

    root = Path(directory)
    executable = root / "gcloud"
    executable.touch()
    return GcloudDeploymentProvider(
        executable=executable,
        cloud_sdk_configuration=root,
        working_root=root,
        runner=_NoSDK(),
        fixture_project_id=_PROJECT,
    )


def _service(application: str, service: str, environment: str) -> dict[str, object]:
    """Create one reconciled service with a serving revision and a zero-percent tag."""

    return {
        "metadata": {
            "name": service,
            "uid": f"service-{service}",
            "namespace": _PROJECT_NUMBER,
            "generation": 2,
            "labels": {
                "application_id": application,
                "environment": environment,
                "managed_by": "terraform",
                "state_owner": "application",
            },
        },
        "status": {
            "observedGeneration": 2,
            "latestReadyRevisionName": f"{service}-ready",
            "latestCreatedRevisionName": f"{service}-candidate",
            "traffic": [
                {"revisionName": f"{service}-ready", "percent": 100},
                {"revisionName": f"{service}-candidate", "tag": "candidate"},
            ],
        },
    }


def _revision(service: str, revision: str, digest: str, *, package: str = _PACKAGE) -> dict[str, object]:
    """Create a package-scoped immutable revision with a controller-resolved digest."""

    return {
        "metadata": {
            "name": revision,
            "uid": f"revision-{revision}",
            "namespace": _PROJECT_NUMBER,
            "labels": {"serving.knative.dev/service": service},
        },
        "spec": {"containers": [{"image": f"{package}@{digest}"}]},
        "status": {"imageDigest": f"{package}@{digest}"},
    }


class FixtureRetentionReadbackTests(unittest.TestCase):
    """Check exact scope, repository policy, and complete runtime coverage."""

    def test_registry_reads_the_fixture_package_and_keeps_immutable_source_bindings(self) -> None:
        """Use the dedicated project without requiring the platform repository's cleanup policy."""

        package_resource = f"{_REPOSITORY}/packages/fixture"
        metadata = {
            "name": _REPOSITORY.replace(_PROJECT, _PROJECT_NUMBER),
            "format": "DOCKER",
            "mode": "STANDARD_REPOSITORY",
            "dockerConfig": {"immutableTags": True},
            "labels": {"environment": "qualification", "state_owner": "application"},
            "updateTime": _STAMP,
        }
        image = {
            "name": f"{_REPOSITORY}/dockerImages/fixture@{_DIGEST}",
            "uri": f"{_PACKAGE}@{_DIGEST}",
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "uploadTime": _STAMP,
        }
        unrelated = {
            **image,
            "name": f"{_REPOSITORY}/dockerImages/shared-edge@{_DIGEST}",
            "uri": f"{_PACKAGE.rsplit('/', 1)[0]}/shared-edge@{_DIGEST}",
        }
        tags = {
            "tags": [{"name": f"{package_resource}/tags/{_SOURCE_TAG}",
                      "version": f"{package_resource}/versions/{_DIGEST}"}],
        }
        responses = iter((
            (_REPOSITORY, metadata),
            (f"{_REPOSITORY}/dockerImages", {"dockerImages": [unrelated, image]}),
            (f"{package_resource}/tags", tags),
            (_REPOSITORY, metadata),
        ))

        def respond(request: httpx.Request) -> httpx.Response:
            """Allow only the exact fixture repository, listing, and package tag requests."""

            path, payload = next(responses)
            self.assertEqual((request.method, request.url.host, request.url.path),
                             ("GET", "artifactregistry.googleapis.com", f"/v1/{path}"))
            return httpx.Response(200, json=payload)

        with TemporaryDirectory() as directory:
            provider = _provider(directory)
            client = httpx.Client(transport=httpx.MockTransport(respond))
            with patch.object(provider, "_retention_http_client", return_value=client):
                inventory = provider.read_fixture_registry(_CONNECTION)
        self.assertEqual(list(responses), [])
        self.assertEqual(inventory.package, _PACKAGE)
        self.assertTrue(inventory.immutable_tags)
        self.assertEqual([(item.digest, item.tags) for item in inventory.images], [(_DIGEST, (_SOURCE_TAG,))])

    def test_fixture_reads_reject_unconnected_or_platform_project_without_a_request(self) -> None:
        """Require the exact fixture connection before constructing an authenticated client."""

        cases = (
            replace(_CONNECTION, project_id="unrelated-project"),
            replace(_CONNECTION, project_number=PLATFORM_PROJECT_NUMBER),
            replace(_CONNECTION, region="us-central1"),
            replace(_CONNECTION, environment="production"),
            replace(_CONNECTION, subnetwork_reference="different-subnet"),
        )
        with TemporaryDirectory() as directory:
            provider = _provider(directory)
            with patch.object(provider, "_retention_http_client") as client:
                for connection in cases:
                    for read in (provider.read_fixture_registry, provider.read_fixture_runtime):
                        with self.subTest(read=read.__name__, connection=connection):
                            with self.assertRaisesRegex(DeploymentProviderError, "^RETENTION_FIXTURE_CONNECTION_MISMATCH$"):
                                read(connection)
                client.assert_not_called()

    def test_suite_readback_includes_both_attachment_services_and_zero_percent_tags(self) -> None:
        """Read all five exact services and preserve absence, traffic, and each resolved digest."""

        services = {service: application for application, _, service in _SERVICES}
        reads = []

        def respond(request: httpx.Request) -> httpx.Response:
            """Return a fixture service or immutable revision only at the selected regional API."""

            prefix = f"/apis/serving.knative.dev/v1/namespaces/{_PROJECT}/"
            self.assertEqual((request.method, request.url.host), ("GET", f"{REGION}-run.googleapis.com"))
            self.assertTrue(request.url.path.startswith(prefix))
            kind, name = request.url.path.removeprefix(prefix).split("/")
            reads.append((kind, name))
            if kind == "services":
                if name == "fixture-restricted":
                    return httpx.Response(404)
                environment = "staging" if name.endswith("-web") else "qualification"
                return httpx.Response(200, json=_service(services[name], name, environment))
            self.assertEqual(kind, "revisions")
            service, alias = name.rsplit("-", 1)
            self.assertIn(service, services)
            digest = _TAGGED_DIGEST if alias == "candidate" else _DIGEST
            return httpx.Response(200, json=_revision(service, name, digest))

        with TemporaryDirectory() as directory:
            provider = _provider(directory)
            client = httpx.Client(transport=httpx.MockTransport(respond))
            with patch.object(provider, "_retention_http_client", return_value=client):
                recorded = provider.read_fixture_runtime(_CONNECTION)

        self.assertEqual(
            [(item.target.application_id, item.target.attachment_id, item.target.service_name) for item in recorded],
            list(_SERVICES),
        )
        self.assertEqual([name for kind, name in reads if kind == "services"], [item[2] for item in _SERVICES])
        self.assertIsNone(recorded[2].service)
        self.assertEqual(recorded[2].revisions, ())
        self.assertEqual(recorded[3].service.environment_label, "staging")
        self.assertEqual(recorded[4].service.environment_label, "qualification")
        for item in (*recorded[:2], *recorded[3:]):
            self.assertTrue(any(route.percent == 0 and route.tag == "candidate" for route in item.service.traffic))
            self.assertEqual([revision.resolved_digest for revision in item.revisions], [_TAGGED_DIGEST, _DIGEST])

    def test_one_incomplete_attachment_invalidates_the_suite_readback(self) -> None:
        """An unreadable or foreign API revision cannot be dropped from the suite snapshot."""

        service = "fixture-multi-attachment-api"
        for response, blocker in (
            (httpx.Response(404), "RETENTION_RUNTIME_REVISION_MISSING"),
            (httpx.Response(403), "RETENTION_RUNTIME_REVISION_READBACK_FAILED"),
            (
                httpx.Response(200, json=_revision(service, f"{service}-candidate", _DIGEST, package=_PACKAGE + "-other")),
                "RETENTION_RUNTIME_PACKAGE_MISMATCH",
            ),
        ):
            def respond(request: httpx.Request) -> httpx.Response:
                """Allow the suite reads up to the invalid attachment revision."""

                if request.url.path.endswith(f"/services/{service}"):
                    return httpx.Response(200, json=_service("fixture-multi-attachment", service, "qualification"))
                if request.url.path.endswith(f"/revisions/{service}-candidate"):
                    return response
                self.assertIn("/services/", request.url.path)
                return httpx.Response(404)

            with self.subTest(blocker=blocker), TemporaryDirectory() as directory:
                provider = _provider(directory)
                client = httpx.Client(transport=httpx.MockTransport(respond))
                with patch.object(provider, "_retention_http_client", return_value=client):
                    with self.assertRaisesRegex(RetentionRuntimeError, f"^{blocker}$"):
                        provider.read_fixture_runtime(_CONNECTION)
