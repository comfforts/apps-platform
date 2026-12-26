"""Production Shared Edge composition tests without provider or network access."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
import unittest

import google_crc32c
from google.auth.credentials import AnonymousCredentials
import httpx

from edge.live import (
    LiveClients,
    LiveConfigurationError,
    LiveRuntimeSettings,
    access_oauth_client_secret,
    build_live_app,
    completion_logger,
    create_edge_caller_credentials,
)
from edge._observability import CompletionEvent, StructuredLoggingCompletionSink


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _environment() -> dict[str, str]:
    return {
        "APP_PLATFORM_CONFIGURATION_BUCKET": "comfforts-platform-configuration",
        "APP_PLATFORM_CONFIGURATION_CONTENT_DIGEST": "sha256:" + "1" * 64,
        "APP_PLATFORM_CONFIGURATION_OBJECT": "generations/1/compiled.json",
        "APP_PLATFORM_CONFIGURATION_OBJECT_GENERATION": "17",
        "APP_PLATFORM_EDGE_CALLER_PRINCIPAL": (
            "serviceAccount:app-platform-edge-caller@"
            "comfforts-platform-non-prod.iam.gserviceaccount.com"
        ),
        "APP_PLATFORM_ENVIRONMENT": "staging",
        "APP_PLATFORM_GENERATION_DIGEST": "sha256:" + "2" * 64,
        "APP_PLATFORM_ISSUER": "https://apps-staging.comfforts.com/_platform",
        "APP_PLATFORM_IDENTITY_CLIENT_ID": "client.apps.googleusercontent.com",
        "APP_PLATFORM_OAUTH_CLIENT_SECRET_VERSION": (
            "projects/comfforts-platform-non-prod/secrets/"
            "app-platform-edge-oauth/versions/3"
        ),
        "APP_PLATFORM_OPERATOR_ISSUER": "https://accounts.google.com",
        "APP_PLATFORM_OPERATOR_SUBJECT": "123456789012345678901",
        "APP_PLATFORM_PROJECT_ID": "comfforts-platform-non-prod",
        "APP_PLATFORM_PROJECT_NUMBER": "455651441682",
        "APP_PLATFORM_REGION": "us-west1",
        "APP_PLATFORM_SIGNING_KEY_VERSION": (
            "projects/comfforts-platform-non-prod/locations/us-west1/keyRings/"
            "app-platform/cryptoKeys/edge-signing/cryptoKeyVersions/1"
        ),
        "APP_PLATFORM_SOURCE_AUTHORITY": "accepted",
        "APP_PLATFORM_SOURCE_REVISION": "a" * 40,
    }


class _Response:
    def __init__(self, payload: bytes, *, crc: int | None = None) -> None:
        self._payload = payload
        self._crc = google_crc32c.value(payload) if crc is None else crc

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return {
            "payload": {
                "data": base64.b64encode(self._payload).decode("ascii"),
                "dataCrc32c": str(self._crc),
            }
        }


class _Session:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.requests: list[tuple[str, int]] = []

    def get(self, url: str, timeout: int) -> _Response:
        self.requests.append((url, timeout))
        return self.response


class LiveRuntimeTest(unittest.TestCase):
    def test_completion_logger_emits_one_parseable_json_line_at_info(self) -> None:
        stream = io.StringIO()
        logger = completion_logger(stream)
        event = CompletionEvent(
            event_version=1,
            event_type="request_completion",
            source_revision="a" * 40,
            generation_digest="sha256:" + "2" * 64,
            application_id=None,
            route_identifier=None,
            outcome="dependency_unavailable",
            status_class="5xx",
            latency_ms=7,
            correlation_id="request-correlation-live-0001",
            diagnostic_code="IDENTITY_PROVIDER_CALLBACK_FAILED",
        )

        asyncio.run(StructuredLoggingCompletionSink(logger).emit(event))

        self.assertEqual(json.loads(stream.getvalue()), event.as_dict())
        self.assertFalse(logger.propagate)

    def test_shared_edge_image_starts_only_the_live_factory_as_nonroot(self) -> None:
        """Keep the image's startup, source allowlist, and packaged runtime bounded."""

        dockerfile = (
            PROJECT_ROOT / "infrastructure/images/shared-edge/Dockerfile"
        ).read_text(encoding="utf-8")
        build = (
            PROJECT_ROOT / "infrastructure/images/shared-edge/cloudbuild.yaml"
        ).read_text(encoding="utf-8")
        upload_allowlist = (PROJECT_ROOT / ".gcloudignore").read_text(
            encoding="utf-8"
        )

        self.assertIn("ARG UV_IMAGE", dockerfile)
        self.assertIn("ARG PYTHON_BUILD_IMAGE", dockerfile)
        self.assertIn("COPY --from=uv /uv /uvx /bin/", dockerfile)
        first_from = dockerfile.index("FROM ")
        for argument in (
            "ARG UV_IMAGE",
            "ARG PYTHON_BUILD_IMAGE",
            "ARG PYTHON_RUNTIME_IMAGE",
        ):
            self.assertLess(dockerfile.index(argument), first_from)
        self.assertEqual(dockerfile.count("@sha256:"), 3)
        self.assertIn("uv sync --frozen --no-dev --no-editable", dockerfile)
        self.assertIn("COPY contracts ./contracts", dockerfile)
        self.assertIn("COPY edge ./edge", dockerfile)
        self.assertIn("USER 65532:65532", dockerfile)
        self.assertIn(
            '"edge.live:create_live_app", "--factory"',
            dockerfile,
        )
        self.assertNotIn("COPY . ", dockerfile)
        self.assertNotIn(".platform-operator", dockerfile)
        self.assertEqual(build.count("@sha256:"), 4)
        self.assertNotIn(":latest", build)
        self.assertIn("--tag=${_IMAGE}", build)
        self.assertIn("source-revision-required", build)
        self.assertTrue(upload_allowlist.startswith("**\n"))
        for allowed in (
            "!pyproject.toml",
            "!uv.lock",
            "!contracts/__init__.py",
            "!contracts/validation.py",
            "!contracts/schemas/**",
            "!edge/*.py",
            "!edge/catalogue.css",
            "!edge/catalogue.js",
            "!infrastructure/__init__.py",
            "!infrastructure/member_directory.py",
            "!infrastructure/images/shared-edge/Dockerfile",
            "!infrastructure/images/shared-edge/cloudbuild.yaml",
        ):
            self.assertIn(allowed, upload_allowlist.splitlines())
        for prohibited in (".platform-operator", ".git/", ".env", "credentials"):
            self.assertNotIn(f"!{prohibited}", upload_allowlist)

    def test_settings_bind_exact_revision_generation_project_and_operator(self) -> None:
        settings = LiveRuntimeSettings.from_environment(_environment())

        self.assertEqual(settings.project_id, "comfforts-platform-non-prod")
        self.assertEqual(settings.environment, "staging")
        self.assertEqual(settings.project_number, "455651441682")
        self.assertEqual(settings.external_origin, "https://apps-staging.comfforts.com")
        self.assertEqual(settings.generation_object_generation, 17)
        self.assertEqual(settings.key_id, "kms-1")
        runtime = settings.runtime_configuration()
        self.assertEqual(runtime.source_revision, "a" * 40)
        self.assertEqual(runtime.environment, "staging")
        self.assertEqual(runtime.generation_digest, "sha256:" + "2" * 64)

    def test_settings_accept_only_the_reviewed_deployment_contexts(self) -> None:
        """Resolve the fixed label from both literals and verify the reviewed issuer."""

        for environment, hostname, authority, label in (
            ("staging", "apps-staging.comfforts.com", "candidate", "Staging — Testing Candidate"),
            ("staging", "apps-staging.comfforts.com", "accepted", "Staging — Release Candidate"),
            ("production", "apps.comfforts.com", "accepted", "Production"),
        ):
            with self.subTest(environment=environment, authority=authority):
                settings = LiveRuntimeSettings.from_environment({
                    **_environment(),
                    "APP_PLATFORM_ENVIRONMENT": environment,
                    "APP_PLATFORM_ISSUER": f"https://{hostname}/_platform",
                    "APP_PLATFORM_SOURCE_AUTHORITY": authority,
                })
                self.assertEqual(settings.source_authority, authority)
                self.assertEqual(settings.runtime_configuration().deployment_context_label, label)

    def test_settings_reject_missing_unknown_or_conflicting_deployment_context(self) -> None:
        """Fail before composition for an invalid pair or a mismatched hostname."""

        production = {
            **_environment(),
            "APP_PLATFORM_ENVIRONMENT": "production",
            "APP_PLATFORM_ISSUER": "https://apps.comfforts.com/_platform",
        }
        for case, environment in (
            ("missing authority", {key: value for key, value in production.items()
                                   if key != "APP_PLATFORM_SOURCE_AUTHORITY"}),
            ("missing environment", {key: value for key, value in production.items()
                                     if key != "APP_PLATFORM_ENVIRONMENT"}),
            ("unknown authority", {**production, "APP_PLATFORM_SOURCE_AUTHORITY": "release"}),
            ("unknown environment", {**production, "APP_PLATFORM_ENVIRONMENT": "preview"}),
            ("production candidate", {**production, "APP_PLATFORM_SOURCE_AUTHORITY": "candidate"}),
            ("staging on production hostname", {**production, "APP_PLATFORM_ENVIRONMENT": "staging"}),
            ("production on staging hostname", {
                **production, "APP_PLATFORM_ISSUER": _environment()["APP_PLATFORM_ISSUER"],
            }),
        ):
            with self.subTest(case=case), self.assertRaises(LiveConfigurationError):
                LiveRuntimeSettings.from_environment(environment)

    def test_settings_fail_closed_for_missing_or_cross_project_values(self) -> None:
        cases = []
        missing = _environment()
        del missing["APP_PLATFORM_OPERATOR_SUBJECT"]
        cases.append(missing)
        wrong_secret_project = _environment()
        wrong_secret_project["APP_PLATFORM_OAUTH_CLIENT_SECRET_VERSION"] = (
            "projects/other-platform/secrets/app-platform-edge-oauth/versions/3"
        )
        cases.append(wrong_secret_project)
        wrong_issuer = _environment()
        wrong_issuer["APP_PLATFORM_OPERATOR_ISSUER"] = "https://issuer.example.invalid"
        cases.append(wrong_issuer)

        for environment in cases:
            with self.subTest(environment=environment), self.assertRaises(
                LiveConfigurationError
            ):
                LiveRuntimeSettings.from_environment(environment)

    def test_secret_access_uses_exact_version_and_crc_without_echoing_payload(self) -> None:
        version = _environment()["APP_PLATFORM_OAUTH_CLIENT_SECRET_VERSION"]
        session = _Session(_Response(b"private-oauth-secret"))

        secret = access_oauth_client_secret(version, session)

        self.assertEqual(secret, "private-oauth-secret")
        self.assertEqual(
            session.requests,
            [
                (
                    "https://secretmanager.googleapis.com/v1/"
                    f"{version}:access",
                    20,
                )
            ],
        )
        failing = _Session(_Response(b"private-oauth-secret", crc=1))
        with self.assertRaises(LiveConfigurationError) as captured:
            access_oauth_client_secret(version, failing)
        self.assertEqual(str(captured.exception), "OAUTH_SECRET_ACCESS_FAILED")
        self.assertNotIn("private-oauth-secret", str(captured.exception))

    def test_live_factory_composes_production_adapters_without_io(self) -> None:
        settings = LiveRuntimeSettings.from_environment(_environment())
        http = httpx.AsyncClient()
        try:
            app = build_live_app(
                settings,
                LiveClients(
                    storage=object(),
                    firestore=object(),
                    member_firestore=object(),
                    cloud_run=object(),
                    kms=object(),
                    auth_request=object(),
                    edge_caller_credentials=object(),
                    http=http,
                ),
                "private-oauth-secret",
            )
        finally:
            asyncio.run(http.aclose())

        self.assertTrue(callable(app))

    def test_edge_caller_credentials_are_exact_short_lived_impersonation(self) -> None:
        settings = LiveRuntimeSettings.from_environment(_environment())
        source_credentials = AnonymousCredentials()

        credentials = create_edge_caller_credentials(
            settings,
            source_credentials=source_credentials,
        )

        self.assertIsInstance(credentials._source_credentials, AnonymousCredentials)
        self.assertEqual(
            credentials._target_principal,
            "app-platform-edge-caller@"
            "comfforts-platform-non-prod.iam.gserviceaccount.com",
        )
        self.assertEqual(
            credentials._target_scopes,
            ("https://www.googleapis.com/auth/cloud-platform",),
        )


if __name__ == "__main__":
    unittest.main()
