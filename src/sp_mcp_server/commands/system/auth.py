"""
Authentication commands for Dynamic & Delegated User Authentication.

Provides the authenticate_session MCP tool for interactive LLM chat clients.
"""

from __future__ import annotations
import json
import time
from typing import Any, Dict, Optional, List, Tuple
from threading import RLock
import logging

from ..base import BaseCommand, SPValidationError, sp_name, validate_sp_identifier
from ...privileges import parse_sp_privileges
from ...session import global_session_manager

logger = logging.getLogger(__name__)

# Sliding rate-limiter for failed authenticate_session attempts (brute-force mitigation).
# It protects the MCP layer only; SET INVALIDPWLIMIT is the server-side control and a
# TRANSITIONAL-security administrator may be locked by Storage Protect before this
# limiter engages [needs live-server confirmation for the dsmadmc path].
#
# Keyed by (connection, username) so one connection cannot lock out an administrator
# that other connections use; a second per-connection counter stops one connection
# from probing an unlimited number of names.
_AUTH_FAILURES: Dict[Tuple[str, str], List[float]] = {}
_AUTH_CONN_FAILURES: Dict[str, List[float]] = {}
_AUTH_RATE_LOCK = RLock()
_MAX_FAILURES_PER_WINDOW = 5
_MAX_FAILURES_PER_CONNECTION = 20
_RATE_WINDOW_SECONDS = 60.0
_MAX_TRACKED_KEYS = 1024


def _prune_failures(now: float) -> None:
    """Drop expired entries from both tables and bound their size (caller holds the lock)."""
    for table in (_AUTH_FAILURES, _AUTH_CONN_FAILURES):
        for key in list(table):
            fresh = [t for t in table[key] if now - t < _RATE_WINDOW_SECONDS]
            if fresh:
                table[key] = fresh
            else:
                del table[key]
        # Evict the entries whose most recent failure is oldest.
        excess = len(table) - _MAX_TRACKED_KEYS
        if excess > 0:
            for key in sorted(table, key=lambda k: table[k][-1])[:excess]:
                del table[key]


class AuthenticateSession(BaseCommand):
    """
    Authenticate an interactive session with IBM Storage Protect administrator credentials.
    Mints an ephemeral in-memory lease and enables subsequent tool executions.
    """

    # session-control, no SP state change (decision O-8: exposed in read-only mode)
    is_read_only = True
    # The password is an explicit credential delivered through a per-call credentials
    # file (CRED-2), never re-tokenised, so the command-string password restrictions
    # do not apply.
    validate_password_argument = False

    def prepare_arguments(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        # The dispatcher already ran validate(); execute() validates the username
        # itself and answers with a structured VALIDATION_ERROR payload.
        return dict(arguments)

    @property
    def name(self) -> str:
        return "authenticate_session"

    @property
    def required_privilege(self) -> str:
        # Available without prior authentication to permit login
        return "any"

    @property
    def description(self) -> str:
        return (
            "- Description: Authenticate an interactive session with IBM Storage Protect administrator credentials "
            "to obtain an ephemeral in-memory authorization lease.\n\n"
            "**Input Parameters**:\n"
            "- username (Required): IBM Storage Protect administrator ID.\n"
            "- password (Required): Administrator password.\n"
            "- target_server (Optional): Target SP server instance if multi-server routing is configured.\n\n"
            "**Output Parameters**:\n"
            "- Result: JSON status with session_id, username, expires_in_seconds, and privilege levels."
        )

    @property
    def args_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "username": sp_name("admin", "IBM Storage Protect administrator ID"),
                "password": {
                    "type": "string",
                    "description": "IBM Storage Protect administrator password",
                },
                "target_server": {
                    "type": "string",
                    "description": "Optional target server stanza name if multi-server routing is configured",
                },
            },
            "required": ["username", "password"],
        }

    def execute(self, arguments: Dict[str, Any]) -> str:
        username = (arguments.get("username") or "").strip()
        password = arguments.get("password") or ""
        target_server = arguments.get("target_server")

        if not username or not password:
            return json.dumps({
                "success": False,
                "error": "Both 'username' and 'password' parameters are required.",
            }, indent=2)

        # SEC-INJECT (C-11): validate the administrator ID before any command is built
        # or anything is logged. The rejected value is never echoed or logged.
        try:
            validate_sp_identifier(username, "username", kind="admin")
        except SPValidationError:
            return json.dumps({
                "success": False,
                "error_type": "VALIDATION_ERROR",
                "field": "username",
                "message": "Invalid administrator ID.",
            }, indent=2)

        from ...mcp_factory import current_connection_id
        conn_key = current_connection_id.get() or "stdio"
        rate_key = (conn_key, username)

        # Rate limiting check per (connection, username) and per connection
        now = time.monotonic()
        with _AUTH_RATE_LOCK:
            _prune_failures(now)
            if (
                len(_AUTH_FAILURES.get(rate_key, [])) >= _MAX_FAILURES_PER_WINDOW
                or len(_AUTH_CONN_FAILURES.get(conn_key, [])) >= _MAX_FAILURES_PER_CONNECTION
            ):
                logger.warning(
                    "SECURITY: Rate limit exceeded for authentication attempts on user='%s'",
                    username,
                )
                return json.dumps({
                    "success": False,
                    "error": "Too many failed authentication attempts. Please wait before retrying.",
                }, indent=2)

        # Zero-trace credential verification via execute_silent
        # Command 1: lightweight check against SP server
        stdout, stderr, ret_code = self.cli.execute_silent(
            command="QUERY STATUS",
            admin_id=username,
            password=password,
            timeout=self.timeout_seconds,
        )

        if ret_code != 0:
            failed_at = time.monotonic()
            with _AUTH_RATE_LOCK:
                _AUTH_FAILURES.setdefault(rate_key, []).append(failed_at)
                _AUTH_CONN_FAILURES.setdefault(conn_key, []).append(failed_at)
                _prune_failures(failed_at)
            logger.warning(
                "Dynamic authentication failed for user='%s' (SP returned code %d)",
                username,
                ret_code,
            )
            # Raw dsmadmc/SP output is never returned to the client; DEBUG log only.
            logger.debug(
                "Dynamic authentication failure detail for user='%s': %s",
                username,
                (stderr or stdout or "").strip(),
            )
            return json.dumps({
                "success": False,
                "error": "Authentication failed: invalid administrator credentials.",
                "returncode": ret_code,
            }, indent=2)

        # Successful auth: clear failure record
        with _AUTH_RATE_LOCK:
            _AUTH_FAILURES.pop(rate_key, None)

        # Command 2: query admin authority level to establish privilege bounds
        priv_out, _, _ = self.cli.execute_silent(
            command=f"QUERY ADMIN {username} FORMAT=DETAILED",
            admin_id=username,
            password=password,
            timeout=self.timeout_seconds,
        )

        privileges = set(parse_sp_privileges(priv_out))

        # Mint session lease in session manager bound to OIDC subject and connection (DAUTH-10)
        from ...mcp_factory import current_audit_user, current_connection_id
        caller_sub = current_audit_user.get()  # Injected by OIDCBearerMiddleware
        conn_id = current_connection_id.get()  # Injected by SSE transport handler
        lease = global_session_manager.create_session(
            username=username,
            privileges=privileges,
            target_server=target_server,
            password=password,
            oidc_subject=caller_sub,
            connection_id=conn_id or "stdio",
            transport_mode="http" if conn_id else "stdio",
        )

        # NOTE: this runs inside asyncio.to_thread, which copies the context, so values
        # set here are not visible to the caller. The connection-keyed lookup in
        # handle_call_tool (get_session_id_for_connection) is the authoritative path.
        if not caller_sub:
            current_audit_user.set(username)

        response = {
            "success": True,
            "session_id": lease.session_id,
            "username": username,
            "privileges": sorted(list(privileges)),
            "expires_in_seconds": lease.ttl_seconds,
            "message": f"Successfully authenticated as '{username}'. Ephemeral lease active for {lease.ttl_seconds}s.",
        }
        return json.dumps(response, indent=2)


class LogoutSession(BaseCommand):
    """
    Explicitly revoke an active dynamic authentication session lease.
    Drops the stored credential reference and removes the session from the store
    (best-effort: Python cannot guarantee memory wiping).
    """

    # session-control, no SP state change (decision O-8: exposed in read-only mode)
    is_read_only = True

    @property
    def name(self) -> str:
        return "logout_session"

    @property
    def required_privilege(self) -> str:
        # Available without elevation — any authenticated session holder can log out.
        return "any"

    @property
    def description(self) -> str:
        return (
            "- Description: Revoke the current dynamic authentication session, releasing the lease "
            "and dropping the stored credential reference (best-effort; Python cannot "
            "guarantee memory wiping). Call this when the interactive session is finished "
            "to release the ephemeral lease immediately rather than waiting for TTL expiry.\n\n"
            "**Input Parameters**:\n"
            "- session_id (Optional): Session ID to revoke. Defaults to the current context session.\n\n"
            "**Output Parameters**:\n"
            "- Result: JSON status confirming revocation or indicating no active session."
        )

    @property
    def args_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID to revoke. Omit to revoke the current context session.",
                },
            },
            "required": [],
        }

    def execute(self, arguments: Dict[str, Any]) -> str:
        from ...mcp_factory import current_session_id, current_audit_user, current_connection_id

        caller_sub = current_audit_user.get()
        conn_id = current_connection_id.get()

        sid = (
            (arguments.get("session_id") or "").strip()
            or current_session_id.get()
            or global_session_manager.get_session_id_for_connection(conn_id)
            or (
                global_session_manager.get_session_id_for_connection("stdio")
                if not conn_id and not caller_sub
                else None
            )
        )

        if not sid:
            return json.dumps({
                "success": False,
                "message": "No active session to revoke.",
            }, indent=2)

        # Anti-IDOR: Check session ownership before revocation
        lease = global_session_manager.get_session(sid)
        if lease is None:
            return json.dumps({
                "success": False,
                "message": f"Session '{sid[:8]}...' not found or already expired.",
            }, indent=2)

        if lease.oidc_subject and lease.oidc_subject != caller_sub:
            logger.warning(
                "SECURITY: Cross-client logout attempt! Caller '%s' tried to revoke session owned by '%s'.",
                caller_sub,
                lease.oidc_subject,
            )
            return json.dumps({
                "success": False,
                "error_type": "AUTHORIZATION_DENIED",
                "message": "Cannot revoke a session belonging to another user.",
            }, indent=2)

        if conn_id and lease.connection_id and lease.connection_id != conn_id:
            logger.warning(
                "SECURITY: Cross-connection logout attempt! Connection '%s' tried to revoke session owned by '%s'.",
                conn_id,
                lease.connection_id,
            )
            return json.dumps({
                "success": False,
                "error_type": "AUTHORIZATION_DENIED",
                "message": "Cannot revoke a session belonging to another connection.",
            }, indent=2)

        revoked = global_session_manager.revoke_session(sid)

        if revoked:
            logger.info(
                "logout_session: revoked session %s... for user='%s'",
                sid[:8],
                caller_sub or lease.username,
            )
            # Best-effort: the connection-keyed lookup is authoritative (see authenticate_session).
            try:
                current_session_id.set(None)
                if not caller_sub:
                    current_audit_user.set(None)
            except Exception:
                pass  # context vars may not be settable outside an async frame

            return json.dumps({
                "success": True,
                "message": "Session revoked. The lease was released and its credential reference dropped (best-effort).",
            }, indent=2)

        return json.dumps({
            "success": False,
            "message": f"Session '{sid[:8]}...' not found or already expired.",
        }, indent=2)
