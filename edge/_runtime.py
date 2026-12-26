"""ASGI construction and request enforcement for the Shared Edge.

The process binds one immutable compiled generation and the packaged catalogue
assets at startup. It serves platform catalogue, identity, and status
endpoints, selects one registered application route, and forwards admitted HTTP
or WebSocket requests through injected adapters.
Version 1 keeps its predecessor embedded-member behavior.  Version 2 applies
explicit Identity Delivery and performs one exact current-visitor lookup for
restricted admission.  Provider failures collapse to bounded responses and
allowlisted diagnostics.  Reserved member-verification and qualification
endpoints project only an opaque reference or one coarse restricted-admission
decision to a one-use local operator callback; this module never mutates
registration or member state.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from infrastructure.member_directory import (
    CurrentMemberLookup,
    MemberRecord,
    PlatformMemberIdentity,
    member_reference,
)

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route, WebSocketRoute, request_response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from ._attachments import (
    ADAPTER_KIND,
    AttachmentResolutionRequest,
    AttachmentResolver,
)
from ._generation import (
    GenerationBinding,
    GenerationLoadError,
    GenerationSource,
    LoadedGeneration,
    load_generation,
)
from ._assertions import (
    AssertionIssuer,
    JWKS_CACHE_SECONDS,
    VerificationKeySource,
    public_key_from_jwk,
)
from ._identity import (
    Clock,
    GoogleOidc,
    IdentityStore,
    IdentityUnavailable,
    LoginFlow,
    PlatformIdentity,
    PlatformSession,
    TokenSource,
)
from ._routing import (
    RouteHandoff,
    RoutedApplicationRequest,
    is_reserved_path,
    render_catalogue,
    request_path,
    reserved_application_lifecycle,
    route_admission_mode,
    route_admission_policy,
    route_identity_delivery,
    routed_application_request,
    select_application_route,
)
from ._proxy import (
    ApplicationProxy,
    MonotonicClock,
    ProxyLimits,
    RuntimeLimitMiddleware,
    SystemMonotonicClock,
    TrustedClientClassifier,
)
from ._observability import (
    AdapterHealthRegistry,
    CompletionEventMiddleware,
    CompletionEventSink,
    CorrelationIdSource,
    OperatorAuthorizer,
    SecureCorrelationIdSource,
    SOURCE_REVISION_PATTERN,
    correlation_id,
    record_diagnostic,
    record_outcome,
    record_route,
    runtime_status_document,
)


DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
OPAQUE_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{20,256}")
SESSION_COOKIE = "__Host-comfforts-session"
FLOW_COOKIE = "__Host-comfforts-oidc"
LOGIN_PATH = "/_platform/login"
CALLBACK_PATH = "/_platform/auth/callback"
LOGOUT_PATH = "/_platform/logout"
STATUS_PATH = "/_platform/status"
MEMBER_VERIFY_PATH = "/_platform/member/verify"
MEMBER_QUALIFICATION_PATH = "/_platform/member/qualification"
CATALOGUE_STYLESHEET_FILE = Path(__file__).with_name("catalogue.css")
CATALOGUE_SCRIPT_FILE = Path(__file__).with_name("catalogue.js")
CATALOGUE_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; style-src 'self'; script-src 'self'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'none'"
)
CATALOGUE_DEPLOYMENT_LABELS = {
    ("staging", "candidate"): "Staging — Testing Candidate",
    ("staging", "accepted"): "Staging — Release Candidate",
    ("production", "accepted"): "Production",
}
SESSION_LIFETIME_SECONDS = 8 * 60 * 60
FLOW_LIFETIME_SECONDS = 10 * 60
MAX_QUERY_BYTES = 2_048
ENVIRONMENT_PATTERN = re.compile(r"[a-z][a-z0-9-]{1,31}")
MEMBER_OPERATION_PATTERN = re.compile(
    r"(?:bootstrap-owner|add|identify)"
)
APPLICATION_ID_PATTERN = re.compile(r"[a-z][a-z0-9-]{1,61}[a-z0-9]")


class _AnyMethodHttpEndpoint:
    """Keep method policy in the bounded proxy instead of the web router."""

    def __init__(self, application: ASGIApp) -> None:
        """Retain one ASGI endpoint without restricting its HTTP methods."""

        self._application = application

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Delegate one request unchanged to the bounded endpoint."""

        await self._application(scope, receive, send)


def _closed_response(status_code: int, message: str) -> PlainTextResponse:
    """Return one non-cacheable visitor-safe constant response."""

    return PlainTextResponse(
        f"{message}\n",
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@dataclass(frozen=True, slots=True)
class _CatalogueAsset:
    """One packaged catalogue asset bound to its content-versioned URL."""

    path: str
    content: bytes
    media_type: str


def _load_catalogue_asset(file: Path, media_type: str) -> _CatalogueAsset | None:
    """Read a fixed packaged file and return its exact route, or omit it if unavailable."""

    try:
        content = file.read_bytes()
    except OSError:
        return None
    if not content:
        return None
    revision = sha256(content).hexdigest()
    return _CatalogueAsset(
        path=f"/_platform/catalogue/{revision}{file.suffix}",
        content=content,
        media_type=media_type,
    )


@dataclass(frozen=True, slots=True)
class RuntimeConfiguration:
    """Non-secret process configuration accepted by the Shared Edge."""

    profile: Literal["qualification-v1"]
    source_revision: str
    environment: str | None = None
    generation_bucket: str | None = None
    generation_object: str | None = None
    generation_object_generation: int | None = None
    generation_content_digest: str | None = None
    generation_digest: str | None = None
    external_origin: str | None = None
    source_authority: str | None = None

    def __post_init__(self) -> None:
        """Validate process inputs without provider discovery or I/O."""

        if self.profile != "qualification-v1":
            raise ValueError(f"unsupported runtime profile: {self.profile}")
        if (
            not isinstance(self.source_revision, str)
            or SOURCE_REVISION_PATTERN.fullmatch(self.source_revision) is None
        ):
            raise ValueError("source revision must be a full Git object identifier")
        if self.environment is not None and (
            not isinstance(self.environment, str)
            or ENVIRONMENT_PATTERN.fullmatch(self.environment) is None
        ):
            raise ValueError("runtime environment is invalid")
        if (self.source_authority is not None or self.environment == "production") and (
            not isinstance(self.source_authority, str)
            or self.deployment_context_label is None
        ):
            raise ValueError("runtime deployment context is invalid")
        generation_values = (
            self.generation_bucket,
            self.generation_object,
            self.generation_object_generation,
            self.generation_content_digest,
            self.generation_digest,
        )
        if any(value is not None for value in generation_values) and any(
            value is None for value in generation_values
        ):
            raise ValueError("generation binding must be complete")
        if self.generation_bucket is not None:
            if not 3 <= len(self.generation_bucket) <= 63:
                raise ValueError("generation bucket is out of bounds")
            if not 1 <= len(self.generation_object or "") <= 1_024:
                raise ValueError("generation object is out of bounds")
            if (
                isinstance(self.generation_object_generation, bool)
                or not isinstance(self.generation_object_generation, int)
                or self.generation_object_generation < 1
            ):
                raise ValueError("generation object generation is invalid")
            for digest in (self.generation_content_digest, self.generation_digest):
                if not isinstance(digest, str) or DIGEST_PATTERN.fullmatch(digest) is None:
                    raise ValueError("generation digest is invalid")
        if self.external_origin is not None:
            parsed_origin = urlsplit(self.external_origin)
            if (
                parsed_origin.scheme != "https"
                or not parsed_origin.netloc
                or parsed_origin.username is not None
                or parsed_origin.password is not None
                or parsed_origin.path not in ("", "/")
                or parsed_origin.query
                or parsed_origin.fragment
                or self.external_origin.endswith("/")
            ):
                raise ValueError("external origin must be an HTTPS origin")

    @property
    def deployment_context_label(self) -> str | None:
        """Return the fixed label for the configured pair, if present."""

        return CATALOGUE_DEPLOYMENT_LABELS.get((self.environment, self.source_authority))

    def _generation_binding(self) -> GenerationBinding | None:
        """Project a complete immutable binding or report no configured generation."""

        if self.generation_bucket is None:
            return None
        return GenerationBinding(
            bucket=self.generation_bucket,
            object_name=self.generation_object or "",
            object_generation=self.generation_object_generation or 0,
            content_digest=self.generation_content_digest or "",
            generation_digest=self.generation_digest or "",
        )


@dataclass(frozen=True, slots=True)
class RuntimeAdapters:
    """Injected external behavior used by the Shared Edge."""

    generation_source: GenerationSource | None = None
    attachment_resolver: AttachmentResolver | None = None
    route_handoff: RouteHandoff | None = None
    google_oidc: GoogleOidc | None = None
    identity_store: IdentityStore | None = None
    member_lookup: CurrentMemberLookup | None = None
    clock: Clock | None = None
    token_source: TokenSource | None = None
    assertion_issuer: AssertionIssuer | None = None
    verification_key_source: VerificationKeySource | None = None
    application_proxy: ApplicationProxy | None = None
    trusted_client_classifier: TrustedClientClassifier | None = None
    monotonic_clock: MonotonicClock | None = None
    proxy_limits: ProxyLimits | None = None
    operator_authorizer: OperatorAuthorizer | None = None
    correlation_ids: CorrelationIdSource | None = None
    completion_events: CompletionEventSink | None = None


def _single_query_value(request: Request, name: str) -> str | None:
    """Return one bounded ASCII query value and reject ambiguity or malformed input."""

    raw_query = request.scope.get("query_string", b"")
    if not isinstance(raw_query, bytes) or len(raw_query) > MAX_QUERY_BYTES:
        return None
    try:
        pairs = parse_qsl(
            raw_query.decode("ascii"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=8,
        )
    except (UnicodeDecodeError, ValueError):
        return None
    values = [value for key, value in pairs if key == name]
    return values[0] if len(values) == 1 else None


def _cookie_value(request: Request, name: str) -> str | None:
    """Return one bounded opaque cookie value without decoding visitor material."""

    header = request.headers.get("cookie")
    if header is None or len(header) > 4_096:
        return None
    values = []
    for item in header.split(";"):
        key, separator, value = item.strip().partition("=")
        if separator and key == name:
            values.append(value)
    if len(values) != 1 or OPAQUE_TOKEN_PATTERN.fullmatch(values[0]) is None:
        return None
    return values[0]


def _set_opaque_cookie(
    response: Response,
    name: str,
    value: str,
    max_age: int,
) -> None:
    """Set one host-only secure opaque cookie for an absolute bounded lifetime."""

    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def _clear_opaque_cookie(response: Response, name: str) -> None:
    """Expire one platform cookie using the same security and path attributes."""

    response.delete_cookie(
        name,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def _validated_return_to(
    configuration: dict[str, object],
    value: str,
) -> str | None:
    """Accept only a local canonical route that the active generation can serve."""

    if len(value.encode("utf-8")) > 4_096:
        return None
    parsed = urlsplit(value)
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.fragment
        or not parsed.path.startswith("/")
        or parsed.path.startswith("//")
        or len(parsed.query.encode("utf-8")) > MAX_QUERY_BYTES
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        return None
    canonical_path = request_path(
        {
            "path": parsed.path,
            "raw_path": parsed.path.encode("utf-8"),
        }
    )
    if canonical_path is None:
        return None
    if canonical_path != "/":
        if canonical_path not in {STATUS_PATH, MEMBER_VERIFY_PATH} and is_reserved_path(
            configuration,
            canonical_path,
        ):
            return None
        if (
            canonical_path not in {STATUS_PATH, MEMBER_VERIFY_PATH}
            and select_application_route(configuration, canonical_path) is None
        ):
            return None
    return value


def _member_verification_return_to(request: Request) -> str | None:
    """Validate and reproduce the exact member-verification request path.

    The value is used only as a local login return location.  It binds the
    environment-independent browser challenge, operation, and loopback port
    while preventing an arbitrary redirect target.
    """

    callback_port = _single_query_value(request, "callback_port")
    challenge = _single_query_value(request, "challenge")
    operation = _single_query_value(request, "operation")
    try:
        port = int(callback_port or "")
    except ValueError:
        return None
    if (
        not 1_024 <= port <= 65_535
        or challenge is None
        or OPAQUE_TOKEN_PATTERN.fullmatch(challenge) is None
        or operation is None
        or MEMBER_OPERATION_PATTERN.fullmatch(operation) is None
    ):
        return None
    return MEMBER_VERIFY_PATH + "?" + urlencode(
        {
            "callback_port": str(port),
            "challenge": challenge,
            "operation": operation,
        }
    )


def _member_qualification_values(
    request: Request,
) -> tuple[str, int, str] | None:
    """Validate one route-bound loopback admission qualification request.

    The caller supplies only an application identifier, an ephemeral loopback
    port, and a challenge.  The current browser session and active generation
    remain server-side, and the callback later receives only a boolean admission
    result for that exact application.
    """

    raw_query = request.scope.get("query_string", b"")
    if not isinstance(raw_query, bytes) or len(raw_query) > MAX_QUERY_BYTES:
        return None
    try:
        pairs = parse_qsl(
            raw_query.decode("ascii"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=3,
        )
    except (UnicodeDecodeError, ValueError):
        return None
    values = {key: value for key, value in pairs}
    if len(pairs) != 3 or set(values) != {
        "application_id",
        "callback_port",
        "challenge",
    }:
        return None
    try:
        port = int(values["callback_port"])
    except ValueError:
        return None
    if (
        APPLICATION_ID_PATTERN.fullmatch(values["application_id"]) is None
        or not 1_024 <= port <= 65_535
        or OPAQUE_TOKEN_PATTERN.fullmatch(values["challenge"]) is None
    ):
        return None
    return values["application_id"], port, values["challenge"]


def _identity_ready(
    runtime_configuration: RuntimeConfiguration,
    adapters: RuntimeAdapters,
) -> bool:
    """Report whether every adapter required to start or complete login is bound."""

    return (
        runtime_configuration.external_origin is not None
        and adapters.google_oidc is not None
        and adapters.identity_store is not None
        and adapters.clock is not None
        and adapters.token_source is not None
    )


def _valid_google_authorization_url(value: str) -> bool:
    """Accept only an HTTPS Google authorization URL without embedded credentials."""

    parsed = urlsplit(value)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "accounts.google.com"
        and parsed.username is None
        and parsed.password is None
        and bool(parsed.query)
        and not parsed.fragment
    )


async def _session_identity(
    request: Request | WebSocket,
    adapters: RuntimeAdapters,
    health: AdapterHealthRegistry,
) -> tuple[PlatformIdentity | None, bool]:
    """Resolve one opaque session and separately report store availability.

    Missing, unknown, or expired sessions yield no identity.  An expired record
    is deleted best-effort.  Store or clock unavailability never fabricates an
    identity and is reflected through coarse adapter health only.
    """

    session_id = _cookie_value(request, SESSION_COOKIE)
    if session_id is None:
        return None, True
    if adapters.identity_store is None or adapters.clock is None:
        return None, False
    try:
        session = await adapters.identity_store.get_session(session_id)
    except IdentityUnavailable:
        health.observe("session_store", available=False)
        return None, False
    except Exception:
        health.observe("session_store", available=False)
        return None, False
    health.observe("session_store", available=True)
    if session is None:
        return None, True
    if session.expires_at <= adapters.clock.now():
        try:
            await adapters.identity_store.delete_session(session_id)
        except Exception:
            pass
        return None, True
    return session.identity, True


async def _resolved_request(
    routed_request: RoutedApplicationRequest,
    adapters: RuntimeAdapters,
    health: AdapterHealthRegistry,
) -> RoutedApplicationRequest | None:
    """Resolve one attachment through its exact declared adapter.

    The contract-test adapter is retained unchanged for deterministic tests.
    Missing, unsupported, or failing provider resolution returns ``None`` and
    never selects a fallback target.
    """

    if routed_request.adapter_kind == ADAPTER_KIND:
        if adapters.attachment_resolver is None:
            return None
        try:
            resolved_attachment = await adapters.attachment_resolver.resolve(
                AttachmentResolutionRequest(
                    adapter_kind=routed_request.adapter_kind,
                    resource_reference=routed_request.resource_reference,
                    owner_application_id=(
                        routed_request.attachment_owner_application_id
                    ),
                    audience=routed_request.identity_audience,
                )
            )
        except Exception:
            health.observe("attachment_resolver", available=False)
            return None
        health.observe("attachment_resolver", available=True)
        return replace(
            routed_request,
            resolved_attachment=resolved_attachment,
        )
    if routed_request.adapter_kind == "contract-test-v1":
        return routed_request
    return None


async def _asserted_request(
    routed_request: RoutedApplicationRequest,
    identity: PlatformIdentity | None,
    admission_mode: str,
    identity_delivery: str | None,
    contract_version: int,
    platform_member: bool,
    adapters: RuntimeAdapters,
    health: AdapterHealthRegistry,
    request_correlation_id: str | None,
) -> RoutedApplicationRequest | None:
    """Attach only the identity context authorized by the active generation.

    Version 1 retains its implicit compatibility behavior.  Version 2 ``none``
    never emits an assertion, ``optional`` may remain anonymous on signing
    failure, and ``required`` fails closed.  Only a successful restricted
    current-member lookup can request the positive membership projection.
    """

    if contract_version == 2 and identity_delivery == "none":
        return routed_request
    if identity is None:
        return routed_request
    optional_delivery = (
        admission_mode == "public"
        and (contract_version == 1 or identity_delivery == "optional")
    )
    if (
        routed_request.identity_audience is None
        or adapters.assertion_issuer is None
    ):
        return routed_request if optional_delivery else None
    try:
        assertion = await adapters.assertion_issuer.issue(
            identity,
            routed_request.identity_audience,
            request_correlation_id,
            contract_version=contract_version,
            platform_member=platform_member,
        )
    except Exception:
        health.observe("assertion_issuer", available=False)
        return routed_request if optional_delivery else None
    health.observe("assertion_issuer", available=True)
    return replace(
        routed_request,
        verified_identity_assertion=assertion,
    )


async def _current_member_is_active(
    identity: PlatformIdentity,
    runtime_configuration: RuntimeConfiguration,
    adapters: RuntimeAdapters,
    health: AdapterHealthRegistry,
    scope: Scope,
) -> bool:
    """Resolve only the current visitor and collapse every unsafe result to deny.

    Missing and suspended records are ordinary denials.  A missing adapter,
    missing environment binding, provider failure, or malformed record records
    one constant non-sensitive diagnostic and returns the same visitor-facing
    denial.  No member key or provider detail is retained in completion events.
    """

    if runtime_configuration.environment is None or adapters.member_lookup is None:
        health.observe("member_directory", available=False)
        record_diagnostic(scope, "MEMBER_DIRECTORY_LOOKUP_FAILED")
        return False
    try:
        lookup_identity = PlatformMemberIdentity(identity.issuer, identity.subject)
        record = await adapters.member_lookup.lookup_current_member(
            runtime_configuration.environment,
            lookup_identity,
        )
        if record is not None and (
            not isinstance(record, MemberRecord)
            or record.member_reference
            != member_reference(runtime_configuration.environment, lookup_identity)
        ):
            raise ValueError("member lookup returned an inconsistent record")
    except Exception:
        health.observe("member_directory", available=False)
        record_diagnostic(scope, "MEMBER_DIRECTORY_LOOKUP_FAILED")
        return False
    health.observe("member_directory", available=True)
    return record is not None and record.lifecycle == "active"


def create_app(
    runtime_configuration: RuntimeConfiguration,
    adapters: RuntimeAdapters,
) -> ASGIApp:
    """Compose the bounded ASGI pipeline without opening a socket or performing I/O.

    Startup binds the configured generation and reads both catalogue assets
    once. Provider access uses the injected adapters. Missing assets leave a
    usable HTML catalogue.
    """
    active_generation: LoadedGeneration | None = None
    catalogue_assets: dict[str, _CatalogueAsset] | None = None
    catalogue_stylesheet_path: str | None = None
    catalogue_script_path: str | None = None
    health = AdapterHealthRegistry(
        {
            "application_proxy": adapters.application_proxy is not None,
            "assertion_issuer": adapters.assertion_issuer is not None,
            "attachment_resolver": adapters.attachment_resolver is not None,
            "completion_events": adapters.completion_events is not None,
            "generation_source": adapters.generation_source is not None,
            "identity_provider": adapters.google_oidc is not None,
            "member_directory": adapters.member_lookup is not None,
            "operator_authorization": adapters.operator_authorizer is not None,
            "session_store": adapters.identity_store is not None,
            "verification_keys": adapters.verification_key_source is not None,
        }
    )

    @asynccontextmanager
    async def lifespan(_: Starlette):
        """Bind the immutable generation and its process-local presentation at startup."""

        nonlocal active_generation, catalogue_assets
        nonlocal catalogue_stylesheet_path, catalogue_script_path
        binding = runtime_configuration._generation_binding()
        if binding is not None and active_generation is None:
            if adapters.generation_source is None:
                raise RuntimeError("generation startup failed: GENERATION_SOURCE_UNAVAILABLE")
            try:
                active_generation = await load_generation(
                    binding,
                    adapters.generation_source,
                )
            except GenerationLoadError as error:
                health.observe("generation_source", available=False)
                raise RuntimeError(f"generation startup failed: {error.code}") from None
            health.observe("generation_source", available=True)
        if catalogue_assets is None:
            stylesheet = _load_catalogue_asset(CATALOGUE_STYLESHEET_FILE, "text/css")
            script = _load_catalogue_asset(CATALOGUE_SCRIPT_FILE, "text/javascript")
            catalogue_stylesheet_path = stylesheet.path if stylesheet else None
            catalogue_script_path = script.path if script else None
            catalogue_assets = {
                asset.path: asset for asset in (stylesheet, script) if asset is not None
            }
        yield

    async def unavailable(request: Request) -> Response:
        """Serve one HTTP request through platform endpoints and routed admission."""

        if active_generation is None:
            return _closed_response(503, "platform unavailable")
        path = request_path(request.scope)
        if path is None:
            return _closed_response(400, "invalid request")
        catalogue_asset = catalogue_assets.get(path) if catalogue_assets else None
        identity_ready = _identity_ready(runtime_configuration, adapters)

        if path == STATUS_PATH:
            if request.method != "GET":
                return _closed_response(405, "method not allowed")
            identity, identity_store_available = await _session_identity(
                request,
                adapters,
                health,
            )
            if not identity_store_available:
                return _closed_response(503, "status unavailable")
            if adapters.operator_authorizer is None:
                return _closed_response(503, "status unavailable")
            try:
                authorized = await adapters.operator_authorizer.authorized(
                    request,
                    identity,
                )
            except Exception:
                health.observe("operator_authorization", available=False)
                return _closed_response(503, "status unavailable")
            health.observe("operator_authorization", available=True)
            if not authorized:
                return _closed_response(403, "forbidden")
            payload = json.dumps(
                runtime_status_document(
                    source_revision=runtime_configuration.source_revision,
                    generation=active_generation,
                    health=health,
                ),
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("ascii")
            return Response(
                payload,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )

        if path in {LOGIN_PATH, CALLBACK_PATH, LOGOUT_PATH, MEMBER_VERIFY_PATH}:
            if request.method != "GET":
                return _closed_response(405, "method not allowed")
        if path in {"/", "/.well-known/jwks.json"} or catalogue_asset is not None:
            if request.method not in {"GET", "HEAD"}:
                return _closed_response(405, "method not allowed")

        if path == LOGIN_PATH:
            if not identity_ready:
                return _closed_response(503, "identity unavailable")
            return_to = _single_query_value(request, "return_to")
            if return_to is None:
                return_to = "/"
            return_to = _validated_return_to(
                active_generation.configuration,
                return_to,
            )
            if return_to is None:
                return _closed_response(400, "invalid return location")
            assert adapters.token_source is not None
            assert adapters.clock is not None
            assert adapters.identity_store is not None
            assert adapters.google_oidc is not None
            flow_id = adapters.token_source.token(32)
            state = adapters.token_source.token(32)
            nonce = adapters.token_source.token(32)
            code_verifier = adapters.token_source.token(48)
            flow = LoginFlow(
                state=state,
                nonce=nonce,
                code_verifier=code_verifier,
                return_to=return_to,
                expires_at=adapters.clock.now() + FLOW_LIFETIME_SECONDS,
            )
            redirect_uri = f"{runtime_configuration.external_origin}{CALLBACK_PATH}"
            try:
                await adapters.identity_store.put_flow(flow_id, flow)
            except Exception:
                health.observe("session_store", available=False)
                record_diagnostic(
                    request.scope,
                    "IDENTITY_STORE_LOGIN_FLOW_WRITE_FAILED",
                )
                return _closed_response(503, "identity unavailable")
            health.observe("session_store", available=True)
            try:
                provider_url = await adapters.google_oidc.authorization_url(
                    redirect_uri=redirect_uri,
                    state=state,
                    nonce=nonce,
                    code_verifier=code_verifier,
                )
                if not _valid_google_authorization_url(provider_url):
                    raise IdentityUnavailable("identity provider unavailable")
            except Exception:
                health.observe("identity_provider", available=False)
                record_diagnostic(
                    request.scope,
                    "IDENTITY_PROVIDER_AUTHORIZATION_FAILED",
                )
                return _closed_response(503, "identity unavailable")
            health.observe("identity_provider", available=True)
            response = RedirectResponse(provider_url, status_code=303)
            response.headers["Cache-Control"] = "no-store"
            _set_opaque_cookie(response, FLOW_COOKIE, flow_id, FLOW_LIFETIME_SECONDS)
            return response

        if path == CALLBACK_PATH:
            if not identity_ready:
                return _closed_response(503, "identity unavailable")
            state = _single_query_value(request, "state")
            code = _single_query_value(request, "code")
            flow_id = _cookie_value(request, FLOW_COOKIE)
            if state is None or code is None or flow_id is None:
                return _closed_response(400, "invalid identity response")
            assert adapters.identity_store is not None
            assert adapters.clock is not None
            assert adapters.google_oidc is not None
            assert adapters.token_source is not None
            try:
                flow = await adapters.identity_store.consume_flow(flow_id)
            except Exception:
                health.observe("session_store", available=False)
                record_diagnostic(
                    request.scope,
                    "IDENTITY_STORE_LOGIN_FLOW_READ_FAILED",
                )
                return _closed_response(503, "identity unavailable")
            health.observe("session_store", available=True)
            if (
                flow is None
                or flow.state != state
                or flow.expires_at <= adapters.clock.now()
            ):
                return _closed_response(400, "invalid identity response")
            return_to = _validated_return_to(
                active_generation.configuration,
                flow.return_to,
            )
            if return_to is None:
                return _closed_response(400, "invalid identity response")
            try:
                identity = await adapters.google_oidc.authenticate(
                    code=code,
                    redirect_uri=(
                        f"{runtime_configuration.external_origin}{CALLBACK_PATH}"
                    ),
                    nonce=flow.nonce,
                    code_verifier=flow.code_verifier,
                )
            except Exception:
                health.observe("identity_provider", available=False)
                record_diagnostic(
                    request.scope,
                    "IDENTITY_PROVIDER_CALLBACK_FAILED",
                )
                return _closed_response(503, "identity unavailable")
            health.observe("identity_provider", available=True)
            session_id = adapters.token_source.token(32)
            try:
                await adapters.identity_store.put_session(
                    session_id,
                    PlatformSession(
                        identity=identity,
                        expires_at=adapters.clock.now() + SESSION_LIFETIME_SECONDS,
                    ),
                )
            except Exception:
                health.observe("session_store", available=False)
                record_diagnostic(
                    request.scope,
                    "IDENTITY_STORE_SESSION_WRITE_FAILED",
                )
                return _closed_response(503, "identity unavailable")
            health.observe("session_store", available=True)
            response = RedirectResponse(return_to, status_code=303)
            response.headers["Cache-Control"] = "no-store"
            _clear_opaque_cookie(response, FLOW_COOKIE)
            _set_opaque_cookie(
                response,
                SESSION_COOKIE,
                session_id,
                SESSION_LIFETIME_SECONDS,
            )
            return response

        if path == MEMBER_VERIFY_PATH:
            if runtime_configuration.environment is None:
                return _closed_response(503, "identity unavailable")
            return_to = _member_verification_return_to(request)
            if return_to is None:
                return _closed_response(400, "invalid member verification")
            identity, identity_store_available = await _session_identity(
                request,
                adapters,
                health,
            )
            if identity is None:
                if not identity_ready or not identity_store_available:
                    return _closed_response(503, "identity unavailable")
                return RedirectResponse(
                    LOGIN_PATH + "?" + urlencode({"return_to": return_to}),
                    status_code=303,
                    headers={"Cache-Control": "no-store"},
                )
            callback_port = _single_query_value(request, "callback_port")
            challenge = _single_query_value(request, "challenge")
            operation = _single_query_value(request, "operation")
            assert callback_port is not None
            assert challenge is not None
            assert operation is not None
            try:
                reference = member_reference(
                    runtime_configuration.environment,
                    PlatformMemberIdentity(identity.issuer, identity.subject),
                )
            except Exception:
                record_diagnostic(
                    request.scope,
                    "MEMBER_VISITOR_REFERENCE_FAILED",
                )
                return _closed_response(503, "identity unavailable")
            callback_url = "http://127.0.0.1:" + callback_port + "/?" + urlencode(
                {
                    "challenge": challenge,
                    "environment": runtime_configuration.environment,
                    "member_reference": reference,
                    "operation": operation,
                }
            )
            return RedirectResponse(
                callback_url,
                status_code=303,
                headers={"Cache-Control": "no-store"},
            )

        if path == MEMBER_QUALIFICATION_PATH:
            values = _member_qualification_values(request)
            if values is None or runtime_configuration.environment is None:
                return _closed_response(400, "invalid member qualification")
            application_id, callback_port, challenge = values
            if (
                active_generation.configuration.get("contract_version") != 2
                or route_admission_mode(
                    active_generation.configuration,
                    application_id,
                )
                != "restricted"
                or route_identity_delivery(
                    active_generation.configuration,
                    application_id,
                )
                != "required"
            ):
                return _closed_response(400, "invalid member qualification")
            identity, identity_store_available = await _session_identity(
                request,
                adapters,
                health,
            )
            if identity is None:
                if not identity_ready or not identity_store_available:
                    return _closed_response(503, "identity unavailable")
                return _closed_response(401, "authentication required")
            admitted = await _current_member_is_active(
                identity,
                runtime_configuration,
                adapters,
                health,
                request.scope,
            )
            if health.snapshot()["member_directory"] != "available":
                return _closed_response(503, "member directory unavailable")
            callback_url = (
                f"http://127.0.0.1:{callback_port}/?"
                + urlencode(
                    {
                        "admitted": "true" if admitted else "false",
                        "application_id": application_id,
                        "challenge": challenge,
                    }
                )
            )
            return RedirectResponse(
                callback_url,
                status_code=303,
                headers={"Cache-Control": "no-store"},
            )

        if path == LOGOUT_PATH:
            return_to = _single_query_value(request, "return_to")
            if return_to is None:
                return_to = "/"
            return_to = _validated_return_to(
                active_generation.configuration,
                return_to,
            )
            if return_to is None:
                return _closed_response(400, "invalid return location")
            session_id = _cookie_value(request, SESSION_COOKIE)
            if session_id is not None and adapters.identity_store is not None:
                try:
                    await adapters.identity_store.delete_session(session_id)
                except Exception:
                    health.observe("session_store", available=False)
                    record_diagnostic(
                        request.scope,
                        "IDENTITY_STORE_SESSION_DELETE_FAILED",
                    )
                    return _closed_response(503, "identity unavailable")
                try:
                    retained_session = await adapters.identity_store.get_session(
                        session_id
                    )
                except Exception:
                    retained_session = object()
                if retained_session is not None:
                    health.observe("session_store", available=False)
                    record_diagnostic(
                        request.scope,
                        "IDENTITY_STORE_SESSION_DELETE_READBACK_FAILED",
                    )
                    return _closed_response(503, "identity unavailable")
                health.observe("session_store", available=True)
            response = RedirectResponse(return_to, status_code=303)
            response.headers["Cache-Control"] = "no-store"
            _clear_opaque_cookie(response, SESSION_COOKIE)
            return response

        if path == "/.well-known/jwks.json":
            if adapters.verification_key_source is None:
                return _closed_response(503, "verification keys unavailable")
            try:
                keys = await adapters.verification_key_source.verification_keys()
                if not 1 <= len(keys) <= 3:
                    raise ValueError("invalid verification key set")
                key_ids: set[str] = set()
                for key in keys:
                    public_key_from_jwk(key)
                    if key["kid"] in key_ids:
                        raise ValueError("duplicate verification key identifier")
                    key_ids.add(key["kid"])
                payload = json.dumps(
                    {"keys": list(keys)},
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            except Exception:
                health.observe("verification_keys", available=False)
                return _closed_response(503, "verification keys unavailable")
            health.observe("verification_keys", available=True)
            return Response(
                payload,
                media_type="application/json",
                headers={"Cache-Control": f"public, max-age={JWKS_CACHE_SECONDS}"},
            )

        if path == "/":
            return HTMLResponse(
                render_catalogue(
                    active_generation.configuration,
                    stylesheet_path=catalogue_stylesheet_path,
                    script_path=catalogue_script_path,
                    deployment_context_label=runtime_configuration.deployment_context_label,
                ),
                headers={
                    "Cache-Control": "no-store",
                    "Content-Security-Policy": CATALOGUE_CONTENT_SECURITY_POLICY,
                    "X-Content-Type-Options": "nosniff",
                },
            )
        if catalogue_asset is not None:
            return Response(
                b"" if request.method == "HEAD" else catalogue_asset.content,
                media_type=catalogue_asset.media_type,
                headers={
                    "Cache-Control": "public, max-age=31536000, immutable",
                    "Content-Length": str(len(catalogue_asset.content)),
                    "X-Content-Type-Options": "nosniff",
                },
            )
        if is_reserved_path(active_generation.configuration, path):
            return _closed_response(404, "not found")
        route = select_application_route(active_generation.configuration, path)
        if route is None:
            lifecycle = reserved_application_lifecycle(
                active_generation.configuration,
                path,
            )
            if lifecycle == "suspended":
                return _closed_response(503, "temporarily unavailable")
            if lifecycle == "retired":
                return _closed_response(410, "permanently removed")
            return _closed_response(404, "not found")
        admission_mode = route_admission_mode(
            active_generation.configuration,
            route["application_id"],
        )
        identity_delivery = route_identity_delivery(
            active_generation.configuration,
            route["application_id"],
        )
        contract_version = active_generation.configuration["contract_version"]
        if admission_mode is None or (
            contract_version == 2 and identity_delivery is None
        ):
            return _closed_response(503, "platform unavailable")
        if contract_version == 2 and identity_delivery == "none":
            identity, identity_store_available = None, True
        else:
            identity, identity_store_available = await _session_identity(
                request,
                adapters,
                health,
            )
        if admission_mode != "public" and identity is None:
            if not identity_ready or not identity_store_available:
                return _closed_response(503, "identity unavailable")
            return_to = path
            raw_query = request.scope.get("query_string", b"")
            if isinstance(raw_query, bytes) and raw_query:
                try:
                    return_to += "?" + raw_query.decode("ascii")
                except UnicodeDecodeError:
                    return _closed_response(400, "invalid request")
            login_location = LOGIN_PATH + "?" + urlencode({"return_to": return_to})
            response = RedirectResponse(login_location, status_code=303)
            response.headers["Cache-Control"] = "no-store"
            return response
        platform_member = False
        if admission_mode == "restricted" and identity is not None:
            if contract_version == 2:
                platform_member = await _current_member_is_active(
                    identity,
                    runtime_configuration,
                    adapters,
                    health,
                    request.scope,
                )
                if not platform_member:
                    return _closed_response(403, "forbidden")
            else:
                policy = route_admission_policy(
                    active_generation.configuration,
                    route["application_id"],
                )
                members = policy.get("members", []) if policy is not None else []
                if not any(
                    member.get("issuer") == identity.issuer
                    and member.get("subject") == identity.subject
                    for member in members
                ):
                    return _closed_response(403, "forbidden")
        routed_request = routed_application_request(
            route,
            path,
            request.scope.get("query_string", b""),
        )
        if routed_request is None:
            return _closed_response(404, "not found")
        record_route(
            request.scope,
            routed_request.application_id,
            routed_request.attachment_id,
        )
        routed_request = await _resolved_request(
            routed_request,
            adapters,
            health,
        )
        if routed_request is None:
            return _closed_response(503, "application attachment unavailable")
        routed_request = await _asserted_request(
            routed_request,
            identity,
            admission_mode,
            identity_delivery,
            contract_version,
            platform_member,
            adapters,
            health,
            correlation_id(request.scope),
        )
        if routed_request is None:
            return _closed_response(503, "identity assertion unavailable")
        if adapters.route_handoff is not None:
            try:
                await adapters.route_handoff.dispatch(routed_request)
            except Exception:
                pass
        if (
            routed_request.resolved_attachment is not None
            and adapters.application_proxy is not None
        ):
            try:
                response = await adapters.application_proxy.forward_http(
                    request,
                    routed_request,
                )
            except Exception:
                health.observe("application_proxy", available=False)
                record_outcome(request.scope, "dependency_unavailable")
                return _closed_response(503, "application unavailable")
            health.observe("application_proxy", available=True)
            return response
        return _closed_response(503, "application forwarding unavailable")

    async def websocket_application(websocket: WebSocket) -> None:
        """Admit and forward one WebSocket using the same generation and identity rules."""

        if active_generation is None:
            await websocket.close(code=1013, reason="platform unavailable")
            return
        path = request_path(websocket.scope)
        if path is None:
            await websocket.close(code=4400, reason="invalid request")
            return
        if path == "/" or is_reserved_path(active_generation.configuration, path):
            await websocket.close(code=4404, reason="not found")
            return
        route = select_application_route(active_generation.configuration, path)
        if route is None:
            await websocket.close(code=4404, reason="not found")
            return
        admission_mode = route_admission_mode(
            active_generation.configuration,
            route["application_id"],
        )
        identity_delivery = route_identity_delivery(
            active_generation.configuration,
            route["application_id"],
        )
        contract_version = active_generation.configuration["contract_version"]
        if admission_mode is None or (
            contract_version == 2 and identity_delivery is None
        ):
            await websocket.close(code=1013, reason="platform unavailable")
            return
        if contract_version == 2 and identity_delivery == "none":
            identity, identity_store_available = None, True
        else:
            identity, identity_store_available = await _session_identity(
                websocket,
                adapters,
                health,
            )
        if admission_mode != "public" and identity is None:
            close_code = (
                4401
                if _identity_ready(runtime_configuration, adapters)
                and identity_store_available
                else 1013
            )
            await websocket.close(
                code=close_code,
                reason=(
                    "authentication required"
                    if close_code == 4401
                    else "identity unavailable"
                ),
            )
            return
        platform_member = False
        if admission_mode == "restricted" and identity is not None:
            if contract_version == 2:
                platform_member = await _current_member_is_active(
                    identity,
                    runtime_configuration,
                    adapters,
                    health,
                    websocket.scope,
                )
                if not platform_member:
                    await websocket.close(code=4403, reason="forbidden")
                    return
            else:
                policy = route_admission_policy(
                    active_generation.configuration,
                    route["application_id"],
                )
                members = policy.get("members", []) if policy is not None else []
                if not any(
                    member.get("issuer") == identity.issuer
                    and member.get("subject") == identity.subject
                    for member in members
                ):
                    await websocket.close(code=4403, reason="forbidden")
                    return
        routed_request = routed_application_request(
            route,
            path,
            websocket.scope.get("query_string", b""),
        )
        if routed_request is None:
            await websocket.close(code=4404, reason="not found")
            return
        record_route(
            websocket.scope,
            routed_request.application_id,
            routed_request.attachment_id,
        )
        routed_request = await _resolved_request(
            routed_request,
            adapters,
            health,
        )
        if routed_request is None:
            await websocket.close(code=1013, reason="application unavailable")
            return
        routed_request = await _asserted_request(
            routed_request,
            identity,
            admission_mode,
            identity_delivery,
            contract_version,
            platform_member,
            adapters,
            health,
            correlation_id(websocket.scope),
        )
        if routed_request is None:
            await websocket.close(code=1013, reason="identity unavailable")
            return
        if adapters.route_handoff is not None:
            try:
                await adapters.route_handoff.dispatch(routed_request)
            except Exception:
                pass
        if (
            routed_request.resolved_attachment is None
            or adapters.application_proxy is None
        ):
            await websocket.close(code=1013, reason="application unavailable")
            return
        try:
            await adapters.application_proxy.forward_websocket(
                websocket,
                routed_request,
            )
        except Exception:
            health.observe("application_proxy", available=False)
            record_outcome(websocket.scope, "dependency_unavailable")
            try:
                await websocket.close(code=1013, reason="application unavailable")
            except RuntimeError:
                pass
            return
        health.observe("application_proxy", available=True)

    application = Starlette(
        routes=[
            Route(
                "/{path:path}",
                _AnyMethodHttpEndpoint(request_response(unavailable)),
            ),
            WebSocketRoute("/{path:path}", websocket_application),
        ],
        lifespan=lifespan,
    )
    monotonic_clock = adapters.monotonic_clock or SystemMonotonicClock()
    limited_application = RuntimeLimitMiddleware(
        application,
        limits=adapters.proxy_limits or ProxyLimits(),
        clock=monotonic_clock,
        classifier=adapters.trusted_client_classifier,
    )
    return CompletionEventMiddleware(
        limited_application,
        source_revision=runtime_configuration.source_revision,
        generation_digest=runtime_configuration.generation_digest,
        correlation_ids=adapters.correlation_ids or SecureCorrelationIdSource(),
        sink=adapters.completion_events,
        clock=monotonic_clock,
        health=health,
    )
