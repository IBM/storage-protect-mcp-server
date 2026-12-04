"""
OAuth 2.1 / OIDC-protected HTTP/SSE transport for the IBM SP MCP Server.

Activated with:
    python3 -m sp_mcp_server.main --transport http --port 8443

Token validation uses the OIDC discovery document at SP_OIDC_ISSUER.
Each request must carry:  Authorization: Bearer <OIDC access token>

Token scopes map to SP privilege tiers:
    mcp:read     → 'any'      (read-only query tools)
    mcp:operator → 'operator' + 'any'
    mcp:storage  → 'storage'  + 'any'
    mcp:policy   → 'policy'   + 'any'
    mcp:system   → 'system'   (all tools)

References:
    - docs/implement/impl-security-integrations.md § INT-2
    - docs/design/security-integrations.md
"""

import os
import re
import time
import uuid
import asyncio
import logging
from dataclasses import dataclass
from threading import RLock
from typing import Callable, FrozenSet, Iterable, Optional, Set

import anyio

from .config import PRIVILEGE_TIERS

logger = logging.getLogger(__name__)


def _normalize_sid(sid: str) -> str:
    """Normalize session/stream identifier by stripping dashes and whitespace."""
    return str(sid).strip().replace("-", "").lower()


# ── Stream Ownership & Session Context Registry (DAUTH-11 & OA-8) ────────────
@dataclass
class SSESessionContext:
    """OA-8: Active live authorization context for an SSE stream."""
    stream_id: str
    owner_sub: str
    active_privilege: str
    active_exp: float
    active_auth_model: str
    created_at: float
    last_post_at: float
    # C-2: authoritative, set-valued privileges (a token may carry several scopes).
    # active_privilege is the single highest tier and is for display/audit only.
    active_privileges: FrozenSet[str] = frozenset()

    def privileges(self) -> FrozenSet[str]:
        """Privilege classes to authorise against (never the display string alone)."""
        return self.active_privileges or frozenset({self.active_privilege})


def _as_privilege_set(privilege: str, privileges: Optional[Iterable[str]]) -> FrozenSet[str]:
    return frozenset(privileges) if privileges else frozenset({privilege})


_sse_stream_owners: dict[str, str] = {}
_sse_session_contexts: dict[str, SSESessionContext] = {}
_sse_owners_lock = RLock()


def record_stream_owner(
    session_id: str,
    oidc_subject: str,
    privilege: str = "any",
    exp: float = 0.0,
    auth_model: str = "oidc",
    privileges: Optional[Iterable[str]] = None,
) -> bool:
    """DAUTH-11 & OA-8: Register the authenticated OIDC subject and initial session context for an active SSE stream.

    Register-once: a stream that already has an owner is never re-registered, not even by the
    same subject (that would let a caller overwrite the live privilege/expiry context).
    Returns False when the registration is refused.
    """
    with _sse_owners_lock:
        raw_sid = str(session_id).strip()
        norm_sid = _normalize_sid(raw_sid)

        existing_owner = _sse_stream_owners.get(raw_sid) or _sse_stream_owners.get(norm_sid)
        if existing_owner is not None:
            logger.warning(
                "SECURITY: stream %s already registered; re-registration refused.",
                raw_sid,
            )
            return False

        now = time.time()
        ctx = SSESessionContext(
            stream_id=raw_sid,
            owner_sub=oidc_subject,
            active_privilege=privilege,
            active_exp=exp,
            active_auth_model=auth_model,
            created_at=now,
            last_post_at=now,
            active_privileges=_as_privilege_set(privilege, privileges),
        )
        _sse_stream_owners[raw_sid] = oidc_subject
        _sse_stream_owners[norm_sid] = oidc_subject
        _sse_session_contexts[raw_sid] = ctx
        _sse_session_contexts[norm_sid] = ctx
        return True


def register_sse_session_context(
    stream_id: str,
    owner_sub: str,
    privilege: str = "any",
    exp: float = 0.0,
    auth_model: str = "oidc",
    privileges: Optional[Iterable[str]] = None,
) -> Optional[SSESessionContext]:
    """OA-8: Register active live authorization context for an SSE stream."""
    record_stream_owner(stream_id, owner_sub, privilege, exp, auth_model, privileges=privileges)
    return get_sse_session_context(stream_id)


def update_sse_session_context(
    stream_id: str,
    privilege: str,
    exp: float,
    auth_model: str = "oidc",
    privileges: Optional[Iterable[str]] = None,
) -> Optional[SSESessionContext]:
    """OA-8: Dynamically update active privilege and expiration for an active SSE stream from incoming POST claims."""
    with _sse_owners_lock:
        raw_sid = str(stream_id).strip()
        norm_sid = _normalize_sid(raw_sid)
        ctx = _sse_session_contexts.get(raw_sid) or _sse_session_contexts.get(norm_sid)
        if ctx:
            ctx.active_privilege = privilege
            ctx.active_privileges = _as_privilege_set(privilege, privileges)
            ctx.active_exp = exp
            ctx.active_auth_model = auth_model
            ctx.last_post_at = time.time()
        return ctx


def get_sse_session_context(session_id: str) -> Optional[SSESessionContext]:
    """OA-8: Retrieve live authorization context for an active SSE stream."""
    with _sse_owners_lock:
        raw_sid = str(session_id).strip()
        norm_sid = _normalize_sid(raw_sid)
        return _sse_session_contexts.get(raw_sid) or _sse_session_contexts.get(norm_sid)


def remove_stream_owner(session_id: str) -> None:
    """DAUTH-11 & OA-8: Remove stream ownership mapping and session context when SSE connection disconnects."""
    with _sse_owners_lock:
        raw_sid = str(session_id).strip()
        norm_sid = _normalize_sid(raw_sid)
        _sse_stream_owners.pop(raw_sid, None)
        _sse_stream_owners.pop(norm_sid, None)
        _sse_session_contexts.pop(raw_sid, None)
        _sse_session_contexts.pop(norm_sid, None)


def get_stream_owner(session_id: str) -> Optional[str]:
    """DAUTH-11: Retrieve registered OIDC owner for a given stream session ID."""
    with _sse_owners_lock:
        raw_sid = str(session_id).strip()
        norm_sid = _normalize_sid(raw_sid)
        return _sse_stream_owners.get(raw_sid) or _sse_stream_owners.get(norm_sid)

# ── Scope → privilege mapping ─────────────────────────────────────────────────
SCOPE_PRIVILEGE_MAP = {
    "mcp:read":     "any",
    "mcp:operator": "operator",
    "mcp:storage":  "storage",
    "mcp:policy":   "policy",
    "mcp:system":   "system",
}


def _build_scope_user(token_sub: str, payload: dict, scopes: list, token_exp: float):
    """
    C-1(c): present the caller to the MCP SDK as an ``AuthenticatedUser`` so the SDK's own
    SSE session-owner check (404 on principal mismatch) engages as defence in depth.

    The raw bearer token is never stored.  Returns None when the installed SDK does not
    provide the required types (the registry in this module remains authoritative).
    """
    try:
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
        from mcp.server.auth.provider import AccessToken
        return AuthenticatedUser(AccessToken(
            token="",
            client_id=str(payload.get("azp", token_sub)),
            scopes=list(scopes),
            expires_at=int(token_exp) or None,
            subject=token_sub,
            claims=payload,
        ))
    except Exception as exc:  # ImportError, pydantic ValidationError on older SDKs
        logger.warning("C-1: SDK AuthenticatedUser unavailable (%s); relying on stream-owner registry.", exc)
        return None


# ── C-1: per-connection owner binding ────────────────────────────────────────
_ENDPOINT_RE = re.compile(rb"event:\s*endpoint\r?\ndata:\s*\S*?session_id=([0-9a-fA-F]{32})")
_ENDPOINT_PREFIX_LIMIT = 4096
_ENDPOINT_WAIT_SECONDS = 5


class _NoopResponse:
    """Returned after the SSE response has already been written by the transport."""

    async def __call__(self, scope, receive, send) -> None:
        return None


class _OwnerBindingSend:
    """
    Per-connection ASGI ``send`` wrapper: binds ``session_id -> caller`` *before* the client
    can learn the id, by observing the SDK's ``endpoint`` event.

    The response start is held back until the stream is bound, so a refused or unbindable
    stream is answered with a clean 403 instead of an open, ownerless event stream.
    """

    def __init__(self, send, bind: Callable[[str], bool]):
        self._send = send
        self._bind = bind
        self._buf = b""
        self._pending_start = None
        self._responded = False
        self.bound: Optional[str] = None
        self.failed = False
        self.ready = anyio.Event()  # set once bound OR failed

    async def refuse(self, status: int = 403) -> None:
        """Answer the client with an error if nothing has been forwarded yet."""
        self.failed = True
        self.ready.set()
        if self._responded:
            return
        self._responded = True
        self._pending_start = None
        body = b'{"error":"forbidden","message":"SSE stream could not be bound to the authenticated user."}'
        await self._send({
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        })
        await self._send({"type": "http.response.body", "body": body})

    async def __call__(self, message) -> None:
        if self.failed:
            return
        if self.bound is not None:
            await self._send(message)
            return

        if message["type"] == "http.response.start":
            self._pending_start = message  # hold until the stream is bound
            return

        if message["type"] == "http.response.body":
            self._buf += message.get("body", b"")
            m = _ENDPOINT_RE.search(self._buf)
            if m:
                sid = m.group(1).decode()
                if not self._bind(sid):  # register-once; False -> refuse
                    await self.refuse()
                    return
                self.bound = sid
                self.ready.set()
                self._responded = True
                if self._pending_start is not None:
                    await self._send(self._pending_start)
                    self._pending_start = None
                await self._send({
                    "type": "http.response.body",
                    "body": self._buf,
                    "more_body": message.get("more_body", False),
                })
                self._buf = b""
                return
            if len(self._buf) > _ENDPOINT_PREFIX_LIMIT:
                await self.refuse()
                return
            return  # partial prefix: keep buffering, forward nothing yet

        await self._send(message)


class OIDCBearerMiddleware:
    """
    INT-2: ASGI middleware that validates OIDC bearer tokens on every incoming
    HTTP request and injects the resolved privilege tier into request.state.

    Compatible with Starlette's BaseHTTPMiddleware interface.
    """

    def __init__(self, app, issuer: str, audience: str):
        self.app = app
        self.raw_issuer = issuer
        self.issuer = issuer.rstrip("/")
        self.valid_issuers = {self.issuer, self.issuer + "/", issuer}
        self.audience = audience
        self._jwks_uri: Optional[str] = None
        self._jwks_client = None

    async def _get_jwks(self) -> dict:
        """Fetch and return JWKS dict (preserved for backward compatibility)."""
        import httpx2 as httpx
        discovery_url = f"{self.issuer}/.well-known/openid-configuration"
        async with httpx.AsyncClient() as client:
            disc = await client.get(discovery_url, timeout=10)
            disc.raise_for_status()
            jwks_uri: str = disc.json()["jwks_uri"]
            self._jwks_uri = jwks_uri
            jwks = await client.get(jwks_uri, timeout=10)
            jwks.raise_for_status()
            self._jwks = jwks.json()
        return self._jwks

    async def _get_jwks_client(self):
        """Fetch OIDC discovery document and initialize cached PyJWKClient."""
        if self._jwks_client is not None:
            return self._jwks_client

        import jwt
        if self._jwks_uri is None:
            await self._get_jwks()

        if self._jwks_uri is not None:
            self._jwks_client = jwt.PyJWKClient(self._jwks_uri, cache_keys=True)
            return self._jwks_client

        raise RuntimeError("Could not initialize JWKS client")

    async def __call__(self, scope, receive, send):
        from starlette.requests import Request
        from starlette.responses import JSONResponse

        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive, send)

        # Skip health-check endpoint
        if request.url.path in ("/health", "/"):
            await self.app(scope, receive, send)
            return

        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            response = JSONResponse(
                {"error": "missing_token", "message": "Bearer token required."},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="sp-mcp-server"'},
            )
            await response(scope, receive, send)
            return

        token = auth_header[len("Bearer "):]
        try:
            import jwt  # pyjwt
            jwks_client = await self._get_jwks_client()
            if jwks_client is None:
                raise RuntimeError("JWKS client could not be initialized.")
            
            # Non-blocking key lookup
            signing_key = await asyncio.to_thread(
                jwks_client.get_signing_key_from_jwt, token
            )

            # Unverified decode to check issuer matches trailing slash flexibility
            unverified_claims = jwt.decode(token, options={"verify_signature": False})
            token_iss = unverified_claims.get("iss", "")
            expected_issuer = token_iss if token_iss in self.valid_issuers else self.issuer

            payload = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256", "ES256"],
                audience=self.audience,
                issuer=expected_issuer,
                options={"require": ["exp", "iat", "sub"]},
            )
        except Exception as exc:
            logger.warning("INT-2: Token validation failed: %s", exc)
            response = JSONResponse(
                {"error": "invalid_token", "message": "Authentication failed: invalid or expired token."},
                status_code=401,
            )
            await response(scope, receive, send)
            return

        # Resolve privilege from token scopes (highest wins)
        # Supports space-separated string, list, or Azure AD 'scp' claim
        raw_scopes = payload.get("scope") or payload.get("scp") or ""
        if isinstance(raw_scopes, list):
            scopes = [str(s).strip() for s in raw_scopes]
        else:
            scopes = str(raw_scopes).split()

        # C-2(b): a token may carry several scopes; keep the full set (authoritative) and the
        # highest tier (display only).
        granted: Set[str] = {"any"}
        for scope_claim in scopes:
            tier = SCOPE_PRIVILEGE_MAP.get(scope_claim)
            if tier:
                granted.add(tier)
        privileges = frozenset(granted)
        privilege = max(granted, key=PRIVILEGE_TIERS.index)

        token_exp = float(payload.get("exp", 0.0))
        token_sub = payload.get("sub", "unknown")

        scope["user"] = _build_scope_user(token_sub, payload, scopes, token_exp) or {
            "sub": token_sub,
            "privilege": privilege,
            "exp": token_exp,
            "auth_model": "oidc",
        }
        scope["state"] = scope.get("state", {})
        scope["state"]["mcp_privilege"] = privilege
        scope["state"]["mcp_privileges"] = privileges
        scope["state"]["mcp_subject"]   = token_sub
        scope["state"]["mcp_exp"]       = token_exp

        logger.info(
            "INT-2: Authenticated subject='%s' privilege='%s' scopes=%s",
            token_sub, privilege, scopes,
        )

        from .mcp_factory import (
            current_audit_user, current_request_privilege, current_request_privileges,
            current_connection_id,
        )
        user_ctx = current_audit_user.set(token_sub)
        privilege_ctx = current_request_privilege.set(privilege)
        privileges_ctx = current_request_privileges.set(privileges)

        # DAUTH-10: Extract transport connection ID from query parameters if present
        conn_id = None
        query_bytes = scope.get("query_string", b"")
        if query_bytes:
            from urllib.parse import parse_qs
            qs = parse_qs(query_bytes.decode("utf-8", errors="replace"))
            conn_vals = qs.get("session_id")
            if conn_vals:
                conn_id = conn_vals[0]
        conn_ctx = current_connection_id.set(str(conn_id)) if conn_id else None

        try:
            await self.app(scope, receive, send)
        finally:
            if conn_ctx:
                current_connection_id.reset(conn_ctx)
            current_request_privileges.reset(privileges_ctx)
            current_request_privilege.reset(privilege_ctx)
            current_audit_user.reset(user_ctx)


def create_http_app(mcp_server, oidc_issuer: str, oidc_audience: str):
    """
    INT-2: Wrap an MCP server in a Starlette app with OIDC bearer auth middleware.
    The MCP server's SSE handler is mounted at /mcp.
    Note: SseServerTransport uses relative "messages" endpoint to correctly
    advertise "/mcp/messages" under the "/mcp" mount (DAUTH-10).

    Returns a Starlette ASGI application.
    """
    from starlette.applications import Starlette
    from starlette.routing import Route, Mount
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from mcp.server.sse import SseServerTransport
    from .mcp_factory import current_connection_id

    _transport_holder: dict = {}

    sse_transport = SseServerTransport("messages")
    # Exposed so tests/diagnostics can reach the transport without scanning closures.
    _transport_holder["transport"] = sse_transport

    async def handle_sse(request: Request):
        # DAUTH-10 & DAUTH-11 & OA-8: bind the stream to the authenticated caller at the moment
        # the SDK announces the session id (the `endpoint` event), per connection, with no
        # shared-state diffing (C-1).
        st = request.scope.get("state", {})
        sub = st.get("mcp_subject")
        priv = st.get("mcp_privilege", "any")
        privs = st.get("mcp_privileges")
        exp = float(st.get("mcp_exp", 0.0))
        if not sub:
            return Response(status_code=401)  # no authenticated principal -> never open a stream

        def bind(sid: str) -> bool:
            return record_stream_owner(sid, sub, priv, exp, privileges=privs)

        send = _OwnerBindingSend(request._send, bind)
        try:
            with anyio.CancelScope() as scope_guard:
                async with sse_transport.connect_sse(request.scope, request.receive, send) as streams:
                    with anyio.move_on_after(_ENDPOINT_WAIT_SECONDS):
                        await send.ready.wait()
                    if send.bound is None:
                        # Fail closed: never serve a stream that was not registered.
                        logger.error("SECURITY (DAUTH-11): SSE stream could not be bound to its owner; closing.")
                        await send.refuse()
                        # The caller owns these stream ends; close them since run() never will.
                        await streams[0].aclose()
                        await streams[1].aclose()
                        scope_guard.cancel()
                        return _NoopResponse()
                    # Set in THIS task so mcp_server.run (and the per-message tasks it starts)
                    # inherit it; a ContextVar set inside the SDK's child task is not visible here.
                    current_connection_id.set(send.bound)
                    await mcp_server.run(
                        streams[0],
                        streams[1],
                        mcp_server.create_initialization_options(),
                    )
        finally:
            if send.bound:
                remove_stream_owner(send.bound)
        return _NoopResponse()

    async def guarded_post_messages(scope, receive, send):
        """
        DAUTH-11 & OA-8: Guard incoming POST messages to ensure the caller's authenticated OIDC
        identity matches the principal that established the target SSE stream, and update
        the live stream session context with current message privilege and expiration claims.
        """
        if scope["type"] != "http":
            await sse_transport.handle_post_message(scope, receive, send)
            return

        from urllib.parse import parse_qs
        query_bytes = scope.get("query_string", b"")
        target_sid = None
        if query_bytes:
            qs = parse_qs(query_bytes.decode("utf-8", errors="replace"))
            s_list = qs.get("session_id")
            if s_list:
                target_sid = s_list[0]

        caller_sub = scope.get("state", {}).get("mcp_subject", "unknown")
        caller_priv = scope.get("state", {}).get("mcp_privilege", "any")
        caller_privs = scope.get("state", {}).get("mcp_privileges")
        caller_exp = float(scope.get("state", {}).get("mcp_exp", 0.0))

        if not target_sid:
            response = JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32602,
                        "message": "Bad Request: session_id query parameter is required.",
                    },
                    "id": None,
                },
                status_code=400,
            )
            await response(scope, receive, send)
            return

        owner_sub = get_stream_owner(target_sid)
        if owner_sub is None or owner_sub != caller_sub:
            logger.warning(
                "SECURITY (DAUTH-11): Cross-user or unassigned SSE POST rejected! Caller '%s' "
                "attempted to post to stream '%s' (owner: '%s').",
                caller_sub,
                target_sid,
                owner_sub,
            )
            response = JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32001,
                        "message": "Forbidden: stream does not belong to authenticated user.",
                    },
                    "id": None,
                },
                status_code=403,
            )
            await response(scope, receive, send)
            return

        # OA-8: Synchronize live session context with incoming POST claims
        update_sse_session_context(
            stream_id=target_sid,
            privilege=caller_priv,
            exp=caller_exp,
            auth_model="oidc",
            privileges=caller_privs,
        )

        await sse_transport.handle_post_message(scope, receive, send)

    async def health(_: Request):
        return JSONResponse({"status": "ok"})

    from contextlib import asynccontextmanager
    from .session import start_periodic_session_cleanup

    @asynccontextmanager
    async def app_lifespan(app: Starlette):
        cleanup_task = asyncio.create_task(start_periodic_session_cleanup(300))
        app.state._cleanup_task = cleanup_task
        try:
            yield
        finally:
            cleanup_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass

    app = Starlette(
        routes=[
            Route("/health", health),
            Mount(
                "/mcp",
                routes=[
                    Route("/sse",      handle_sse),
                    Mount("/messages", app=guarded_post_messages),
                ],
            ),
        ],
        lifespan=app_lifespan,
    )

    app.add_middleware(
        OIDCBearerMiddleware,
        issuer=oidc_issuer,
        audience=oidc_audience,
    )
    app.state.sse_transport = _transport_holder["transport"]
    return app
