"""
In-process ASGI helpers for exercising the HTTP/SSE transport without private SDK state (C-1).

The app is driven directly through the ASGI interface on the *current* event loop, so the
SDK's memory streams, the OIDC middleware, ``handle_sse`` and the guarded POST route all run
exactly as in production.  JWT verification is patched by the caller via ``jwt_patches``.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

ISSUER = "https://login.example.com"
AUDIENCE = "test-aud"


@contextlib.contextmanager
def jwt_patches(claims_by_token: Dict[str, Dict[str, Any]]):
    """Patch JWKS discovery and ``jwt.decode`` so ``Bearer <key>`` yields ``claims_by_token[key]``."""
    from sp_mcp_server.http_server import OIDCBearerMiddleware

    async def mock_get_jwks(self):
        self._jwks_uri = f"{ISSUER}/jwks"
        return {"keys": []}

    def fake_decode(token, *args, **kwargs):
        return dict(claims_by_token[token])

    with patch.object(OIDCBearerMiddleware, "_get_jwks", mock_get_jwks), \
            patch("jwt.PyJWKClient.get_signing_key_from_jwt"), \
            patch("jwt.decode", side_effect=fake_decode):
        yield


def claims(sub: str, scope: str = "mcp:read", exp: Optional[float] = None) -> Dict[str, Any]:
    return {"sub": sub, "scope": scope, "exp": exp or time.time() + 3600, "iat": time.time()}


def make_scope(method: str, path: str, token: str, query: bytes = b"") -> Dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": query,
        "headers": [
            (b"host", b"localhost"),
            (b"authorization", f"Bearer {token}".encode()),
            (b"content-type", b"application/json"),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("localhost", 8443),
    }


class SSEClient:
    """A single in-process SSE connection to ``/mcp/sse``."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token
        self.messages: List[Dict[str, Any]] = []
        self.session_id: Optional[str] = None
        self.status: Optional[int] = None
        self._disconnect = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        # (message, registry_owner_at_that_moment) for every forwarded body chunk
        self.forwarded: List[Tuple[bytes, Optional[str]]] = []

    async def _receive(self):
        await self._disconnect.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message):
        from sp_mcp_server.http_server import get_stream_owner

        self.messages.append(message)
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            m = re.search(rb"session_id=([0-9a-f]{32})", body)
            owner = get_stream_owner(m.group(1).decode()) if m else None
            if m:
                self.session_id = m.group(1).decode()
            self.forwarded.append((body, owner))

    async def open(self, wait: float = 5.0) -> "SSEClient":
        scope = make_scope("GET", "/mcp/sse", self.token)
        self._task = asyncio.create_task(self.app(scope, self._receive, self._send))
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if self.session_id or (self.status and self.status >= 400) or self._task.done():
                break
            await asyncio.sleep(0.01)
        return self

    async def close(self):
        """Disconnect gracefully so the SDK closes its memory streams; cancel only as a fallback."""
        self._disconnect.set()
        if self._task:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=2)
            except BaseException:
                self._task.cancel()
                with contextlib.suppress(BaseException):
                    await self._task


async def post_message(app, token: str, session_id: str, payload: bytes = b'{"jsonrpc":"2.0","method":"ping","id":1}'):
    """POST one JSON-RPC message to ``/mcp/messages``; returns ``(status, body)``."""
    scope = make_scope("POST", "/mcp/messages/", token, query=f"session_id={session_id}".encode())
    scope["headers"].append((b"content-length", str(len(payload)).encode()))
    sent: List[Dict[str, Any]] = []
    body_sent = False

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await asyncio.wait_for(app(scope, receive, send), timeout=5)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


class FakeMCPServer:
    """Stand-in for ``mcp.server.Server`` whose ``run`` drains the read stream."""

    def __init__(self):
        self.run_calls = 0
        self.received: List[Any] = []
        self.connection_ids: List[Optional[str]] = []

    def create_initialization_options(self):
        return MagicMock()

    async def run(self, read_stream, write_stream, options):
        from sp_mcp_server.mcp_factory import current_connection_id

        self.run_calls += 1
        self.connection_ids.append(current_connection_id.get())
        # The real Server.run owns both streams (ServerSession closes them on exit).
        async with read_stream, write_stream:
            async for item in read_stream:
                self.received.append(item)
