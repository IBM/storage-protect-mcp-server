from __future__ import annotations
import asyncio
import sys
import os
import uuid
import time
import logging
import re
import stat
import tempfile
from logging.handlers import RotatingFileHandler
import inspect
import jsonschema
import contextvars
from typing import Any, Sequence, List, Dict, Optional, Set, FrozenSet, Tuple
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.server import ServerRequestContext
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ContentBlock,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

# NR-1: Context variable holding the authenticated end-user identity / subject
current_audit_user: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("current_audit_user", default=None)
current_session_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("current_session_id", default=None)
current_request_privilege: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("current_request_privilege", default=None)
# C-2: authoritative (set-valued) privileges of the authenticated token; current_request_privilege is display-only
current_request_privileges: contextvars.ContextVar[Optional[FrozenSet[str]]] = contextvars.ContextVar("current_request_privileges", default=None)
# DAUTH-10: Context variable holding the active transport connection identifier
current_connection_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("current_connection_id", default=None)

import json
from .session import global_session_manager
from .config import (
    load_config,
    PRIVILEGE_TIERS,
    PRIVILEGE_SATISFIES,
    privilege_satisfies,
    privilege_set_satisfies,
)
from .privileges import discover_privileges, parse_session_security
from .cli_wrapper import DsmAdmcWrapper, DsmServWrapper, ServermonWrapper
from .commands.base import (
    BaseCommand, BaseOfflineCommand, BaseServermonCommand,
    SPValidationError, sanitize_sp_description,
)
from .cli_wrapper import current_execution_credentials


def reset_execution_state() -> None:
    """Reset task-local execution context variables to default state."""
    current_session_id.set(None)
    current_audit_user.set(None)
    current_request_privilege.set(None)
    current_request_privileges.set(None)
    current_execution_credentials.set(None)
    current_connection_id.set(None)

# ── Logging ──────────────────────────────────────────────────────────────────
# Security notes:
#   * The root logger must NOT run at DEBUG.  Third-party libraries (notably the
#     MCP SDK's SSE transport, which logs every raw POST body at DEBUG *before*
#     authorization) would otherwise write plaintext passwords into the
#     persistent log.  The "mcp" family is additionally pinned to WARNING so a
#     later global level change cannot re-expose it.
#   * Log files are created 0600 and log directories we create are 0700.
#   * The /tmp fallback is per-uid and strictly validated (no symlink, owned by
#     the service user); otherwise file logging is disabled (stderr only).
#   * A redacting filter scrubs credential-looking key/value pairs as a
#     defence-in-depth backstop.  It is not a substitute for the level policy.
_LOG_FILE_MODE = 0o600
_LOG_DIR_MODE = 0o700
_LOG_BACKUP_COUNT = 5
_SP_HANDLER_ATTR = "_sp_mcp_handler"
_legacy_artifacts: List[str] = []

# Libraries whose DEBUG output can contain request bodies, headers or tokens.
_QUIET_LOGGERS = ("mcp", "httpx", "httpx2", "httpcore", "httpcore2", "starlette")

_SENSITIVE_KEY = r"[\w.-]*(?:pass(?:word|wd|phrase)|pwd|secret|token|api[_-]?key|authorization)[\w.-]*"
_REDACT_KV = re.compile(
    r"(?P<key>\\?[\"']?" + _SENSITIVE_KEY + r"\\?[\"']?\s*[:=]\s*)"
    r"(?P<val>\\?\"(?:[^\"\\]|\\.)*\\?\"|\\?'(?:[^'\\]|\\.)*\\?'|[^\s,;&}\]\\]+)",
    re.IGNORECASE,
)
_REDACT_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_REDACTED = "***REDACTED***"


def _redact(text: str) -> str:
    """Mask credential-looking values in an already-formatted log message."""
    text = _REDACT_BEARER.sub(lambda m: m.group(1) + _REDACTED, text)
    return _REDACT_KV.sub(lambda m: m.group("key") + _REDACTED, text)


class _RedactingFilter(logging.Filter):
    """Defence-in-depth: scrub password/token/secret values from every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = _redact(message)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True


class _SecureRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that always creates/keeps its files at mode 0600."""

    def _open(self):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.baseFilename, flags, _LOG_FILE_MODE)
        try:
            os.fchmod(fd, _LOG_FILE_MODE)  # tighten files left by older versions
        except OSError:
            pass  # not owner, or append-only attribute set — keep going
        return os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors)


def _prepare_log_dir(path: str, strict: bool) -> None:
    """
    Ensure ``path`` is a usable log directory.

    strict=False: administrator-provisioned location (SP_MCP_LOG_DIR / /var/log).
                  Created 0700 if missing; an existing directory is left alone.
    strict=True:  shared-location fallback (/tmp).  Must be a real directory
                  (not a symlink) owned by the current user, and is forced to
                  0700.  Anything else raises OSError so we never write into a
                  directory another user pre-created.
    """
    if not strict:
        os.makedirs(path, mode=_LOG_DIR_MODE, exist_ok=True)
        if not os.path.isdir(path):
            raise NotADirectoryError(path)
        return

    try:
        os.mkdir(path, _LOG_DIR_MODE)
    except FileExistsError:
        pass
    st = os.lstat(path)  # lstat: do not follow a planted symlink
    if not stat.S_ISDIR(st.st_mode):
        raise PermissionError(f"{path} is not a real directory")
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        raise PermissionError(f"{path} is not owned by the current user")
    if st.st_mode & 0o077:
        os.chmod(path, _LOG_DIR_MODE)


def _fallback_log_dir() -> str:
    uid = os.geteuid() if hasattr(os, "geteuid") else "user"
    return os.path.join(tempfile.gettempdir(), f"ibm-sp-mcp-server-{uid}")


def _find_legacy_log_artifacts(primary_dir: str) -> List[str]:
    """
    Return log files written by versions before the credential-logging fix.

    Those versions persisted raw request bodies (including passwords) at DEBUG and
    created files world-readable.  We report:
      * anything in the old predictable fallback dir (never written by this version);
      * log files/backups in the primary dir that are still group/other-accessible
        (i.e. not yet tightened by this version).
    """
    found: List[str] = []
    legacy_fallback = os.path.join(tempfile.gettempdir(), "ibm-sp-mcp-server")
    names = ["mcp-server.log"] + [f"mcp-server.log.{i}" for i in range(1, _LOG_BACKUP_COUNT + 1)]
    for name in names:
        path = os.path.join(legacy_fallback, name)
        if os.path.isfile(path):
            found.append(path)
        path = os.path.join(primary_dir, name)
        try:
            if os.path.isfile(path) and stat.S_IMODE(os.stat(path).st_mode) & 0o077:
                found.append(path)
        except OSError:
            pass
    return found


def _create_file_handler():
    """Return (handler, log_file) for the first usable location, else (None, None)."""
    primary = os.environ.get("SP_MCP_LOG_DIR", "/var/log/ibm-sp-mcp-server")
    _legacy_artifacts[:] = _find_legacy_log_artifacts(primary)
    for log_dir, strict in ((primary, False), (_fallback_log_dir(), True)):
        log_file = os.path.join(log_dir, "mcp-server.log")
        try:
            _prepare_log_dir(log_dir, strict)
            handler = _SecureRotatingFileHandler(
                log_file,
                maxBytes=10 * 1024 * 1024,  # 10MB
                backupCount=_LOG_BACKUP_COUNT,
                encoding="utf-8",
            )
        except OSError:
            continue
        # Tighten rotated backups written by earlier versions (0644).
        for i in range(1, _LOG_BACKUP_COUNT + 1):
            try:
                os.chmod(f"{log_file}.{i}", _LOG_FILE_MODE)
            except OSError:
                pass
        return handler, log_file
    return None, None


def _resolve_log_level() -> int:
    name = os.environ.get("SP_MCP_LOG_LEVEL", "INFO").upper()
    level = logging.getLevelName(name)
    # Default INFO.  Even if set to DEBUG, third-party DEBUG (e.g. the MCP SDK
    # logging raw request bodies) stays blocked by _QUIET_LOGGERS.
    return level if isinstance(level, int) else logging.INFO


# Configure logging with both file and stderr output
def setup_logging():
    """Configure logging with file rotation and stderr output."""
    # Create formatters (NR-5: ISO 8601 UTC timestamping)
    detailed_formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s',
        datefmt='%Y-%m-%dT%H:%M:%SZ'
    )
    detailed_formatter.converter = time.gmtime
    simple_formatter = logging.Formatter('%(levelname)s: %(message)s')
    redactor = _RedactingFilter()

    handlers = []
    file_handler, log_file = _create_file_handler()
    if file_handler is not None:
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(detailed_formatter)
        file_handler.addFilter(redactor)
        handlers.append(file_handler)

    # Console handler (stderr) - less verbose for console
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(simple_formatter)
    console_handler.addFilter(redactor)
    handlers.append(console_handler)

    # Configure root logger (idempotent: drop handlers from a previous call)
    root_logger = logging.getLogger()
    for h in list(root_logger.handlers):
        if getattr(h, _SP_HANDLER_ATTR, False):
            root_logger.removeHandler(h)
            h.close()
    root_logger.setLevel(_resolve_log_level())
    for h in handlers:
        setattr(h, _SP_HANDLER_ATTR, True)
        root_logger.addHandler(h)

    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    # Get our logger
    logger = logging.getLogger("ibm-sp-mcp-server")
    if _legacy_artifacts:
        logger.warning(
            "SECURITY: log files written by an earlier version may contain "
            "plaintext credentials from HTTP/SSE or authenticate_session requests: "
            "%s. Delete them (including rotated backups and any copies forwarded "
            "to log collectors/backups) and rotate any affected passwords. "
            "See docs/guides/security-advisory-log-credentials.md.",
            ", ".join(_legacy_artifacts),
        )

    if log_file:
        logger.info("Logging initialized. Log file: %s", log_file)
    else:
        logger.warning(
            "Logging initialized WITHOUT a log file: no secure log directory is "
            "available. Set SP_MCP_LOG_DIR to a directory writable by the service "
            "user."
        )
        return logger

    log_dir = os.path.dirname(log_file)
    try:
        if os.stat(log_dir).st_mode & 0o007:
            logger.warning(
                "SECURITY: log directory %s is accessible to 'other' users. "
                "Restrict it: chmod 750 (or 700) %s", log_dir, log_dir,
            )
    except OSError:
        pass

    return logger

# Module logger only; handlers are attached by setup_logging(), which every entry
# point calls *after* secure_startup() (C-8).
logger = logging.getLogger("ibm-sp-mcp-server")


def _validate_session_security(admc_cli: DsmAdmcWrapper, config) -> None:
    """
    NET-1: Assert that every configured SP service account has SESSIONSECURITY=STRICT.

    For each privilege tier with a configured credential, queries IBM SP via
    QUERY ADMIN <admin_id> FORMAT=DETAILED and checks:
      - Session Security: Strict
      - Transport Method: TLS 1.2 or TLS 1.3  (advisory — blank is also accepted)

    Refuses server startup (sys.exit(1)) if:
      - The query fails (wrong credentials, SP unreachable)
      - Session Security is not 'Strict'
      - Transport Method is present but contains no 'TLS'

    CRED-1: Uses credential_for() to resolve the admin ID for each tier so
            the check works with both per-module and legacy single credentials.

    Override for testing only:
      Set SP_MCP_SKIP_SECURITY_CHECKS=1 to bypass this check.
      NEVER use this in production.
    """
    if os.environ.get("SP_MCP_SKIP_SECURITY_CHECKS") == "1":
        # RG-1: Distinguish test bypass from a misconfigured production deployment.
        # In production (SP_MCP_ENV=production) this variable must never be set.
        if os.environ.get("SP_MCP_ENV", "").lower() == "production":
            logger.error(
                "SECURITY [RG-1]: SP_MCP_SKIP_SECURITY_CHECKS=1 is set but "
                "SP_MCP_ENV=production. "
                "PRODUCTION UNSAFE — all session security checks are disabled. "
                "Unset SP_MCP_SKIP_SECURITY_CHECKS before running in production."
            )
            sys.exit(1)
        logger.warning(
            "NET-1: SESSIONSECURITY check SKIPPED (SP_MCP_SKIP_SECURITY_CHECKS=1). "
            "Do not use this override in production. "
            "Set SP_MCP_ENV=production to prevent this bypass on production hosts."
        )
        return

    # Collect the unique admin IDs and their configured credential tiers.
    # With per-module credentials, there may be up to 5 distinct accounts.
    # With a legacy single credential, there is exactly 1.
    account_tiers: Dict[str, str] = {}
    for tier in PRIVILEGE_TIERS:
        cred = config.credentials.get(tier)
        if cred and cred.admin_id not in account_tiers:
            account_tiers[cred.admin_id] = tier
    if config.admin_id and config.admin_password and config.admin_id not in account_tiers:
        account_tiers[config.admin_id] = "system"

    if not account_tiers:
        logger.warning(
            "NET-1: No service account credentials configured — "
            "cannot validate session security. Skipping check."
        )
        return

    for admin_id, tier in account_tiers.items():
        stdout, stderr, code = admc_cli.execute(
            f"QUERY ADMIN {admin_id} FORMAT=DETAILED",
            privilege=tier,
        )

        if code != 0:
            logger.error(
                "SECURITY [NET-1]: Cannot query service account '%s'. "
                "Verify credentials and SP server connectivity. stderr: %s",
                admin_id, stderr.strip()
            )
            sys.exit(1)

        # C-3: label-first / value-based parsing — no positional CSV assumptions.
        session_security, transport_method = parse_session_security(stdout)

        if session_security.lower() != "strict":
            logger.error(
                "SECURITY [NET-1]: Service account '%s' has SESSIONSECURITY=%s. "
                "Required value: Strict. "
                "Remediate on the SP server: UPDATE ADMIN %s SESSIONSECURITY=STRICT",
                admin_id,
                session_security if session_security else "(unknown — not in QUERY ADMIN output)",
                admin_id,
            )
            sys.exit(1)

        if transport_method and "TLS" not in transport_method.upper():
            logger.error(
                "SECURITY [NET-1]: Service account '%s' transport method is '%s'. "
                "TLS 1.2 or TLS 1.3 required.",
                admin_id, transport_method
            )
            sys.exit(1)

        logger.info(
            "NET-1: Session security check passed — account '%s': "
            "Session Security=%s, Transport Method=%s",
            admin_id,
            session_security,
            transport_method if transport_method else "(not reported)",
        )


# ── POL-4: privilege tiers that require audit trail correlation entries ────────
def _tool_schema(cmd) -> Dict[str, Any]:
    """Input schema advertised to clients: declarative SEC-INJECT constraints included."""
    builder = getattr(cmd, "validated_schema", None)
    return builder() if callable(builder) else cmd.args_schema


_WRITE_PRIVILEGES: Set[str] = {"system", "policy", "storage", "operator"}


def _privilege_satisfies_for_session(session, required_privilege: str) -> bool:
    return privilege_set_satisfies(session.privilege_classes, required_privilege)


def _check_session_target_server(session, config) -> Optional[str]:
    """
    DAUTH-7: Return an error message if the session's target_server does not
    match the active server configuration, or None if the binding is valid.

    If the session was created without a target_server (i.e. single-server
    deployment), the check is skipped and None is returned.  Enforcement only
    activates when the session carries an explicit target_server value —
    protecting multi-server deployments from cross-server session reuse.
    """
    if not session.target_server:
        # Single-server deployment or target_server not specified at login —
        # no binding to enforce.
        return None

    config_address = getattr(config, "server_address", None)
    if not config_address:
        # No server address in config — cannot validate; log a warning and allow.
        logger.warning(
            "DAUTH-7: Session lease for user='%s' carries target_server='%s' "
            "but no server_address is set in config. Binding check skipped.",
            session.username,
            session.target_server,
        )
        return None

    if session.target_server != config_address:
        logger.warning(
            "SECURITY [DAUTH-7]: Cross-server session reuse attempt detected. "
            "Session user='%s' was authenticated against target_server='%s' "
            "but this MCP server is configured for server_address='%s'. "
            "Request denied.",
            session.username,
            session.target_server,
            config_address,
        )
        return (
            f"Session was authenticated against server '{session.target_server}' "
            f"but this MCP server manages '{config_address}'. "
            "Please authenticate a new session against the correct server."
        )

    return None


def _check_lockout_policy(admc_cli: DsmAdmcWrapper) -> None:
    """
    POL-3: Warn if IBM SP's account lockout threshold is disabled (limit = 0).
    Default at installation is 0 (disabled), which allows unlimited brute-force attempts.
    Recommended remediation: SET INVALIDPWLIMIT 5
    """
    stdout, _, code = admc_cli.execute("QUERY STATUS", privilege="any")
    if code != 0:
        logger.warning(
            "POL-3: Could not query SP server status for lockout check."
        )
        return

    for line in stdout.splitlines():
        if "Invalid Sign-on Attempt Limit" in line or "INVALIDPWLIMIT" in line.upper():
            parts = line.split(":")
            if len(parts) >= 2:
                val = parts[-1].strip().rstrip(",")
                if val == "0" or val == "" or val.lower() == "unlimited":
                    logger.warning(
                        "SECURITY [POL-3]: IBM SP account lockout is DISABLED "
                        "(Invalid Sign-on Attempt Limit = %s). "
                        "Brute-force attacks on SP accounts are unrestricted. "
                        "Remediate on SP server: SET INVALIDPWLIMIT 5",
                        val,
                    )
                else:
                    logger.info(
                        "POL-3: Account lockout threshold = %s. OK.", val
                    )
            return

    logger.warning(
        "POL-3: Could not determine lockout policy from QUERY STATUS output. "
        "Manually verify: SET INVALIDPWLIMIT 5 on the SP server."
    )


def create_mcp_server(
    server_name: str,
    tool_classes: List[Any],
    allowed_modes: Optional[List[str]] = None,
    admc_cli: Optional[DsmAdmcWrapper] = None,
    serv_cli: Optional[DsmServWrapper] = None,
    mon_cli: Optional[ServermonWrapper] = None,
    config: Optional[Any] = None,
    transport: str = "stdio",
):
    """
    Creates an MCP Server instance populated with the provided tool command classes.

    Args:
        server_name: The name of the MCP server.
        tool_classes: A list of command classes to instantiate and register.
        allowed_modes: List of allowed modes (e.g. ["read-only", "destructive"]).
                       If None, all modes are allowed.
        admc_cli: Optional pre-configured DsmAdmcWrapper instance (injected in tests).
        serv_cli: Optional pre-configured DsmServWrapper instance (injected in tests).
        mon_cli: Optional pre-configured ServermonWrapper instance (injected in tests).
        config: Optional pre-loaded ServerConfig instance (injected in tests).
        transport: "stdio" (default) or "http".  With "http", a tool call that carries no
                   authenticated privilege context is denied (fail closed, OA-8).
    """

    # Load configuration
    if config is None:
        config = load_config()

    # Initialize CLI wrappers
    if admc_cli is None:
        admc_cli = DsmAdmcWrapper(config)
    if serv_cli is None:
        serv_cli = DsmServWrapper(config)
    if mon_cli is None:
        mon_cli = ServermonWrapper(config)

    # ── NET-1: validate SP session security before registering any tools ──────
    _validate_session_security(admc_cli, config)

    # ── POL-3: warn if account lockout threshold is disabled ──────────────────
    _check_lockout_policy(admc_cli)

    # ── ACC-2: determine account privilege and narrow tool registration ───────
    auth_mode = os.environ.get("SP_MCP_AUTH_MODE", "service_account").lower()
    account_privileges: FrozenSet[str] = frozenset({"any"})

    if auth_mode == "dynamic":
        # In dynamic authentication mode, end users authenticate on-demand.
        # Bypass startup service-account privilege filtering so all tools are registered.
        satisfies: Set[str] = set(PRIVILEGE_TIERS)
        account_privileges = frozenset(PRIVILEGE_TIERS)
        logger.info(
            "ACC-2: SP_MCP_AUTH_MODE=dynamic active. Bypassing service account filtering; "
            "registering all tools: %s",
            sorted(satisfies),
        )
    else:
        # C-4(c): query each distinct configured service account once using its own configured
        # credential tier and union the privilege classes they hold (C-3). A tool is registered
        # only if a configured account satisfies it AND a credential is configured for its tier.
        account_queries: List[Tuple[str, str]] = []
        queried: Set[str] = set()
        for tier in PRIVILEGE_TIERS:
            cred = config.credentials.get(tier)
            if cred and cred.admin_id not in queried:
                queried.add(cred.admin_id)
                account_queries.append((cred.admin_id, tier))
        if config.admin_id and config.admin_password and config.admin_id not in queried:
            queried.add(config.admin_id)
            account_queries.append((config.admin_id, "system"))

        held: Set[str] = {"any"}
        discovered = False
        for account_id, tier in account_queries:
            privs = discover_privileges(
                lambda cmd, t=tier: admc_cli.execute(cmd, privilege=t),
                account_id,
            )
            if privs is None:
                logger.warning(
                    "ACC-2: Could not determine SP privilege for '%s' using tier '%s'. "
                    "Defaulting to 'any' (read-only tools only).",
                    account_id,
                    tier,
                )
                continue
            discovered = True
            held |= privs
        account_privileges = frozenset(held)
        satisfies = set()
        for tier in account_privileges:
            satisfies |= PRIVILEGE_SATISFIES.get(tier, PRIVILEGE_SATISFIES["any"])
        logger.info(
            "ACC-2: Service account(s) %s hold SP privilege(s) %s%s. Will register tools requiring: %s",
            ", ".join(queried) or "(none)", sorted(account_privileges),
            "" if discovered or not queried else " (discovery failed)",
            sorted(satisfies),
        )
    # ─────────────────────────────────────────────────────────────────────────

    commands = {}

    # Instantiate commands
    for obj in tool_classes:
        try:
            inst = None
            if inspect.isclass(obj) and issubclass(obj, BaseCommand) and obj is not BaseCommand:
                inst = obj(admc_cli)
            elif inspect.isclass(obj) and issubclass(obj, BaseOfflineCommand) and obj is not BaseOfflineCommand:
                inst = obj(serv_cli)
            elif inspect.isclass(obj) and issubclass(obj, BaseServermonCommand) and obj is not BaseServermonCommand:
                inst = obj(mon_cli)

            if inst is None:
                continue

            # ── ACC-2: privilege gate ─────────────────────────────────────────
            tool_priv = getattr(inst, "required_privilege", "any")
            if tool_priv not in satisfies:
                logger.info(
                    "ACC-2: Skipping tool '%s' — requires '%s', account satisfies: %s",
                    inst.name, tool_priv, satisfies,
                )
                continue

            if auth_mode != "dynamic" and config.credential_for(tool_priv) is None:
                logger.info(
                    "ACC-2: Skipping tool '%s' — requires '%s', but no configured credential satisfies it.",
                    inst.name, tool_priv,
                )
                continue

            # Legacy --mode filter (kept for backward compatibility)
            if allowed_modes and "full" not in allowed_modes:
                tool_type = getattr(inst, "tool_type", "destructive")
                if tool_type not in allowed_modes:
                    continue

            commands[inst.name] = inst

        except Exception as e:
            logger.error("Failed to instantiate command %s: %s", obj, e)

    logger.info(
        "ACC-2: Registered %d tools for privilege(s) %s.",
        len(commands), sorted(account_privileges),
    )

    # Create MCP Server (mcp 2.x: handlers are passed to the constructor as on_* callables)
    async def handle_list_tools(
        ctx: ServerRequestContext, params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=[
            Tool(name=cmd.name, description=cmd.description, input_schema=_tool_schema(cmd))
            for cmd in commands.values()
        ])

    async def handle_call_tool(
        ctx: ServerRequestContext, params: CallToolRequestParams
    ) -> CallToolResult:
        # Contract kept from mcp 1.x: any exception becomes an isError result, never a
        # protocol-level failure.
        try:
            content = await _call_tool(params.name, params.arguments)
        except Exception as e:
            return CallToolResult(content=[TextContent(type="text", text=str(e))], isError=True)
        return CallToolResult(content=content)

    async def _call_tool(
        name: str, arguments: dict | None
    ) -> list[ContentBlock]:
        if name not in commands:
            raise ValueError(f"Unknown tool: {name}")

        cmd = commands[name]
        tool_privilege = getattr(cmd, "required_privilege", "any")

        # mcp 2.x no longer validates arguments against the advertised input schema
        # (mcp 1.x did, inside the call_tool decorator); keep that gate here so a
        # schema-invalid call never reaches authentication, auditing or execute().
        try:
            jsonschema.validate(arguments or {}, _tool_schema(cmd))
        except jsonschema.ValidationError as e:
            raise ValueError(f"Input validation error: {e.message}") from e

        # ── Dynamic Auth Challenge Interceptor ──────────────────────────────
        auth_mode = os.environ.get("SP_MCP_AUTH_MODE", "service_account").lower()
        session = None
        delegated_credentials: Optional[Tuple[str, str]] = None
        if auth_mode == "dynamic" and name != "authenticate_session":
            current_sub = current_audit_user.get()  # Injected by OIDC middleware
            conn_id = current_connection_id.get()   # Injected by SSE transport handler

            # 1. Resolve candidate session ID (Strict Order — DAUTH-10)
            candidate_sid = (
                (arguments and arguments.get("_session_id"))
                or current_session_id.get()
                or global_session_manager.get_session_id_for_connection(conn_id)
                or (
                    global_session_manager.get_session_id_for_connection("stdio")
                    if not conn_id
                    else None
                )
            )

            challenge_payload = {
                "is_error": True,
                "error_type": "AUTHENTICATION_REQUIRED",
                "message": "Authentication required. Please provide your IBM Storage Protect administrator credentials.",
                "challenge": {
                    "server": getattr(config, "server_address", "default"),
                    "required_fields": ["username", "password"],
                    "supported_schemes": ["basic_delegated", "oidc_bearer"],
                    "auth_tool": "authenticate_session",
                },
            }

            if not candidate_sid:
                logger.info(
                    "Dynamic auth challenge triggered for tool='%s' (no active session)",
                    name,
                )
                return [TextContent(type="text", text=json.dumps(challenge_payload, indent=2))]

            session = global_session_manager.get_session(candidate_sid)
            if session is None:
                logger.info(
                    "Dynamic auth challenge triggered for tool='%s' (session not found or expired)",
                    name,
                )
                return [TextContent(type="text", text=json.dumps(challenge_payload, indent=2))]

            # 2. Strict Principal & Connection Verification (Anti-Hijacking / Anti-IDOR — DAUTH-10)
            if session.oidc_subject and session.oidc_subject != current_sub:
                logger.warning(
                    "SECURITY: Cross-client session use attempt! OIDC subject '%s' "
                    "attempted to use session belonging to '%s'.",
                    current_sub, session.oidc_subject,
                )
                return [TextContent(type="text", text=json.dumps({
                    "is_error": True,
                    "error_type": "AUTHORIZATION_DENIED",
                    "message": "Session does not belong to the authenticated user.",
                }))]

            if conn_id and session.connection_id and session.connection_id != conn_id:
                logger.warning(
                    "SECURITY: Cross-transport session use attempt! Network caller (conn='%s') "
                    "attempted to use session bound to connection '%s'.",
                    conn_id, session.connection_id,
                )
                return [TextContent(type="text", text=json.dumps({
                    "is_error": True,
                    "error_type": "AUTHORIZATION_DENIED",
                    "message": "Cross-transport session access denied.",
                }))]

            # 3. Target Server Verification (DAUTH-7)
            target_err = _check_session_target_server(session, config)
            if target_err:
                return [TextContent(type="text", text=json.dumps({
                    "is_error": True,
                    "error_type": "AUTHORIZATION_DENIED",
                    "message": target_err,
                }))]

            # 4. Privilege Verification
            if not _privilege_satisfies_for_session(session, tool_privilege):
                return [TextContent(type="text", text=json.dumps({
                    "is_error": True,
                    "error_type": "AUTHORIZATION_DENIED",
                    "message": "Authenticated session does not have the privilege required by this tool.",
                }))]

            # In single-tenant stdio mode where no OIDC subject was bound, set username for attribution
            if not session.oidc_subject:
                current_audit_user.set(session.username)

            # A lease whose password was cleared (revoked/expired mid-call) must not run
            # anything, and in particular must not fall back to the service account.
            if not session.password:
                return [TextContent(type="text", text=json.dumps(challenge_payload, indent=2))]

            # Applied just before execution (after every early return below) so the
            # delegated credentials never outlive a rejected call.
            delegated_credentials = (session.username, session.password)

        # ── OA-8 & INT-2: Enforce live OIDC request privilege & token lifetime at call time ──
        effective_privileges: Optional[FrozenSet[str]] = None
        conn_id = current_connection_id.get()
        session_ctx = None
        if conn_id:
            from .http_server import get_sse_session_context
            session_ctx = get_sse_session_context(conn_id)
            if session_ctx:
                # 1. Token Lifetime & Expiration Gate (OA-8 / CWE-613)
                if session_ctx.active_exp and time.time() > session_ctx.active_exp:
                    logger.warning(
                        "SECURITY (OA-8): Tool execution blocked! OIDC token for stream '%s' (owner='%s') expired at %f (now=%f).",
                        conn_id, session_ctx.owner_sub, session_ctx.active_exp, time.time(),
                    )
                    return [TextContent(type="text", text=json.dumps({
                        "is_error": True,
                        "error_type": "AUTHENTICATION_REQUIRED",
                        "message": "OIDC access token has expired. Please re-authenticate.",
                    }))]
                effective_privileges = session_ctx.privileges()

        if effective_privileges is None:
            ctx_set = current_request_privileges.get()
            if ctx_set is not None:
                effective_privileges = frozenset(ctx_set)
            else:
                single = current_request_privilege.get()
                if single is not None:
                    effective_privileges = frozenset({single})

        # If running on network/HTTP transport and effective privilege cannot be determined, fail closed
        if transport.lower() == "http" and effective_privileges is None:
            return [TextContent(type="text", text=json.dumps({
                "is_error": True,
                "error_type": "AUTHORIZATION_DENIED",
                "message": "Missing OIDC authorization claims for request.",
            }))]

        if effective_privileges is not None and not privilege_set_satisfies(effective_privileges, tool_privilege):
            return [TextContent(type="text", text=json.dumps({
                "is_error": True,
                "error_type": "AUTHORIZATION_DENIED",
                "message": "OIDC token does not have the privilege required by this tool.",
            }))]

        # ── SEC-INJECT: validate before any audit entry or subprocess exists ──
        # A rejected call executed nothing, so it must not produce a POL-4 entry.
        try:
            if hasattr(cmd, "validate"):
                cmd.validate(arguments or {})
        except SPValidationError as e:
            current_execution_credentials.set(None)
            logger.warning("SEC-INJECT: tool='%s' rejected invalid argument '%s'", name, e.field)
            return [TextContent(type="text", text=json.dumps({
                "is_error": True,
                "error_type": "VALIDATION_ERROR",
                "field": e.field,
                "message": f"Invalid value for argument '{e.field}'.",
            }))]

        if delegated_credentials is not None:
            current_execution_credentials.set(delegated_credentials)

        # ── POL-4: emit attribution scratchpad entry for write operations ─────
        correlation_id = None
        try:
            if tool_privilege in _WRITE_PRIVILEGES:
                correlation_id = uuid.uuid4().hex[:12]
                # NR-1 / POL-4: Compound attribution in dynamic mode; standard user_id in service_account mode
                if session:
                    oidc_user = session.oidc_subject or current_audit_user.get() or "local"
                    raw_msg = (
                        f"MCP_AUDIT oidc_user={oidc_user} "
                        f"sp_admin={session.username} "
                        f"tool={name} "
                        f"priv={tool_privilege} "
                        f"corr={correlation_id}"
                    )
                else:
                    user_id = (session_ctx.owner_sub if session_ctx else None) or current_audit_user.get() or os.environ.get("SP_MCP_USER") or "local"
                    raw_msg = (
                        f"MCP_AUDIT user={user_id} "
                        f"tool={name} "
                        f"priv={tool_privilege} "
                        f"corr={correlation_id}"
                    )
                # Sanitize audit message for SP scratchpad: remove quotes and control
                # characters (a newline could forge a log/ACTLOG line) and truncate.
                sanitized_msg = sanitize_sp_description(raw_msg, 250)
                logger.info("POL-4: Emitting audit correlation: %s", sanitized_msg)
                strict_audit = os.environ.get("SP_MCP_STRICT_AUDIT", "0") == "1"
                try:
                    # Documented syntax: DEFINE SCRATCHPADENTRY major minor subject
                    # LINE=n DATA="text". Tool names (snake_case) and the hex correlation
                    # id only use characters allowed in the category/subject fields.
                    _stdout, _stderr, _code = await asyncio.to_thread(
                        admc_cli.execute,
                        f'DEFINE SCRATCHPADENTRY MCP_AUDIT {name} {correlation_id} '
                        f'LINE=1 DATA="{sanitized_msg}"',
                        privilege=tool_privilege,
                    )
                    if _code != 0:
                        # RG-4 / NR-4: Explicit ERROR so SIEM/log aggregators can detect audit gaps.
                        logger.error(
                            "SECURITY [POL-4 / RG-4 / NR-4]: Audit write FAILED for tool='%s' "
                            "corr=%s (SP returned code %d: %s). "
                            "%s"
                            "Verify SCRATCHPADENTRY write permission for the service account.",
                            name, correlation_id, _code, (_stderr or "no detail").strip(),
                            "Execution ABORTED due to SP_MCP_STRICT_AUDIT=1. " if strict_audit else "Write operation will proceed but this event has no ACTLOG record. ",
                        )
                        if strict_audit:
                            raise RuntimeError(
                                f"Strict audit failure: unable to record ACTLOG entry ({_stderr or 'code ' + str(_code)})"
                            )
                except Exception as audit_exc:
                    if strict_audit and not isinstance(audit_exc, RuntimeError):
                        logger.error(
                            "SECURITY [POL-4 / RG-4 / NR-4]: Audit write raised exception for "
                            "tool='%s' corr=%s: %s. Execution ABORTED due to SP_MCP_STRICT_AUDIT=1.",
                            name, correlation_id, audit_exc,
                        )
                        raise RuntimeError(f"Strict audit failure: {audit_exc}") from audit_exc
                    elif not strict_audit:
                        # RG-4: Promoted from WARNING to ERROR for SIEM detectability.
                        logger.error(
                            "SECURITY [POL-4 / RG-4]: Audit write raised exception for "
                            "tool='%s' corr=%s: %s. "
                            "Write operation will proceed but this event has no ACTLOG record.",
                            name, correlation_id, audit_exc,
                        )
                    else:
                        raise

            result = await asyncio.to_thread(cmd.execute, arguments or {})
            if correlation_id:
                logger.info(
                    "POL-4: Tool '%s' completed. SP ACTLOG correlation key: %s",
                    name, correlation_id,
                )
            return [TextContent(type="text", text=result)]
        except SPValidationError as e:
            logger.warning("SEC-INJECT: tool='%s' rejected invalid argument '%s'", name, e.field)
            return [TextContent(type="text", text=json.dumps({
                "is_error": True,
                "error_type": "VALIDATION_ERROR",
                "field": e.field,
                "message": f"Invalid value for argument '{e.field}'.",
            }))]
        except Exception as e:
            logger.error("Error executing tool %s: %s", name, e)
            return [TextContent(type="text", text=f"Error: {str(e)}")]
        finally:
            current_execution_credentials.set(None)

    return Server(server_name, on_list_tools=handle_list_tools, on_call_tool=handle_call_tool)

async def run_server(server: Server):
    """Run the server using stdio transport."""
    from .session import start_periodic_session_cleanup
    cleanup_task = asyncio.create_task(start_periodic_session_cleanup(300))
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options()
            )
    finally:
        cleanup_task.cancel()
