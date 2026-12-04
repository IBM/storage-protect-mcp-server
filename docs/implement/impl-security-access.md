# Implementation: Access Management

* **Domain**: Access Management
* **Analysis reference**: [`docs/analysis/security-design-analysis.md § 3`](../analysis/security-design-analysis.md)
* **Gaps addressed**: A1, A2, A3, A4
* **Files changed**: `src/sp_mcp_server/commands/base.py`, `src/sp_mcp_server/mcp_factory.py`, `src/sp_mcp_server/cli_wrapper.py`, all command files under `src/sp_mcp_server/commands/`

---

## Overview

The static access-management controls are implemented, but dynamic-session and OIDC request authorization are not complete. Source remediation must add a call-time gate and negative tests before all access gaps can be considered closed.

The implemented static controls are:

| ID | Change | Gaps closed |
|----|--------|-------------|
| ACC-1 | Add `required_privilege` property to `BaseCommand`, `BaseOfflineCommand`, `BaseServermonCommand` | A1, A2 |
| ACC-2 | Self-narrowing tool registration in `mcp_factory.py` based on configured service-account privilege | Static gate implemented |
| ACC-3 | Annotate all existing command classes with `required_privilege` & call-time dynamic authorization gate | A2, A3 |
| ACC-4 | Replace `su` with `sudo` + sudoers allowlist in `DsmServWrapper` / `ServermonWrapper` | A4 |
| OA-8 | Live SSE Session Context Synchronization & Call-Time Token Expiration / Privilege Enforcement | OA-8, VUL0790479 |

---

## ACC-1 — `required_privilege` on All Base Command Classes

### What to change

**File**: [`src/sp_mcp_server/commands/base.py`](../../src/sp_mcp_server/commands/base.py)

Add a `required_privilege` property with a default of `"any"` to all three base classes. Each concrete command overrides this to declare the minimum SP privilege class it requires.

```python
# src/sp_mcp_server/commands/base.py

# ── Privilege vocabulary ─────────────────────────────────────────────────
# The tier names, the satisfaction relation and privilege_satisfies() are
# defined ONCE in config.py. base.py must not redefine them.
#   'any'      — any registered admin (no specific privilege class needed)
#   'operator' — requires SP Operator privilege class
#   'storage'  — requires SP Storage privilege class
#   'policy'   — requires SP Policy privilege class
#   'system'   — requires SP System privilege class (satisfies every tier)
# policy / storage / operator are mutually independent (not a ladder).
from ..config import PRIVILEGE_TIERS, PRIVILEGE_SATISFIES, privilege_satisfies  # noqa: F401


class BaseCommand(ABC):
    """Abstract base class for all dsmadmc commands exposed as MCP tools."""

    def __init__(self, cli: DsmAdmcWrapper):
        self.cli = cli

    # ── existing abstract properties ────────────────────────────────────
    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def args_schema(self) -> Dict[str, Any]: ...

    @abstractmethod
    def execute(self, arguments: Dict[str, Any]) -> str: ...

    # ── NEW: privilege annotation ────────────────────────────────────────
    @property
    def required_privilege(self) -> str:
        """
        Minimum SP privilege class required to execute this tool.
        Values: 'system' | 'policy' | 'storage' | 'operator' | 'any'
        Default 'any' means any registered administrator can run it.
        Override in subclasses to restrict access.
        """
        return "any"

    # ── explicit read-only property ──────────────────────────────────────
    # Declared by each concrete class. Default False (treated as mutating).
    # Must NOT be inferred from the tool name or from required_privilege.
    # The same default MUST exist on BaseOfflineCommand and BaseServermonCommand.
    @property
    def is_read_only(self) -> bool:
        """Explicit classification. Subclasses override to True for read-only query operations."""
        return False

    @property
    def tool_type(self) -> str:
        """Infers read-only vs destructive. Legacy compatibility mapping."""
        return "read-only" if self.is_read_only else "destructive"

    # ── existing helper methods unchanged ────────────────────────────────
    def _execute_simple_query(self, query_cmd: str) -> str:
        stdout, stderr, code = self.cli.execute(query_cmd)
        if code != 0:
            return self._format_command_error("Error executing command:", stdout, stderr)
        return stdout

    def _format_command_error(self, prefix: str, stdout: str, stderr: str) -> str:
        parts = []
        if (stdout or "").strip(): parts.append(f"Output: {stdout.strip()}")
        if (stderr or "").strip(): parts.append(f"Error: {stderr.strip()}")
        return f"{prefix}\n" + ("\n".join(parts) if parts else "Unknown error occurred")


class BaseOfflineCommand(ABC):
    """Abstract base class for offline dsmserv utility commands."""

    def __init__(self, cli):  # DsmServWrapper
        self.cli = cli

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def args_schema(self) -> Dict[str, Any]: ...

    @abstractmethod
    def execute(self, arguments: Dict[str, Any]) -> str: ...

    @property
    def required_privilege(self) -> str:
        """Offline commands require system privilege by default."""
        return "system"

    @property
    def is_read_only(self) -> bool:
        """Default False; non-mutating offline queries (e.g. QueryOfflineDBSpace) override to True."""
        return False

    @property
    def tool_type(self) -> str:
        return "read-only" if self.is_read_only else "destructive"

    def _execute_utility(self, command: str) -> str:
        stdout, stderr, code = self.cli.execute(command)
        if code != 0:
            return self._format_command_error("Error executing utility:", stdout, stderr)
        return stdout

    def _format_command_error(self, prefix, stdout, stderr):
        parts = []
        if (stdout or "").strip(): parts.append(f"Output: {stdout.strip()}")
        if (stderr or "").strip(): parts.append(f"Error: {stderr.strip()}")
        return f"{prefix}\n" + ("\n".join(parts) if parts else "Unknown error occurred")


class BaseServermonCommand(ABC):
    """Abstract base class for servermon commands."""

    def __init__(self, cli):  # ServermonWrapper
        self.cli = cli

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def args_schema(self) -> Dict[str, Any]: ...

    @abstractmethod
    def execute(self, arguments: Dict[str, Any]) -> str: ...

    @property
    def required_privilege(self) -> str:
        """Servermon commands require at least operator privilege."""
        return "operator"

    @property
    def is_read_only(self) -> bool:
        """Default False; non-mutating monitoring commands override to True."""
        return False

    @property
    def tool_type(self) -> str:
        return "read-only" if self.is_read_only else "destructive"

    def _execute_servermon(self, args: List[str]) -> str:
        stdout, stderr, code = self.cli.execute(args)
        if code != 0:
            return self._format_command_error("Error running servermon:", stdout, stderr)
        return stdout

    def _format_command_error(self, prefix, stdout, stderr):
        parts = []
        if (stdout or "").strip(): parts.append(f"Output: {stdout.strip()}")
        if (stderr or "").strip(): parts.append(f"Error: {stderr.strip()}")
        return f"{prefix}\n" + ("\n".join(parts) if parts else "Unknown error occurred")
```

---

## ACC-2 — Self-Narrowing Tool Registration in `mcp_factory.py`

This section describes service-account mode. It does not yet implement authorization from `SessionLease.privilege_classes` or `request.state.mcp_privilege`.

### What to change

**File**: [`src/sp_mcp_server/mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py)

Call the single shared `parse_sp_privileges()` helper from `create_mcp_server()` to determine the privilege **classes** held by the loaded service account, then register only tools whose `required_privilege` any held class satisfies.

#### Shared privilege parser (single implementation)

`parse_sp_privileges(stdout) -> frozenset[str]` lives in one module (for example `src/sp_mcp_server/privileges.py`) and is the **only** privilege parser. `mcp_factory` (startup/ACC-2) and `commands/system/auth.py` (`authenticate_session`) both import it. The private `_parse_sp_privilege()` (factory) and `_parse_privileges()` (auth) are removed. A CI check greps `src/` for a second definition.

Specification:

1. **Preferred source (position-independent).** Run
   `SELECT admin_name, system_priv, policy_priv, storage_priv, operator_priv FROM admins WHERE upper(admin_name)=upper('<id>')`
   (the id is validated with `validate_sp_identifier`; see SEC-INJECT in [`impl-security-policy.md`](impl-security-policy.md)). Column order is fixed by the select list, so no `QUERY ADMIN` column index is used. `system_priv`, `policy_priv` and `storage_priv` are documented `ADMINS` columns; **confirm `operator_priv` on a live server** (`SELECT colname FROM columns WHERE tabname='ADMINS'`) before relying on it.
2. **Fallback.** If the `SELECT` form is unavailable, parse `QUERY ADMIN … FORMAT=DETAILED` by **field label** (`System Privilege:`, …). Column indexes into `-DATAONLY=YES -COMMAdelimited` output must not be used until the real column order has been captured from a live server and committed as a fixture.
3. **Grant rule.** A value of `YES` or `INCLUDED WITH SYSTEM` grants that class. `system` is granted only by the System column. System implies all other classes via `PRIVILEGE_SATISFIES`, applied in exactly one place.
4. **Unparseable output** yields `frozenset({"any"})` and a startup `WARNING` that the account was parsed as least-privileged. It never yields a higher tier.
5. **Return type is a set.** `policy`, `storage` and `operator` are independent, so an administrator holding `storage` + `operator` registers both tool families.

Required fixtures (`tests/fixtures.py`): captured real output, with SP server version in the header, for system admin, policy-only, storage-only, operator-only, storage+operator, `any` (no classes) and locked admin, each in verbose and `-DATAONLY=YES -COMMAdelimited` form. A table-driven test runs every fixture through `parse_sp_privileges()`.

```python
# src/sp_mcp_server/mcp_factory.py

from .config import PRIVILEGE_TIERS, PRIVILEGE_SATISFIES, privilege_satisfies
from .privileges import parse_sp_privileges   # frozenset[str]


def create_mcp_server(
    server_name: str,
    tool_classes: List[Any],
    allowed_modes: List[str] = None,
    transport: str = "stdio",          # "stdio" | "http"; supplied by the entry point
):
    config = load_config()

    admc_cli = DsmAdmcWrapper(config)
    serv_cli = DsmServWrapper(config)
    mon_cli  = ServermonWrapper(config)

    # NET-1: session security check (see impl-security-network.md)
    _validate_session_security(admc_cli, config)

    # ── ACC-2: determine account privilege classes ───────────────────────
    auth_mode = os.environ.get("SP_MCP_AUTH_MODE", "service_account").lower()
    if auth_mode == "dynamic":
        # In dynamic mode, human admins authenticate at runtime; do not filter tools at startup
        satisfies = {"system", "policy", "storage", "operator", "any"}
        account_privilege = "dynamic"
    else:
        # Discovery runs once per DISTINCT configured service account (not once per
        # tier): with narrowest-satisfying credential selection (CRED-1) the same
        # account can be returned for several tiers. The registered tool set is the
        # union of what each configured account satisfies.
        held: set = set()
        for account_id in config.distinct_service_account_ids():
            classes = _discover_classes(admc_cli, account_id)   # uses parse_sp_privileges()
            held |= classes
        satisfies = set()
        for cls in held or {"any"}:
            satisfies |= PRIVILEGE_SATISFIES.get(cls, {"any"})
        account_privilege = ",".join(sorted(held or {"any"}))

    logger.info(
        "ACC-2: Service account(s) hold SP privilege classes '%s'. "
        "Will register tools requiring: %s",
        account_privilege, satisfies
    )
    # ────────────────────────────────────────────────────────────────────

    commands = {}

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

            # ── ACC-2: privilege gate ────────────────────────────────────
            # A tool class without required_privilege is NOT silently 'any'
            # in the final design; the base classes always define it.
            tool_priv = getattr(inst, "required_privilege", "any")
            if tool_priv not in satisfies:
                logger.debug(
                    "ACC-2: Skipping tool '%s' — requires '%s', "
                    "account satisfies: %s",
                    inst.name, tool_priv, satisfies
                )
                continue
            # ────────────────────────────────────────────────────────────

            # Legacy --mode filter (kept for backward compatibility).
            # tool_type derives solely from is_read_only. There is NO fallback to
            # "read-only" for a class lacking the attribute: it counts as mutating.
            if allowed_modes and "full" not in allowed_modes:
                if getattr(inst, "tool_type", "destructive") not in allowed_modes:
                    continue

            commands[inst.name] = inst

        except Exception as e:
            logger.error("Failed to instantiate command %s: %s", obj, e)

    logger.info(
        "ACC-2: Registered %d tools for privilege tier '%s'.",
        len(commands), account_privilege
    )

    # ── MCP server setup (mcp 2.x: handlers are constructor arguments) ──────
    async def handle_list_tools(ctx, params) -> ListToolsResult:
        return ListToolsResult(tools=[
            Tool(name=cmd.name, description=cmd.description, input_schema=cmd.args_schema)
            for cmd in commands.values()
        ])

    async def handle_call_tool(ctx, params) -> CallToolResult:
        # Wrapper: any exception becomes an isError result; body below is `_call_tool`.
        try:
            return CallToolResult(content=await _call_tool(params.name, params.arguments))
        except Exception as e:
            return CallToolResult(content=[TextContent(type="text", text=str(e))], isError=True)

    async def _call_tool(name: str, arguments: dict | None):
        # mcp 2.x does not validate `arguments` against the advertised schema: do it here.
        if name not in commands:
            raise ValueError(f"Unknown tool: {name}")
        cmd = commands[name]
        tool_privilege = getattr(cmd, "required_privilege", "any")

        # ── OA-8 & ACC-3: Dynamic Call-Time Privilege & Token Lifetime Verification ──
        conn_id = current_connection_id.get()
        effective_privilege = None
        if conn_id:
            # Under HTTP/SSE transport, resolve live context synchronized from latest POST
            from .http_server import get_sse_session_context
            session_ctx = get_sse_session_context(conn_id)
            if session_ctx:
                # 1. Token Lifetime & Expiration Gate (OA-8 / CWE-613)
                if session_ctx.active_exp and time.time() > session_ctx.active_exp:
                    return [TextContent(type="text", text=json.dumps({
                        "is_error": True,
                        "error_type": "AUTHENTICATION_REQUIRED",
                        "message": "OIDC access token has expired. Please re-authenticate.",
                    }))]
                effective_privilege = session_ctx.active_privilege

        if effective_privilege is None:
            effective_privilege = current_request_privilege.get()

        # Fail closed on the network transport. `transport` is the explicit argument
        # of create_mcp_server(); it is NOT read from ServerConfig (which has no such
        # field), otherwise this branch could never fire.
        if transport == "http" and effective_privilege is None:
            return [TextContent(type="text", text=json.dumps({
                "is_error": True,
                "error_type": "AUTHORIZATION_DENIED",
                "message": "Missing OIDC authorization claims for request.",
            }))]

        if effective_privilege and not privilege_satisfies(effective_privilege, tool_privilege):
            return [TextContent(type="text", text=json.dumps({
                "is_error": True,
                "error_type": "AUTHORIZATION_DENIED",
                "message": "OIDC token does not have the privilege required by this tool.",
            }))]

        try:
            result = await asyncio.to_thread(cmd.execute, arguments or {})
            return [TextContent(type="text", text=result)]
        except Exception as e:
            logger.error("Error executing tool %s: %s", name, e)
            return [TextContent(type="text", text=f"Error: {e}")]

    return Server(server_name, on_list_tools=handle_list_tools, on_call_tool=handle_call_tool)
```

> **Transport wiring.** Only `main.py` knows `args.transport`; it calls `create_mcp_server(..., transport=args.transport)`. All `main_*.py` micro-server entry points use the default `"stdio"` and are therefore stdio-only. A test (`test_http_transport_without_privilege_context_is_denied`) must use a real `"http"` transport value.
>
> **Token scopes.** A token with several scopes grants the *set* of corresponding tiers; `effective_privilege` is evaluated with `privilege_satisfies` over that set. `http_server._privilege_rank` is removed.

### Registration behaviour by account tier

| Account privilege | Tools registered | Excluded |
|-------------------|-----------------|----------|
| `system` | All ~130 tools | None |
| `policy` | Policy tools + all `any`-privilege tools | `system`, `storage`, `operator` tools |
| `storage` | Storage tools + all `any`-privilege tools | `system`, `policy`, `operator` tools |
| `operator` | Operator tools + all `any`-privilege tools | `system`, `policy`, `storage` tools |
| `any` (readonly) | Only `any`-privilege tools (QUERY, info commands) | All write/modify tools |

---

## ACC-3 — Annotate Existing Command Classes

### What to change

Every command class under `src/sp_mcp_server/commands/` must override `required_privilege`. The table below documents the mapping; add the property to each class.

### `required_privilege` mapping by command group

#### System commands — `commands/system/admin.py`

```python
# Pattern to add to each class:
@property
def required_privilege(self) -> str:
    return "system"
```

| Class | `required_privilege` | Rationale |
|-------|---------------------|-----------|
| `DefineAdmin` | `"system"` | `REGISTER ADMIN` requires System privilege |
| `UpdateUser` | `"system"` | `UPDATE ADMIN` requires System privilege |
| `DeleteAdmin` | `"system"` | `REMOVE ADMIN` requires System privilege |
| `SetUserLock` | `"system"` | `LOCK/UNLOCK ADMIN` requires System privilege |
| `GrantAuthority` | `"system"` | `GRANT AUTHORITY` requires System privilege |
| `RevokeAuthority` | `"system"` | `REVOKE AUTHORITY` requires System privilege |
| `RegisterLicense` | `"system"` | `REGISTER LICENSE` requires System privilege |
| `QueryAdminUser` | `"any"` | `QUERY ADMIN` available to any admin |
| `QueryLicenseInfo` | `"any"` | `QUERY LICENSE` available to any admin |

#### System commands — `commands/system/server.py`

| Class | `required_privilege` |
|-------|---------------------|
| `DefineServer` | `"system"` |
| `UpdateServer` | `"system"` |
| `DeleteServer` | `"system"` |
| `DefineServerGroup` | `"system"` |
| `UpdateServerGroup` | `"system"` |
| `DeleteServerGroup` | `"system"` |
| `DefineGroupMember` | `"system"` |
| `DeleteGroupMember` | `"system"` |
| `DefineEventServer` | `"system"` |
| `DeleteEventServer` | `"system"` |
| `QueryServerStatus` | `"any"` |
| `QueryServerOption` | `"any"` |

#### System commands — `commands/system/conn.py`

| Class | `required_privilege` |
|-------|---------------------|
| `DefineConnection` | `"system"` |
| `UpdateConnection` | `"system"` |
| `DeleteConnection` | `"system"` |

#### Storage commands — `commands/storage/stgpool.py`, `volume.py`, `library.py`, etc.

| Class | `required_privilege` |
|-------|---------------------|
| `DefineStoragePool` | `"storage"` |
| `UpdateStoragePool` | `"storage"` |
| `DeleteStoragePool` | `"storage"` |
| `DefineVolume` | `"storage"` |
| `UpdateVolume` | `"operator"` |
| `DeleteVolume` | `"storage"` |
| `DefineLibrary` | `"storage"` |
| `UpdateLibrary` | `"storage"` |
| `DeleteLibrary` | `"storage"` |
| `DefineDrive` | `"storage"` |
| `UpdateDrive` | `"storage"` |
| `DeleteDrive` | `"storage"` |
| `DefineDeviceClass` | `"storage"` |
| `UpdateDeviceClass` | `"storage"` |
| `DeleteDeviceClass` | `"storage"` |
| `Query*` (all storage query classes) | `"any"` |

#### Policy commands — `commands/policies/`

| Class | `required_privilege` |
|-------|---------------------|
| `DefinePolicyDomain` | `"policy"` |
| `UpdatePolicyDomain` | `"policy"` |
| `DeletePolicyDomain` | `"policy"` |
| `DefinePolicySet` | `"policy"` |
| `UpdatePolicySet` | `"policy"` |
| `DeletePolicySet` | `"policy"` |
| `ActivatePolicySet` | `"policy"` |
| `ValidatePolicySet` | `"policy"` |
| `DefineManagementClass` | `"policy"` |
| `UpdateManagementClass` | `"policy"` |
| `DeleteManagementClass` | `"policy"` |
| `DefineCopyGroup` | `"policy"` |
| `UpdateCopyGroup` | `"policy"` |
| `DeleteCopyGroup` | `"policy"` |
| `DefineSchedule` | `"policy"` |
| `UpdateSchedule` | `"policy"` |
| `DeleteSchedule` | `"policy"` |
| `Query*` (all policy query classes) | `"any"` |

#### Client commands — `commands/clients/`

| Class | `required_privilege` |
|-------|---------------------|
| `RegisterNode` | `"policy"` |
| `UpdateNode` | `"policy"` |
| `DeleteNode` / `DeleteClient` | `"policy"` |
| `RenameClient` | `"policy"` |
| `SetClientLock` | `"operator"` |
| `DefineNodeGroup` | `"policy"` |
| `DefineAssociation` | `"policy"` |
| `Query*` (all client query classes) | `"any"` |

#### Operations — `commands/operations/`

| Class | `required_privilege` |
|-------|---------------------|
| `BackupDB` | `"operator"` |
| `RestoreDB` | `"system"` |
| `MoveDataContainer` | `"storage"` |
| `MoveClientData` | `"storage"` |
| `ReclaimStorageSpace` | `"storage"` |
| `DefineAlertTrigger` | `"operator"` |
| `UpdateAlertTrigger` | `"operator"` |
| `DeleteAlertTrigger` | `"operator"` |
| `DefineStorageRule` | `"storage"` |
| `DefineRetentionRule` | `"policy"` |
| `DefineHold` | `"policy"` |
| `Query*` (all ops query classes) | `"any"` |

#### Offline / Servermon commands

```python
# BaseOfflineCommand already defaults required_privilege = "system"
# BaseServermonCommand already defaults required_privilege = "operator"
# Override in subclasses only if a narrower privilege is appropriate.
# Both also default is_read_only = False (see ACC-1).
```

#### `is_read_only` annotation

`required_privilege` and `is_read_only` are independent. Every concrete class declares `is_read_only = True` only if all of its code paths issue `QUERY` / `SELECT` / `SHOW` / `HELP`-class commands.

| Class | `required_privilege` | `is_read_only` | Note |
|-------|---------------------|----------------|------|
| `Query*` (online) | per mapping above | `True` | explicit override on each class; not inferred from the name |
| `QueryOfflineDBSpace`, `QueryOfflineLog` | `"system"` | `True` | non-mutating, but privilege is `system` |
| `WithdrawPendingCommand` | `"any"` | **`False`** | issues `WITHDRAW PENDINGCMD`; `any` privilege must not imply read-only |
| `AuthenticateSession`, `LogoutSession` | `"any"` | documented exception | touch only server-local session state; read-only mode must still expose `authenticate_session` for dynamic auth. Declare explicitly and record in the allow-list |

CI classification test (`tests/test_tool_classification.py`): instantiate every registered tool class and fail if (a) `is_read_only` is `True` and the `execute()` source can emit a non-query verb (verbs listed in `cli_wrapper._LOGGABLE_VERBS`), or (b) a class overrides `is_read_only = True` while not in the committed allow-list of read-only classes. The allow-list is generated once for all tool classes and then maintained.

---

## ACC-4 — Replace `su` with `sudo` in `DsmServWrapper` and `ServermonWrapper`

### What to change

**File**: [`src/sp_mcp_server/cli_wrapper.py`](../../src/sp_mcp_server/cli_wrapper.py)

Replace `su - <user> -c "<cmd>"` with `sudo -u <user> -- <binary> <args>` in both `DsmServWrapper.execute()` and `ServermonWrapper.execute()`. This constrains privilege escalation to the specific binary rather than allowing arbitrary shell commands.

```python
# src/sp_mcp_server/cli_wrapper.py — DsmServWrapper.execute()

def execute(self, command: str) -> Tuple[str, str, int]:
    args = [self.executable]
    if self.config.server_instance_dir:
        args.extend(["-i", self.config.server_instance_dir])
    args.extend(shlex.split(command))

    try:
        if self.config.instance_user:
            # ── ACC-4: use sudo instead of su ────────────────────────────
            # sudoers rule must exist:
            #   mcp-runner ALL=(tsmsvr01) NOPASSWD: /opt/tivoli/tsm/server/bin/dsmserv
            sudo_args = ["sudo", "-u", self.config.instance_user, "--"] + args
            logger.info(
                "Executing offline command via sudo as %s: %s",
                self.config.instance_user, " ".join(args)
            )
            process = subprocess.run(
                sudo_args,
                capture_output=True,
                text=True,
                check=False,
                timeout=DEFAULT_CLI_TIMEOUT  # offline wrappers do not yet accept a per-command timeout
            )
        else:
            logger.warning(
                "SP_INSTANCE_USER not configured. "
                "Running dsmserv as current user — may fail."
            )
            process = subprocess.run(
                args,
                capture_output=True,
                text=True,
                check=False,
                timeout=DEFAULT_CLI_TIMEOUT
            )
        return process.stdout, process.stderr, process.returncode

    except subprocess.TimeoutExpired as e:
        stdout = e.stdout.decode() if e.stdout else ""
        stderr = e.stderr.decode() if e.stderr else ""
        return stdout, stderr or "Command timed out", 124
    except FileNotFoundError:
        return "", f"dsmserv not found at '{self.executable}'.", 127
    except Exception as e:
        return "", str(e), 1
```

Apply the identical change to `ServermonWrapper.execute()`.

> **Timeout note (R-8).** `DEFAULT_CLI_TIMEOUT` (30 s) is the default, not a fixed contract. `DsmAdmcWrapper.execute()` / `execute_silent()` accept a `timeout` argument that `BaseCommand.timeout_seconds` supplies; `DsmServWrapper` and `ServermonWrapper` currently hard-code 30 s and must be given the same parameter before long-running offline or diagnostic commands can override it.

### `sudoers` rule (deploy on SP server)

```bash
# /etc/sudoers.d/mcp-server  (create with visudo -f or deploy via Ansible)
# Allows mcp-runner to run dsmserv as tsmsvr01 with no password prompt.
# Adjust paths to match your SP installation.

mcp-runner ALL=(tsmsvr01) NOPASSWD: /opt/tivoli/tsm/server/bin/dsmserv
mcp-runner ALL=(tsmsvr01) NOPASSWD: /opt/tivoli/tsm/server/bin/servermon
```

```bash
# Deploy
sudo visudo -cf /etc/sudoers.d/mcp-server   # validate syntax
sudo chmod 440 /etc/sudoers.d/mcp-server

# Test — should run without a password prompt
sudo -u tsmsvr01 /opt/tivoli/tsm/server/bin/dsmserv -? 2>&1 | head -3
```

---

## Required Follow-Up Verification

- [ ] Add call-time dynamic-session privilege allow/deny tests.
- [ ] Add OIDC scope-to-tool allow/deny tests (including a token with both `mcp:policy` and `mcp:storage`).
- [ ] Capture real `QUERY ADMIN` / `SELECT … FROM admins` output from a live SP server and commit the parser fixtures (ACC-2).
- [ ] Add the `is_read_only` CI classification test (ACC-3).
- [ ] Verify that the execution credential context matches the authorized context.
- [ ] Re-run the complete suite in an installed, dependency-complete environment.

## Verification Checklist

```bash
# ACC-1: required_privilege present on all base classes
python3 -c "
from sp_mcp_server.commands.base import BaseCommand, BaseOfflineCommand, BaseServermonCommand
# Check default values
assert hasattr(BaseCommand, 'required_privilege')
assert hasattr(BaseOfflineCommand, 'required_privilege')
assert hasattr(BaseServermonCommand, 'required_privilege')
print('ACC-1 OK: required_privilege present on all base classes')
"

# ACC-2: tool registration is narrowed by privilege tier
python3 -c "
from sp_mcp_server.config import PRIVILEGE_SATISFIES
from sp_mcp_server.privileges import parse_sp_privileges
# system satisfies everything
assert 'storage' in PRIVILEGE_SATISFIES['system']
# storage does not satisfy system, policy or operator
assert PRIVILEGE_SATISFIES['storage'] == {'storage', 'any'}
# any only satisfies any
assert PRIVILEGE_SATISFIES['any'] == {'any'}
print('ACC-2 OK: privilege satisfaction table correct')
"
# ACC-2: exactly one privilege parser exists
test "$(grep -rEn 'def (_parse_sp_privilege|_parse_privileges|parse_sp_privileges)' src/ | wc -l)" -eq 1 && echo 'ACC-2 OK: single parser'

# ACC-3: spot-check command annotations
python3 -c "
from sp_mcp_server.commands.system.admin import DefineAdmin, QueryAdminUser
from sp_mcp_server.commands.system.server import DeleteServer, QueryServerStatus
from sp_mcp_server.cli_wrapper import DsmAdmcWrapper
from sp_mcp_server.config import ServerConfig, ModuleCredential
cfg = ServerConfig('localhost', '1500', credentials={'any': ModuleCredential('t','t','any')})
cli = DsmAdmcWrapper(cfg)
assert DefineAdmin(cli).required_privilege == 'system', DefineAdmin(cli).required_privilege
assert QueryAdminUser(cli).required_privilege == 'any',  QueryAdminUser(cli).required_privilege
assert DeleteServer(cli).required_privilege == 'system', DeleteServer(cli).required_privilege
assert QueryServerStatus(cli).required_privilege == 'any', QueryServerStatus(cli).required_privilege
print('ACC-3 OK: command annotations correct')
"

# ACC-4: sudo in DsmServWrapper args (no 'su' string)
python3 -c "
import unittest.mock, subprocess
from sp_mcp_server.cli_wrapper import DsmServWrapper
from sp_mcp_server.config import ServerConfig
cfg = ServerConfig('localhost', '1500', admin_id='t', admin_password='t',
                   instance_user='tsmsvr01', dsmserv_path='/bin/echo')
w = DsmServWrapper(cfg)
with unittest.mock.patch('subprocess.run') as mock_run:
    mock_run.return_value = unittest.mock.MagicMock(returncode=0, stdout='', stderr='')
    w.execute('DISPLAY DBSPACE')
    call_args = mock_run.call_args[0][0]
    assert 'sudo' in call_args, 'FAIL: sudo not in args: ' + str(call_args)
    assert 'su' not in call_args, 'FAIL: su still in args: ' + str(call_args)
    print('ACC-4 OK: sudo used, su removed')
"
```
