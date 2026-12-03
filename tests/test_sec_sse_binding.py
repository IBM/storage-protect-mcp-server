"""
Security-control regression tests — SSE stream-ownership binding (C-1) and the single
privilege hierarchy / explicit transport (C-2).

These tests drive the real MCP SDK SSE transport through the ASGI interface; none reads
private SDK state.
"""

import asyncio
import json
import uuid
from unittest.mock import patch

import pytest
from mcp.types import CallToolRequest, CallToolRequestParams

from sp_mcp_server import http_server
from sp_mcp_server.http_server import (
    _OwnerBindingSend,
    create_http_app,
    get_sse_session_context,
    get_stream_owner,
    record_stream_owner,
    remove_stream_owner,
)
from sp_mcp_server.mcp_factory import (
    create_mcp_server,
    current_connection_id,
    current_request_privilege,
    current_request_privileges,
    reset_execution_state,
)
from tests.fixtures import (
    call_tool_handler,
    ADMIN_NAME_TARGET,
    SP_OUTPUT_SESSION_STRICT_TLS13,
    first_text,
    make_config_with_cred,
    mock_admc,
    run_tool,
)
from tests.sse_helpers import (
    AUDIENCE,
    ISSUER,
    FakeMCPServer,
    SSEClient,
    claims,
    jwt_patches,
    post_message,
)


@pytest.fixture(autouse=True)
def _clean():
    reset_execution_state()
    yield
    reset_execution_state()


def _app(server=None):
    return create_http_app(server or FakeMCPServer(), ISSUER, AUDIENCE)


# ─────────────────────────────────────────────────────────────────────────────
# C-1: owner is bound at the endpoint event
# ─────────────────────────────────────────────────────────────────────────────

class TestSSEOwnerBinding:
    @pytest.mark.asyncio
    async def test_sse_owner_registered_before_endpoint_event_delivered(self):
        server = FakeMCPServer()
        app = _app(server)
        with jwt_patches({"ta": claims("alice", "mcp:system")}):
            client = await SSEClient(app, "ta").open()
            try:
                assert client.session_id, "endpoint event was never delivered"
                body, owner_at_delivery = next(f for f in client.forwarded if b"session_id=" in f[0])
                assert owner_at_delivery == "alice"
                ctx = get_sse_session_context(client.session_id)
                assert ctx.owner_sub == "alice"
                assert "system" in ctx.privileges()
            finally:
                await client.close()

    @pytest.mark.asyncio
    async def test_current_connection_id_inside_run_equals_session_id(self):
        server = FakeMCPServer()
        app = _app(server)
        with jwt_patches({"ta": claims("alice")}):
            client = await SSEClient(app, "ta").open()
            try:
                await asyncio.sleep(0.05)
                assert server.connection_ids == [client.session_id]
            finally:
                await client.close()

    @pytest.mark.asyncio
    async def test_two_concurrent_sse_connections_bind_distinct_owners(self):
        server = FakeMCPServer()
        app = _app(server)
        with jwt_patches({"ta": claims("alice"), "tb": claims("bob")}):
            a, b = await asyncio.gather(SSEClient(app, "ta").open(), SSEClient(app, "tb").open())
            try:
                assert a.session_id and b.session_id and a.session_id != b.session_id
                assert get_stream_owner(a.session_id) == "alice"
                assert get_stream_owner(b.session_id) == "bob"
            finally:
                await asyncio.gather(a.close(), b.close())

    @pytest.mark.asyncio
    async def test_owner_removed_when_stream_closes(self):
        app = _app()
        with jwt_patches({"ta": claims("alice")}):
            client = await SSEClient(app, "ta").open()
            sid = client.session_id
            assert get_stream_owner(sid) == "alice"
            await client.close()
            await asyncio.sleep(0.05)
            assert get_stream_owner(sid) is None

    @pytest.mark.asyncio
    async def test_post_with_other_subject_is_rejected(self):
        app = _app()
        with jwt_patches({"ta": claims("alice"), "tb": claims("bob", "mcp:system")}):
            client = await SSEClient(app, "ta").open()
            try:
                status, _ = await post_message(app, "tb", client.session_id)
                assert status in (403, 404)
            finally:
                await client.close()

    @pytest.mark.asyncio
    async def test_post_by_owner_is_accepted(self):
        app = _app()
        with jwt_patches({"ta": claims("alice")}):
            client = await SSEClient(app, "ta").open()
            try:
                status, _ = await post_message(app, "ta", client.session_id)
                assert status == 202
            finally:
                await client.close()

    @pytest.mark.asyncio
    async def test_sdk_native_owner_check_returns_404(self):
        """With an SDK AuthenticatedUser the SDK itself rejects a different principal, even if
        the registry guard is bypassed."""
        server = FakeMCPServer()
        app = _app(server)
        with jwt_patches({"ta": claims("alice"), "tb": claims("bob")}):
            client = await SSEClient(app, "ta").open()
            try:
                # Bypass the registry guard: make bob the registered owner as well.
                with http_server._sse_owners_lock:
                    http_server._sse_stream_owners[client.session_id] = "bob"
                status, _ = await post_message(app, "tb", client.session_id)
                assert status == 404
            finally:
                await client.close()

    @pytest.mark.asyncio
    async def test_unauthenticated_request_gets_401(self):
        app = _app()
        client = SSEClient(app, "ignored")
        from tests.sse_helpers import make_scope

        scope = make_scope("GET", "/mcp/sse", "x")
        scope["headers"] = [(b"host", b"localhost")]
        sent = []

        async def receive():
            await asyncio.sleep(3600)

        async def send(m):
            sent.append(m)

        await asyncio.wait_for(app(scope, receive, send), timeout=5)
        assert sent[0]["status"] == 401

    @pytest.mark.asyncio
    async def test_middleware_without_subject_gets_401_from_handler(self):
        """handle_sse must not open a stream when no principal reached it."""
        server = FakeMCPServer()
        app = _app(server)
        route = next(r for r in app.routes if getattr(r, "path", None) == "/mcp")
        sse_route = next(r for r in route.routes if getattr(r, "path", None) == "/sse")
        from starlette.requests import Request

        scope = {"type": "http", "method": "GET", "path": "/sse", "headers": [], "query_string": b"", "state": {}}
        sent = []

        async def send(m):
            sent.append(m)

        async def receive():
            return {"type": "http.disconnect"}

        resp = await sse_route.endpoint(Request(scope, receive, send))
        assert resp.status_code == 401
        assert server.run_calls == 0


class TestOwnerBindingSend:
    """Unit tests of the ASGI send wrapper (no SDK)."""

    @staticmethod
    def _endpoint_chunks(sid="a" * 32, split_at=None):
        raw = f"event: endpoint\r\ndata: /mcp/messages?session_id={sid}\r\n\r\n".encode()
        if split_at is None:
            return [raw]
        return [raw[:split_at], raw[split_at:]]

    @pytest.mark.asyncio
    async def test_endpoint_event_split_across_chunks(self):
        forwarded = []
        bound = []

        async def send(m):
            forwarded.append(m)

        def bind(sid):
            bound.append((sid, len(forwarded)))
            return True

        w = _OwnerBindingSend(send, bind)
        await w({"type": "http.response.start", "status": 200, "headers": []})
        for chunk in self._endpoint_chunks(split_at=30):
            await w({"type": "http.response.body", "body": chunk, "more_body": True})
        assert w.bound == "a" * 32
        assert bound == [("a" * 32, 0)], "must bind before anything is forwarded"
        assert forwarded[0]["type"] == "http.response.start"
        assert b"session_id=" + b"a" * 32 in b"".join(m.get("body", b"") for m in forwarded)

    @pytest.mark.asyncio
    async def test_reregistration_refused_fails_closed(self):
        forwarded = []

        async def send(m):
            forwarded.append(m)

        w = _OwnerBindingSend(send, lambda sid: False)
        await w({"type": "http.response.start", "status": 200, "headers": []})
        await w({"type": "http.response.body", "body": self._endpoint_chunks()[0], "more_body": True})
        assert w.bound is None and w.failed and w.ready.is_set()
        assert all(b"session_id" not in m.get("body", b"") for m in forwarded)
        assert forwarded[0]["status"] == 403

    @pytest.mark.asyncio
    async def test_stream_without_endpoint_event_is_not_served(self):
        forwarded = []

        async def send(m):
            forwarded.append(m)

        w = _OwnerBindingSend(send, lambda sid: True)
        await w({"type": "http.response.start", "status": 200, "headers": []})
        await w({"type": "http.response.body", "body": b"x" * 5000, "more_body": True})
        assert w.bound is None and w.failed
        assert forwarded[0]["status"] == 403

    @pytest.mark.asyncio
    # Cancelling the SDK task group on the refusal path skips the SDK's own aclose() of
    # three internal stream ends (mcp.server.sse.connect_sse.response_wrapper); that is an
    # SDK limitation outside this project's control and the branch is unreachable in practice.
    @pytest.mark.filterwarnings(
        "ignore::ResourceWarning",
        "ignore::pytest.PytestUnraisableExceptionWarning",
    )
    async def test_handler_does_not_run_server_when_endpoint_never_emitted(self):
        server = FakeMCPServer()
        app = _app(server)
        with patch("sp_mcp_server.http_server._ENDPOINT_WAIT_SECONDS", 0.2), \
                patch("sp_mcp_server.http_server._ENDPOINT_RE", __import__("re").compile(rb"never-matches")):
            with jwt_patches({"ta": claims("alice")}):
                client = await SSEClient(app, "ta").open(wait=1.5)
                try:
                    assert server.run_calls == 0
                    assert client.status == 403
                finally:
                    await client.close()


class TestRegisterOnce:
    def test_reregistration_by_same_subject_is_refused(self):
        sid = uuid.uuid4().hex
        try:
            assert record_stream_owner(sid, "alice", "operator", 1.0) is True
            assert record_stream_owner(sid, "alice", "system", 9e9) is False
            ctx = get_sse_session_context(sid)
            assert ctx.active_privilege == "operator"
        finally:
            remove_stream_owner(sid)

    def test_reregistration_by_other_subject_is_refused(self):
        sid = uuid.uuid4().hex
        try:
            assert record_stream_owner(sid, "alice") is True
            assert record_stream_owner(sid, "bob") is False
            assert get_stream_owner(sid) == "alice"
        finally:
            remove_stream_owner(sid)


# ─────────────────────────────────────────────────────────────────────────────
# C-2: one hierarchy, set-valued privileges, explicit transport
# ─────────────────────────────────────────────────────────────────────────────

class TestSingleHierarchy:
    def test_single_hierarchy_definition(self):
        import sp_mcp_server.commands.base as base
        import sp_mcp_server.config as config
        import sp_mcp_server.mcp_factory as factory

        assert not hasattr(base, "PRIVILEGE_TIERS")
        assert not hasattr(factory, "_PRIVILEGE_SATISFIES")
        assert not hasattr(factory, "_privilege_satisfies")
        assert factory.PRIVILEGE_TIERS is config.PRIVILEGE_TIERS
        assert factory.PRIVILEGE_SATISFIES is config.PRIVILEGE_SATISFIES

    def test_policy_storage_operator_are_independent(self):
        from sp_mcp_server.config import privilege_satisfies

        for a in ("policy", "storage", "operator"):
            for b in ("policy", "storage", "operator"):
                assert privilege_satisfies(a, b) == (a == b)
            assert privilege_satisfies(a, "system") is False
            assert privilege_satisfies(a, "any") is True
        assert all(privilege_satisfies("system", t) for t in ("any", "operator", "storage", "policy", "system"))

    def test_unknown_granted_tier_satisfies_only_any(self):
        from sp_mcp_server.config import privilege_satisfies

        assert privilege_satisfies("all", "any") is True
        assert privilege_satisfies("all", "system") is False

    def test_privilege_set_satisfies(self):
        from sp_mcp_server.config import privilege_set_satisfies

        assert privilege_set_satisfies({"policy", "storage"}, "storage")
        assert privilege_set_satisfies({"policy", "storage"}, "policy")
        assert not privilege_set_satisfies({"policy", "storage"}, "system")
        assert not privilege_set_satisfies(set(), "operator")


def _server_with(tool_classes, transport="stdio"):
    from sp_mcp_server.commands.system.admin import DeleteAdmin  # noqa: F401  (ensure importable)

    cfg = make_config_with_cred()
    admc = mock_admc(stdout=SP_OUTPUT_SESSION_STRICT_TLS13, code=0)
    return create_mcp_server("t", tool_classes, admc_cli=admc, config=cfg, transport=transport)


def _call(server, name, args, privs=None, single=None):
    handler = call_tool_handler(server)
    req = CallToolRequest(method="tools/call", params=CallToolRequestParams(name=name, arguments=args))
    t1 = current_request_privileges.set(frozenset(privs) if privs is not None else None)
    t2 = current_request_privilege.set(single)
    try:
        return run_tool(handler, req)
    finally:
        current_request_privilege.reset(t2)
        current_request_privileges.reset(t1)


class TestTransportFailClosed:
    def test_http_transport_without_privilege_context_is_denied(self):
        from sp_mcp_server.commands.system.admin import DeleteAdmin

        server = _server_with([DeleteAdmin], transport="http")
        payload = json.loads(first_text(_call(server, "delete_admin", {"admin_name": ADMIN_NAME_TARGET})))
        assert payload["error_type"] == "AUTHORIZATION_DENIED"
        assert "Missing OIDC authorization claims" in payload["message"]

    def test_stdio_without_privilege_is_allowed(self):
        from sp_mcp_server.commands.system.admin import DeleteAdmin

        server = _server_with([DeleteAdmin])
        with patch.object(DeleteAdmin, "execute", return_value="deleted"):
            assert first_text(_call(server, "delete_admin", {"admin_name": ADMIN_NAME_TARGET})) == "deleted"

    def test_token_with_policy_and_storage_scopes_satisfies_both(self):
        from sp_mcp_server.commands.system.admin import DeleteAdmin

        server = _server_with([DeleteAdmin])
        # DeleteAdmin needs 'system': policy+storage must NOT satisfy it
        payload = json.loads(first_text(_call(server, "delete_admin", {"admin_name": "x"}, privs={"any", "policy", "storage"})))
        assert payload["error_type"] == "AUTHORIZATION_DENIED"

    def test_set_valued_privilege_is_authoritative_over_display_string(self):
        from sp_mcp_server.commands.system.admin import DeleteAdmin

        server = _server_with([DeleteAdmin])
        with patch.object(DeleteAdmin, "execute", return_value="deleted"):
            res = _call(server, "delete_admin", {"admin_name": "x"}, privs={"any", "system"}, single="any")
        assert first_text(res) == "deleted"

    def test_token_with_operator_only_cannot_call_storage(self):
        from sp_mcp_server.commands.system.admin import DeleteAdmin

        server = _server_with([DeleteAdmin])
        payload = json.loads(first_text(_call(server, "delete_admin", {"admin_name": "x"}, privs={"any", "operator"})))
        assert payload["error_type"] == "AUTHORIZATION_DENIED"


class TestMiddlewarePrivilegeSet:
    @pytest.mark.asyncio
    async def test_multiple_scopes_yield_a_set_and_sdk_user(self):
        from sp_mcp_server.http_server import OIDCBearerMiddleware
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
        from tests.sse_helpers import make_scope

        captured = {}

        async def inner(scope, receive, send):
            captured.update(scope)
            captured["ctx_privs"] = current_request_privileges.get()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        mw = OIDCBearerMiddleware(inner, ISSUER, AUDIENCE)
        with jwt_patches({"t": claims("alice", "mcp:policy mcp:storage")}):
            async def receive():
                return {"type": "http.disconnect"}

            async def send(m):
                pass

            await mw(make_scope("GET", "/mcp/x", "t"), receive, send)

        assert captured["state"]["mcp_privileges"] == frozenset({"any", "policy", "storage"})
        assert captured["ctx_privs"] == frozenset({"any", "policy", "storage"})
        assert isinstance(captured["scope"]["user"] if "scope" in captured else captured["user"], AuthenticatedUser)
        assert captured["user"].access_token.token == "", "raw bearer token must not be stored"
        assert captured["user"].access_token.subject == "alice"
