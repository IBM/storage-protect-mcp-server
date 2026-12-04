import copy
import functools
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from ..cli_wrapper import DsmAdmcWrapper, DsmServWrapper, ServermonWrapper

# Privilege hierarchy: defined once in ..config (PRIVILEGE_TIERS / PRIVILEGE_SATISFIES).

# ── SEC-INJECT: declarative name constraints (layer 1) ───────────────────────
# Maximum lengths per Storage Protect object kind.
SP_NAME_MAX = {
    "admin": 64, "node": 64, "devclass": 30, "library": 30, "drive": 30,
    "mgmtclass": 30, "domain": 30, "profile": 30, "schedule": 30, "script": 30,
    "backupset": 30, "stgpool": 30, "policyset": 30,
    # Not a documented SP kind: generic upper bound for other object names.
    "generic": 64,
}
# No whitespace; the first character may not be '-' (it could be read as an option).
SP_NAME_PATTERN = r"^[A-Za-z0-9_.+&][A-Za-z0-9_.+&\-]*$"
_SP_NAME_RE = re.compile(SP_NAME_PATTERN)
# Read-only queries may use SP wildcards ('*' and '%') in names.
SP_QUERY_NAME_PATTERN = r"^[A-Za-z0-9_.+&*%][A-Za-z0-9_.+&*%\-]*$"
_SP_QUERY_NAME_RE = re.compile(SP_QUERY_NAME_PATTERN)
# Comma-separated list of names (e.g. node_names).
SP_NAME_LIST_PATTERN = r"^[A-Za-z0-9_.+&*%][A-Za-z0-9_.+&*%,\-]*$"
_SP_NAME_LIST_RE = re.compile(SP_NAME_LIST_PATTERN)
# Single token: no whitespace, quotes, control characters or leading '-'.
SP_TOKEN_PATTERN = r"^[^\s\"'\x00-\x1f\x7f\-][^\s\"'\x00-\x1f\x7f]*$"
_SP_TOKEN_RE = re.compile(SP_TOKEN_PATTERN)

# Argument name -> Storage Protect object kind.  Applied to every tool that declares
# an argument of that name (schema pattern/maxLength + server-side validation).
SP_FIELD_KINDS: Dict[str, str] = {
    "node_name": "node", "client_name": "node", "current_name": "node",
    "new_name": "node", "target_client": "node", "agent_client": "node",
    "nodename": "node",
    "admin_name": "admin", "user_name": "admin", "username": "admin", "admin": "admin",
    "domain_name": "domain", "policy_group": "domain",
    "policy_set_name": "policyset", "policy_set": "policyset",
    "class_name": "mgmtclass",
    "pool_name": "stgpool", "stgpool": "stgpool", "stgpool_name": "stgpool",
    "target_pool": "stgpool", "source_pool": "stgpool",
    "schedule_name": "schedule", "script_name": "script",
    "library_name": "library", "library": "library", "drive_name": "drive",
    "device_class_name": "devclass", "devclass": "devclass",
    "profile_name": "profile", "backup_set_name": "backupset",
    "group_name": "generic", "server_name": "generic", "rule_name": "generic",
    "connection_name": "generic", "bucket_name": "generic", "cloud_type": "generic",
    "target_server": "generic", "target_server_name": "generic",
    "sub_rule_name": "generic", "subrule_name": "generic", "parent_rule_name": "generic",
    "hold_name": "generic", "threshold_name": "generic", "machine_name": "generic",
    "option_set_name": "generic", "option_set": "generic", "option_name": "generic",
    "container_name": "generic", "subscription_name": "generic",
    "media_name": "generic", "plan_file_name": "generic", "cloptset": "generic",
    "collocgroup": "generic",
    "source_name": "generic", "destination_name": "generic", "target_name": "generic",
    "object": "generic", "name": "generic",
    "retention_rule_name": "generic", "policy_name": "generic",
    "device_type_name": "generic", "primarylibmanager": "generic", "destination": "generic",
    "addadmin": "admin", "deladmin": "admin",
}
SP_LIST_FIELDS: Dict[str, str] = {"node_names": "node", "classes": "generic"}
# Single-token arguments (dates, times, numbers and similar short values).
SP_TOKEN_FIELDS = frozenset({
    "begindate", "enddate", "begintime", "endtime", "date", "time", "to_date", "to_time",
    "starttime", "start_time", "creation_date", "creation_time", "retention", "verexists",
    "verdeleted", "retextra", "retonly", "mount_limit", "serial", "job_id", "session_id",
    "command_id", "request_id", "retset_id", "message_number", "file_path",
    "status", "where_status", "type", "action", "activity", "dev_type", "lib_type",
    "element", "source_type", "destination_type", "virtual_path",
    "filespace", "file_space_name", "filespace_name", "fs_name",
    "hl_address", "ll_address", "user_id",
    # Volume names may be file paths (FILE/DISK device classes).
    "volume_name", "volume", "backup_volume",
})
# Longer single tokens than the default 64 characters.
SP_TOKEN_MAX: Dict[str, int] = {
    "file_path": 1024, "virtual_path": 1024, "filespace": 1024,
    "file_space_name": 1024, "filespace_name": 1024, "fs_name": 1024,
    "volume_name": 1024, "volume": 1024, "backup_volume": 1024,
}
# Free text interpolated inside double quotes: quotes and control characters are
# stripped (sanitize_sp_description), as the design specifies.
SP_SANITIZED_TEXT_FIELDS = frozenset({
    "description", "contact", "location", "message", "product", "product_info",
})
# Free text that cannot be sanitised without changing its meaning: reject quotes
# and control characters instead.
SP_STRICT_TEXT_FIELDS = frozenset({"directory", "volume_names", "option_value", "search", "device"})
# Script command lines: control characters are rejected (quote escaping is not confirmed).
SP_SCRIPT_LINE_FIELDS = frozenset({"line"})

YES_NO: Dict[str, Any] = {"type": "string", "enum": ["YES", "NO"]}


def sp_name(kind: str, description: str = "") -> Dict[str, Any]:
    """JSON-schema fragment for a Storage Protect object name of *kind*."""
    schema: Dict[str, Any] = {
        "type": "string",
        "pattern": SP_NAME_PATTERN,
        "maxLength": SP_NAME_MAX[kind],
    }
    if description:
        schema["description"] = description
    return schema


class SPValidationError(ValueError):
    """Raised when a tool argument fails validation.

    Carries only the *field* name — never the rejected value — so the error can be
    logged and returned to the client without echoing attacker-controlled input.
    """

    def __init__(self, field: str):
        super().__init__(f"Invalid value for '{field}'.")
        self.field = field


def validate_sp_identifier(name: str, field_name: str = "identifier", kind: str = "node") -> None:
    """SEC-INJECT: Validate that an SP entity identifier matches the allowlist pattern.

    Raises SPValidationError (a ValueError) if invalid, preventing parameter/command
    injection. The message never contains the rejected value.
    """
    if not name or not isinstance(name, str):
        raise SPValidationError(field_name)
    if len(name) > SP_NAME_MAX[kind] or not _SP_NAME_RE.match(name):
        raise SPValidationError(field_name)


_PASSWORD_FORBIDDEN = re.compile(r"[\s\x00-\x1f\x7f\"']")


def validate_sp_password(password: str, field_name: str = "password") -> None:
    """Reject passwords the command tokeniser cannot carry intact.

    Whitespace, quotes and control characters would be split or rejected by the
    command-line tokenisation (see C-6); refuse them up front with a clear error.
    """
    if not isinstance(password, str) or _PASSWORD_FORBIDDEN.search(password):
        raise SPValidationError(field_name)


_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def validate_text(value: Any, field_name: str, *, allow_quotes: bool) -> None:
    """Reject control characters (and double quotes unless *allow_quotes*)."""
    if not isinstance(value, str) or _CONTROL_RE.search(value):
        raise SPValidationError(field_name)
    if not allow_quotes and '"' in value:
        raise SPValidationError(field_name)
    if value.startswith("-"):
        raise SPValidationError(field_name)


def validate_enum(value: Any, field_name: str, allowed: Any) -> None:
    """Exact-membership check for enumerated arguments."""
    if value not in allowed:
        raise SPValidationError(field_name)


def sanitize_sp_description(description: str, max_len: int = 250) -> str:
    """Sanitize description strings by stripping quotes and control characters."""
    if not description or not isinstance(description, str):
        return ""
    # Strip quotes and every control character (CR, LF, TAB, NUL, ...)
    cleaned = re.sub(r"[\x00-\x1f\x7f\"']+", " ", description).strip()
    return cleaned[:max_len]


class ReadOnlyQuery:
    """Marker mixin: the command issues only QUERY/SELECT/DISPLAY statements.

    Place before the base class: ``class QueryNode(ReadOnlyQuery, BaseCommand)``.
    The plain class attribute takes precedence over the base ``is_read_only`` property.
    """

    is_read_only = True


class _CommandBase:
    """Behaviour shared by the three command families (C-12)."""

    @property
    def is_read_only(self) -> bool:
        """Explicit opt-in. Anything not declared read-only is treated as destructive."""
        return False

    @property
    def tool_type(self) -> str:
        return "read-only" if self.is_read_only else "destructive"

    @property
    def timeout_seconds(self) -> int:
        """Maximum execution duration for this command (seconds). Default: 30."""
        return 30

    # Set to False by commands whose "password" is an explicit credential that is
    # passed as a single argv element rather than embedded in a command string.
    validate_password_argument = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Make every concrete ``execute`` validate and sanitise its arguments first."""
        super().__init_subclass__(**kwargs)
        original = cls.__dict__.get("execute")
        if (
            original is None
            or getattr(original, "_sp_validated", False)
            or getattr(original, "__isabstractmethod__", False)
        ):
            return

        @functools.wraps(original)
        def execute(self: Any, arguments: Dict[str, Any], *a: Any, **kw: Any) -> str:
            return original(self, self.prepare_arguments(arguments or {}), *a, **kw)

        execute._sp_validated = True  # type: ignore[attr-defined]
        cls.execute = execute  # type: ignore[assignment]

    def _name_pattern(self) -> "re.Pattern[str]":
        return _SP_QUERY_NAME_RE if self.is_read_only else _SP_NAME_RE

    def prepare_arguments(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Validate *arguments* and return a copy with free-text fields sanitised.

        Raises SPValidationError (carrying only the field name) on failure.
        """
        self.validate(arguments)
        prepared = dict(arguments)
        for key in SP_SANITIZED_TEXT_FIELDS:
            if isinstance(prepared.get(key), str):
                prepared[key] = sanitize_sp_description(prepared[key])
        return prepared

    def validate(self, arguments: Dict[str, Any]) -> None:
        """SEC-INJECT layers 1-2: validate *arguments*; raise SPValidationError.

        Called by the tool dispatcher before any audit entry or subprocess exists,
        and again by ``execute`` as defence in depth.
        """
        declared = (self.args_schema.get("properties") or {})
        for key, value in arguments.items():
            if key.startswith("_") or value is None or value == "":
                continue
            prop = declared.get(key)
            if isinstance(prop, dict) and "enum" in prop:
                # SP keywords are case-insensitive; the SDK already enforces exact
                # enum values for network clients, so compare case-insensitively here.
                allowed = {str(item).casefold() for item in prop["enum"]}
                if str(value).casefold() not in allowed:
                    raise SPValidationError(key)
            if isinstance(prop, dict) and prop.get("type") in ("integer", "number"):
                # G-3: numeric arguments must be real numbers, never strings such as
                # "5 WAIT=YES"; honour declared minimum/maximum.
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise SPValidationError(key)
                if prop["type"] == "integer" and isinstance(value, float) and not value.is_integer():
                    raise SPValidationError(key)
                if "minimum" in prop and value < prop["minimum"]:
                    raise SPValidationError(key)
                if "maximum" in prop and value > prop["maximum"]:
                    raise SPValidationError(key)
                continue
            if key in SP_FIELD_KINDS:
                if (
                    not isinstance(value, str)
                    or len(value) > SP_NAME_MAX[SP_FIELD_KINDS[key]]
                    or not self._name_pattern().match(value)
                ):
                    raise SPValidationError(key)
            elif key in SP_LIST_FIELDS:
                if (
                    not isinstance(value, str)
                    or len(value) > 1024
                    or not _SP_NAME_LIST_RE.match(value)
                ):
                    raise SPValidationError(key)
            elif key in SP_TOKEN_FIELDS:
                if (
                    not isinstance(value, (str, int))
                    or len(str(value)) > SP_TOKEN_MAX.get(key, 64)
                    or not _SP_TOKEN_RE.match(str(value))
                ):
                    raise SPValidationError(key)
            elif key in SP_STRICT_TEXT_FIELDS:
                validate_text(value, key, allow_quotes=False)
            elif key in SP_SCRIPT_LINE_FIELDS:
                validate_text(value, key, allow_quotes=True)
            elif key in SP_SANITIZED_TEXT_FIELDS:
                if not isinstance(value, str):
                    raise SPValidationError(key)
            elif key == "password":
                if self.validate_password_argument:
                    validate_sp_password(value, key)
            elif key == "identity":
                pass  # secrets reference; the resolved value is checked by the command
            elif isinstance(value, str):
                # Fallback for any other string argument: no control characters.
                validate_text(value, key, allow_quotes=True)

    def validated_schema(self) -> Dict[str, Any]:
        """``args_schema`` with ``pattern`` / ``maxLength`` added for known name fields.

        The MCP SDK enforces these with jsonschema before the call reaches the
        dispatcher (``format`` is not enforced, so only pattern/maxLength/enum are used).
        """
        schema = copy.deepcopy(self.args_schema)
        pattern = SP_QUERY_NAME_PATTERN if self.is_read_only else SP_NAME_PATTERN
        for key, prop in (schema.get("properties") or {}).items():
            if not isinstance(prop, dict) or prop.get("type") != "string":
                continue
            if "enum" in prop or "pattern" in prop:
                continue
            if key in SP_FIELD_KINDS:
                prop["pattern"] = pattern
                prop["maxLength"] = SP_NAME_MAX[SP_FIELD_KINDS[key]]
            elif key in SP_LIST_FIELDS:
                prop["pattern"] = SP_NAME_LIST_PATTERN
                prop["maxLength"] = 1024
            elif key in SP_TOKEN_FIELDS:
                prop["pattern"] = SP_TOKEN_PATTERN
                prop["maxLength"] = SP_TOKEN_MAX.get(key, 64)
        return schema

    def _format_command_error(self, prefix: str, stdout: str, stderr: str) -> str:
        """Return comprehensive error text from both stdout and stderr."""
        stdout_text = (stdout or "").strip()
        stderr_text = (stderr or "").strip()
        error_parts = []
        if stdout_text:
            error_parts.append(f"Output: {stdout_text}")
        if stderr_text:
            error_parts.append(f"Error: {stderr_text}")
        error_text = "\n".join(error_parts) if error_parts else "Unknown error occurred"
        return f"{prefix}\n{error_text}"


class BaseCommand(_CommandBase, ABC):
    """Abstract base class for all dsmadmc commands exposed as MCP tools."""

    def __init__(self, cli: DsmAdmcWrapper):
        self.cli = cli

    @property
    @abstractmethod
    def name(self) -> str:
        """The tool name exposed to the MCP client."""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """The tool description exposed to the MCP client."""
        pass

    @property
    @abstractmethod
    def args_schema(self) -> Dict[str, Any]:
        """JSON schema describing the tool arguments."""
        pass

    @abstractmethod
    def execute(self, arguments: Dict[str, Any]) -> str:
        """Execute the command with the given arguments."""
        pass

    # ── ACC-1: privilege annotation ───────────────────────────────────────────
    @property
    def required_privilege(self) -> str:
        """
        Minimum SP privilege class required to execute this tool.
        Values (narrowest → broadest): 'any' | 'operator' | 'storage' | 'policy' | 'system'
        Default 'any' means any registered administrator can run it.
        Override in concrete command subclasses to restrict access.
        """
        return "any"

    def _execute_simple_query(self, query_cmd: str, timeout: Optional[int] = None) -> str:
        """Common pattern: run a simple query and return stdout or error."""
        stdout, stderr, code = self.cli.execute(
            query_cmd,
            timeout=timeout if timeout is not None else self.timeout_seconds,
            privilege=self.required_privilege,
        )
        if code != 0:
            return self._format_command_error("Error executing command:", stdout, stderr)
        return stdout

    def _execute_silent_query(self, query_cmd: str) -> str:
        """
        RG-3: Execute a command without logging the command string.
        Use for commands whose string contains a plaintext password
        (e.g. REGISTER ADMIN, REGISTER NODE, UPDATE ADMIN <pwd>).
        The command is forwarded to execute_silent() which suppresses
        all log output of the command string itself.
        """
        stdout, stderr, code = self.cli.execute_silent(
            query_cmd, timeout=self.timeout_seconds, privilege=self.required_privilege
        )
        if code != 0:
            return self._format_command_error("Error executing command:", stdout, stderr)
        return stdout

    # ── POL-2: password policy helpers ───────────────────────────────────────

    def _get_pw_min_length(self) -> int:
        """
        Query the SP server for the minimum password length (MINPWLENGTH option).
        Returns the configured value, or 15 as the safe default (IBM SP v8.1.16+).
        """
        stdout, _, code = self.cli.execute(
            "QUERY OPTION MINPWLENGTH", timeout=self.timeout_seconds, privilege="any"
        )
        if code != 0:
            return 15
        for line in stdout.splitlines():
            if "MINPWLENGTH" in line.upper():
                parts = line.strip().split(",")
                # -DATAONLY=YES comma output: option_name,current_value
                if len(parts) >= 2:
                    try:
                        return int(parts[-1].strip())
                    except ValueError:
                        pass
        return 15

    def _validate_password_policy(self, password: str) -> Optional[str]:
        """
        POL-2: Validate *password* against the server's active MINPWLENGTH policy.
        Returns an error message string if the password is invalid, or None if acceptable.
        """
        if not password:
            return "Password must not be empty."
        min_len = self._get_pw_min_length()
        if len(password) < min_len:
            return (
                f"Password is too short ({len(password)} characters). "
                f"Server policy requires at least {min_len} characters "
                f"(MINPWLENGTH={min_len}). "
                "Provide a longer password before retrying."
            )
        return None


class BaseOfflineCommand(_CommandBase, ABC):
    """Abstract base class for offline dsmserv utility commands."""

    def __init__(self, cli: DsmServWrapper):
        self.cli = cli

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        pass

    @property
    @abstractmethod
    def args_schema(self) -> Dict[str, Any]:
        pass

    @abstractmethod
    def execute(self, arguments: Dict[str, Any]) -> str:
        pass

    # ── ACC-1: offline commands require system privilege by default ───────────
    @property
    def required_privilege(self) -> str:
        """Offline dsmserv commands require System privilege."""
        return "system"

    def _execute_utility(self, command: str) -> str:
        """Execute and return output."""
        stdout, stderr, code = self.cli.execute(command, timeout=self.timeout_seconds)
        if code != 0:
            return self._format_command_error("Error executing utility:", stdout, stderr)
        return stdout


class BaseServermonCommand(_CommandBase, ABC):
    """Abstract base class for servermon commands."""

    def __init__(self, cli: ServermonWrapper):
        self.cli = cli

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        pass

    @property
    @abstractmethod
    def args_schema(self) -> Dict[str, Any]:
        pass

    @abstractmethod
    def execute(self, arguments: Dict[str, Any]) -> str:
        pass

    # ── ACC-1: servermon commands require at least operator privilege ─────────
    @property
    def required_privilege(self) -> str:
        """Servermon diagnostic commands require at least Operator privilege."""
        return "operator"

    def _execute_servermon(self, args: List[str]) -> str:
        stdout, stderr, code = self.cli.execute(args, timeout=self.timeout_seconds)
        if code != 0:
            return self._format_command_error("Error running servermon:", stdout, stderr)
        return stdout
