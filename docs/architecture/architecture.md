# IBM Storage Protect MCP Server — System Architecture & Design

* **Revision**: 2026-11 (Post-Audit Remediation — DAUTH-10 Multi-Client Transport Isolation, DAUTH-11 SSE Stream Ingress Guard, OA-8 Live SSE Session Context Synchronization & Token Lifetime Bounding, Dual-Identity Audit Trail, AUD-07, AUD-08, DAUTH-7 Closed)
* **Cross-reference**: [`docs/analysis/security-design-analysis.md`](../analysis/security-design-analysis.md) · [`docs/analysis/security-dynamic-authn-analysis.md`](../analysis/security-dynamic-authn-analysis.md) · [`docs/traceability/gap-analysis.md`](../traceability/gap-analysis.md) · [`docs/traceability/audit-report.md`](../traceability/audit-report.md)
* **Source reference**: `src/sp_mcp_server/`

---

## 1. Overview & System Context

The IBM Storage Protect MCP Server provides a standardized Model Context Protocol (MCP) interface enabling AI agents and automated clients to interact with IBM Storage Protect (formerly Tivoli Storage Manager / Spectrum Protect) servers.

The server provides natural language administration capabilities mapped directly onto native Storage Protect commands while preserving enterprise-grade access control, session security, secret masking, and comprehensive auditability.

The architecture provides two operating models:
1. **Unified MCP Server (`main.py`)**: Runs all or selected functional server groups in a single process over `stdio` or secure `http` SSE transport.
2. **Micro-MCP Servers (`main_<module>_*.py`)**: Fine-grained, isolated server processes (e.g., `main_clients_core.py`, `main_storage_pools.py`, `main_ops_protection.py`) optimized for LLM context window efficiency and least-privilege scoping.

---

## 2. Core Architectural Principles

1. **Modularity & Extensibility**: Commands are organized into logical functional groups (`clients`, `storage`, `policies`, `system`, `operations`). New commands are added by implementing base command classes and registering them in a server group — no changes to the protocol layer are required.

2. **Strict Least Privilege & Separation of Concerns**:
   - Commands are partitioned into 5 administrative modules (`clients`, `storage`, `policies`, `system`, `operations`).
   - Every tool declares a `required_privilege` (`system`, `policy`, `storage`, `operator`, `any`).
   - In service-account mode, tool discovery determines the privilege **classes** held by each configured service account through one shared, position-independent parser (`parse_sp_privileges()`; preferred source `SELECT … FROM admins`, label-based fallback for `QUERY ADMIN … FORMAT=DETAILED`), narrowing tool registration accordingly. Unparseable output yields `any` and a startup warning, never a higher tier.
   - Privilege classes are not a ladder: `system` satisfies every tier; `policy`, `storage` and `operator` are independent. The satisfaction relation and tier vocabulary are defined once in `config.py`.
   - In dynamic authentication mode (`SP_MCP_AUTH_MODE == "dynamic"`), all supported tools are registered at startup, and tool privileges are enforced dynamically at invocation time based on the caller's active ephemeral `SessionLease`.
   - Credential resolution (`config.credential_for`) selects the narrowest configured account whose privilege class satisfies the requested tier (exact tier → for `any`, the narrowest of operator/storage/policy → `system` → legacy credential → none, fail closed). Each tool execution resolves its credential from its own `required_privilege`; a single shared `system` wrapper must not serve all tools.
   - Dynamic-session and OIDC privilege claims are enforced at invocation time via `_privilege_satisfies_for_session()` and `current_request_privilege` context variable checks in `handle_call_tool()`.
   - `_check_session_target_server()` enforces `SessionLease.target_server` binding immediately after privilege confirmation; cross-server session reuse is rejected with `AUTHORIZATION_DENIED` (DAUTH-7).
   - Delegated session credentials are applied to command execution via `current_execution_credentials` context variable and cleared in the `finally` block.

3. **Defense-in-Depth Session & Transport Security**:
   - **Local Stdio Transport (DAUTH-10)**: Secured via SSH Ed25519 key authentication, dedicated non-privileged OS user (`mcp-runner`), and explicit strict host key checking. Stdio sessions run as dedicated single-tenant child processes. Session persistence across discrete `asyncio` request tasks is achieved through deterministic single-tenant lease binding (`connection_id="stdio"`) and reverse-chronological lease resolution in `SessionManager`. Console scripts in `pyproject.toml` provide synchronous wrappers (`main_sync()`) calling `asyncio.run(main())`.
   - **Remote HTTP/SSE Transport (INT-2, DAUTH-11 & OA-8)**: Requires TLS 1.2+ certificates and OAuth 2.1 / OIDC Bearer Token authentication (`OIDCBearerMiddleware`) with call-time scope enforcement; per-scope privilege mapping (`mcp:*`) and `AUTHORIZATION_DENIED` rejection. When running in plaintext mode (`SP_MCP_ALLOW_HTTP_PLAINTEXT=1`), the server binds strictly to loopback (`127.0.0.1`, `SP_MCP_HOST`) and refuses non-loopback binds. Routes SSE messages via relative endpoint paths (`SseServerTransport("messages")` under `/mcp` mount). Enforces Control **`DAUTH-11`**: ingress route guard `guarded_post_messages` validates that every POST to `/mcp/messages?session_id=<UUID>` matches the OIDC subject registered in `StreamOwnershipRegistry`, rejecting foreign or unassigned streams with HTTP 403 Forbidden. The session UUID is generated inside the SDK's `connect_sse` and is only observable in the `endpoint` SSE event, so registration is performed once by capturing that event from the outgoing stream (see [security-dynamic-authn.md §2.2](../design/security-dynamic-authn.md)). Enforces Control **`OA-8` (Per-Message SSE Privilege & Expiration Enforcement)**: bridges the asynchronous AnyIO memory stream context disconnect by maintaining an active `SSESessionContext` registry (`stream_id -> SSESessionContext`); does not rely on the SDK's native session-owner check (engaged only when `scope["user"]` is an SDK `AuthenticatedUser`; the middleware sets a plain dict); dynamically updates `active_privilege` and `active_exp` upon each validated POST request; and enforces call-time token expiration (`time.time() > active_exp`) and privilege satisfaction in `handle_call_tool()`, preventing in-stream privilege retention across token expirations or scope downgrades.
   - **Multi-Client Transport Isolation (DAUTH-10, DAUTH-11 & OA-8)**: Strict architectural separation between single-tenant `stdio` and multi-tenant `HTTP/SSE`. Module-level process globals (`_process_session_id`, `_process_audit_user`) are completely eliminated. Every `SessionLease` records `oidc_subject`, `connection_id`, and `transport_mode`. Leases are resolved deterministically (explicit `session_id` argument → task `current_session_id` → connection ID mapping → stdio fallback). Cross-client session hijacking or IDOR attacks are rejected with `AUTHORIZATION_DENIED`.
   - **Dynamic Authentication (Challenge-Response)**: Allows interactive AI chat users to receive structured `AUTHENTICATION_REQUIRED` responses, verifies credentials via zero-trace `execute_silent()`, issues bounded ephemeral leases, enforces lease privileges, applies delegated credentials to command execution, and supports explicit session revocation via `logout_session` with caller ownership verification. Delegated credentials reach `dsmadmc` only through a per-call, owner-only `-CREDENTIALSFILE` (CRED-2); no ID or password is placed in argv, so `/proc/<pid>/cmdline` exposes nothing. The option is documented by IBM as the preferred secure alternative to `-ID` / `-PASSWORD` and cannot be used with MFA administrators, so an MFA account cannot be delegated (it fails like a wrong password). Design: [security-identity-credentials.md](../design/security-identity-credentials.md); implementation and open items: [impl-security-identity-credentials.md](../implement/impl-security-identity-credentials.md).
   - **Session Lifecycle**: `SessionManager` uses `RLock`, monotonic clock for sliding inactivity, and bounds TTLs to `MAX_SESSION_TTL_SECONDS`. Cleanup is opportunistic (on create / explicit call) supplemented by periodic sweeps. `SessionLease.password` is dereferenced on every removal path — explicit revocation, inactivity/absolute TTL expiry, bulk sweep, and server shutdown (AUD-08).
   - **Backend Storage Protect Channel**: `SESSIONSECURITY=STRICT` validated at startup; `dsm.sys` enforces `SSLREQUIRED Yes` (`PASSWORDACCESS GENERATE` is the optional stash alternative to `-CREDENTIALSFILE`). Service account provisioning script (`scripts/provision-sp-service-accounts.sh`) registers all five tiered accounts with `SESSIONSECURITY=STRICT` and `MFAREQUIRED=NO` (AUD-07).

4. **Two-Person Integrity & Policy Controls**:
   - Destructive operations support IBM SP native Command Approval (`SET COMMANDAPPROVAL ON`, `APPROVE PENDINGCMD`, `REJECT PENDINGCMD`, `WITHDRAW PENDINGCMD`).
   - Password-bearing administrative operations pre-validate length against SP `MINPWLENGTH` and execute via silent channels that keep plaintext passwords out of logs and out of process arguments: the command text is written to an owner-only macro file and run with the documented `MACRO` command (see CRED-2 above).

5. **Auditing & SIEM Traceability (Dual-Identity Compound Attribution)**:
   - Every write operation emits a traceable correlation marker into IBM Storage Protect Activity Log via `DEFINE SCRATCHPADENTRY MCP_AUDIT` (`POL-4`). In dynamic authentication mode, the entry enforces dual-identity compound attribution (`oidc_user=<sub/user_id> sp_admin=<sp_admin> tool=<name> priv=<priv> corr=<uuid>`) binding both client and delegated admin principals (`NR-1`). Strict audit mode (`SP_MCP_STRICT_AUDIT=1` / `NR-4`) aborts execution if audit writing fails.

6. **Type Safety & Input Validation**: JSON Schema (`pattern`, `maxLength`, `enum`, numeric bounds) in each tool's `args_schema` is enforced by the MCP SDK before dispatch; object names and free text are validated again at command-build time (control **SEC-INJECT**, see [`security-policy.md`](../design/security-policy.md)). The CLI wrapper's tokenisation (`shlex.split`) is not an escaping mechanism.

---

## 3. Layered System Architecture

```mermaid
graph TD
    subgraph ClientTier ["1. Client & Agent Layer"]
        AGENT["AI Agent / LLM Client\n(Claude Desktop, Cursor, IDE, Custom Agent)"]
    end

    subgraph IngressTier ["2. Ingress & Protocol Layer"]
        STDIO_EP["stdio Entry Point\n(Subprocess stdin/stdout over SSH, connection_id='stdio')"]
        HTTP_EP["HTTP / SSE Entry Point\n(FastAPI / Starlette with TLS & OIDC Auth)"]
        STREAM_REG["StreamOwnershipRegistry & SSESessionContext (DAUTH-11 & OA-8)\n• Map: session_id -> SSESessionContext\n• Validates POST caller matches stream creator (HTTP 403 on mismatch)\n• Synchronizes active_privilege and active_exp on incoming POST\n• Registered once from the SSE endpoint event"]
    end

    subgraph CoreTier ["3. MCP Server Core & Security Gates"]
        SEC_START["secure_startup()\n• .env POSIX 0600 permission check"]
        CONFIG_MGR["config.py: ServerConfig\n• 5-Tier Service Account Credentials\n• Keyring / Secrets Resolution"]
        SESS_MGR["session.py: SessionManager\n• Dynamic ephemeral leases (TTL=15m)\n• Zero-trace auth verification\n• Password reference dropped on all removal paths (AUD-08, best-effort)\n• logout_session with anti-IDOR checks\n• Reverse-chronological lease search (DAUTH-10)\n• oidc_subject & connection_id binding (DAUTH-10)"]
        FACTORY["mcp_factory.py\n• _validate_session_security() (SESSIONSECURITY=STRICT)\n• _check_lockout_policy() (SET INVALIDPWLIMIT)\n• parse_sp_privileges() (shared, position-independent)\n• Tool Privilege Filtering (PRIVILEGE_SATISFIES, config.py)\n• Lease resolution: Arg -> ContextVar -> Connection Map -> Stdio Fallback (DAUTH-10)\n• DAUTH-10 cross-client subject validation\n• OA-8 call-time token expiration & live privilege gating via get_sse_session_context()\n• _check_session_target_server() (DAUTH-7)\n• Dual-identity POL-4 ACTLOG Audit Attribution"]
    end

    subgraph ModuleTier ["4. Command & Tool Abstraction Layer"]
        GROUPS["server_groups.py\n• ISP_CLIENTS_* • ISP_STORAGE_* • ISP_POLICIES_*\n• ISP_SYSTEM_* • ISP_OPS_* • ISP_VOLUMES"]
        BASE_CMD["commands/base.py\n• BaseCommand (dsmadmc tools)\n• BaseOfflineCommand (dsmserv offline tools)\n• BaseServermonCommand (servermon diagnostic tools)"]
        IMPL_CMD["Command Implementations\n• commands/clients/ • commands/storage/\n• commands/policies/ • commands/system/\n• commands/operations/ • commands/offline.py • commands/servermon.py"]
    end

    subgraph WrapperTier ["5. CLI & Execution Wrapper Layer"]
        ADMC_WRAP["DsmAdmcWrapper\n• Per-call -CREDENTIALSFILE (default) or stash (optional)\n• execute() & execute_silent(): no secret in argv or logs"]
        SERV_WRAP["DsmServWrapper\n• sudo -u instance_user dsmserv execution"]
        MON_WRAP["ServermonWrapper\n• sudo -u instance_user servermon execution"]
    end

    subgraph StorageProtectTier ["6. IBM Storage Protect Server"]
        DSMADMC["dsmadmc (Port 1500, TLS 1.2/1.3)"]
        DSMSERV["dsmserv binary"]
        SERVERMON["servermon binary"]
        ACTLOG["Activity Log & Scratchpad Entries"]
    end

    AGENT -->|stdio| STDIO_EP
    AGENT -->|HTTP/SSE| HTTP_EP
    STDIO_EP --> SEC_START
    HTTP_EP --> SEC_START
    SEC_START --> FACTORY
    FACTORY --> SESS_MGR
    FACTORY --> CONFIG_MGR
    FACTORY --> GROUPS
    GROUPS --> BASE_CMD
    BASE_CMD --> IMPL_CMD
    IMPL_CMD --> ADMC_WRAP
    IMPL_CMD --> SERV_WRAP
    IMPL_CMD --> MON_WRAP
    ADMC_WRAP --> DSMADMC
    SERV_WRAP --> DSMSERV
    MON_WRAP --> SERVERMON
    DSMADMC --> ACTLOG
```

---

## 4. Server Startup & Security Lifecycle

When an MCP server process starts (either `main.py` or a specialized `main_*.py`), it executes a strict startup sequence:

```mermaid
sequenceDiagram
    participant OS as OS / Process Environment
    participant Main as Entry Point (main*.py)
    participant Config as config.py
    participant Factory as mcp_factory.py
    participant CLI as DsmAdmcWrapper
    participant SP as IBM Storage Protect Server

    OS->>Main: Launch Process
    Main->>Config: secure_startup(".env")
    note over Config: CRED-3 / RG-2: Check POSIX 0600 file permissions
    Config->>Config: check_env_file_permissions()
    alt Permissions too open (>0600)
        Config-->>OS: sys.exit(1)
    end
    Config->>Config: load_dotenv()

    Main->>Factory: setup_logging()
    note over Factory: Log directory/handlers created here, not at import (target design; see §11)

    Main->>Factory: create_mcp_server(name, tool_classes)
    Factory->>Config: load_config()
    Config-->>Factory: ServerConfig (credentials map)

    note over Factory: NET-1 / RG-1: Validate Session Security
    Factory->>CLI: execute("QUERY ADMIN <id> FORMAT=DETAILED")
    CLI->>SP: dsmadmc QUERY ADMIN (over TLS)
    SP-->>CLI: Output (Session Security: Strict)
    CLI-->>Factory: Result
    alt Session Security != Strict
        Factory-->>OS: sys.exit(1)
    end

    note over Factory: ACC-2: Query Administrator Privilege Class
    Factory->>Factory: parse_sp_privileges() -> {privilege classes}
    Factory->>Factory: Filter tool_classes using PRIVILEGE_SATISFIES

    note over Factory: POL-3: Check Account Lockout Policy
    Factory->>CLI: execute("QUERY STATUS")
    CLI-->>Factory: Status output (Invalid Sign-on Attempt Limit)

    Factory-->>Main: Ready Server instance
    Main->>Main: run_server() (stdio or HTTP/SSE)
```

---

## 5. Tool Execution & Audit Workflow

When an MCP client invokes a tool:

```mermaid
sequenceDiagram
    participant Client as MCP Client
    participant Server as MCP Server (handle_call_tool)
    participant BaseCmd as BaseCommand Subclass
    participant Wrapper as DsmAdmcWrapper
    participant SP as IBM Storage Protect Server

    Client->>Server: call_tool(name, arguments)
    Server->>Server: Verify tool exists and arguments match JSON Schema

    opt Dynamic Auth Mode
        note over Server: DAUTH-10: Resolve session lease (Arg -> ContextVar -> Connection ID)
        Server->>Server: Validate active lease & verify OIDC subject match (DAUTH-10)
        alt Cross-client / IDOR mismatch
            Server-->>Client: Error (AUTHORIZATION_DENIED)
        end
        Server->>Server: Check target server binding (DAUTH-7)
    end

    opt Write Operation (tool required_privilege in {system, policy, storage, operator})
        note over Server: POL-4 / NR-1: Compound Audit Record Generation
        Server->>Wrapper: execute('DEFINE SCRATCHPADENTRY MCP_AUDIT <tool> <corr> LINE=1 DATA="MCP_AUDIT oidc_user=... sp_admin=... tool=... corr=<uuid>"')
        Wrapper->>SP: dsmadmc DEFINE SCRATCHPADENTRY ...
        SP-->>Wrapper: OK / Error
        alt Audit write fails
            note over Server: RG-4: Log SECURITY [POL-4/RG-4] ERROR (or abort if strict audit)
        end
    end

    opt Password-Bearing Command (DefineAdmin, RegisterNode)
        note over BaseCmd: POL-2: Pre-validate password against MINPWLENGTH
        BaseCmd->>Wrapper: execute("QUERY OPTION MINPWLENGTH")
        Wrapper-->>BaseCmd: MINPWLENGTH value
    end

    Server->>BaseCmd: execute(arguments)
    alt Sensitive Command (Password / Secret)
        BaseCmd->>Wrapper: execute_silent(cmd)
    else Standard Command
        BaseCmd->>Wrapper: execute(cmd)
    end
    Wrapper->>SP: dsmadmc <command>
    SP-->>Wrapper: stdout, stderr, returncode
    Wrapper-->>BaseCmd: Output
    BaseCmd-->>Server: Result string
    Server-->>Client: TextContent(result)
```

---

## 6. Domain Breakdown & Micro-Servers

The codebase provides multiple dedicated Micro-MCP entry points categorized across 5 administrative modules, in addition to the unified server. Supported entry points use the atomic `secure_startup()` helper before loading configuration.

| Module Category | Micro-MCP Server Entry Point | Command Group | Focus & Administrative Scope |
| :--- | :--- | :--- | :--- |
| **Clients** | [`main_clients_core.py`](../../src/sp_mcp_server/main_clients_core.py)<br>[`main_clients_config.py`](../../src/sp_mcp_server/main_clients_config.py) | `ISP_CLIENTS_CORE` (~17)<br>`ISP_CLIENTS_CONFIG` (~10) | Node registration, locks, updates, renames, node groups, client option sets (`cloptset`), and schedule associations. |
| **Storage** | [`main_storage_pools.py`](../../src/sp_mcp_server/main_storage_pools.py)<br>[`main_storage_hardware.py`](../../src/sp_mcp_server/main_storage_hardware.py)<br>[`main_storage_device.py`](../../src/sp_mcp_server/main_storage_device.py)<br>[`main_volumes.py`](../../src/sp_mcp_server/main_volumes.py) | `ISP_STORAGE_POOLS` (~13)<br>`ISP_STORAGE_HARDWARE` (~14)<br>`ISP_STORAGE_DEVICE` (~9)<br>`ISP_VOLUMES` | Storage pools, directory containers, tape libraries, drives, paths, device classes, data movers, and volume history. |
| **Policies** | [`main_policies_lifecycle.py`](../../src/sp_mcp_server/main_policies_lifecycle.py)<br>[`main_policies_management.py`](../../src/sp_mcp_server/main_policies_management.py) | `ISP_POLICIES_LIFECYCLE` (~10)<br>`ISP_POLICIES_MANAGEMENT` (~12) | Policy domains, policy set validation/activation, management classes, copy groups, and retention schedules. |
| **System** | [`main_system_admin.py`](../../src/sp_mcp_server/main_system_admin.py)<br>[`main_system_config.py`](../../src/sp_mcp_server/main_system_config.py) | `ISP_SYSTEM_ADMIN` (~12)<br>`ISP_SYSTEM_CONFIG` (~13) | Admin accounts, authority granting, command approvals (`APPROVE PENDINGCMD`), server definitions, scripts, and cloud connections. |
| **Operations** | [`main_ops_protection.py`](../../src/sp_mcp_server/main_ops_protection.py)<br>[`main_ops_maintenance.py`](../../src/sp_mcp_server/main_ops_maintenance.py)<br>[`main_ops_rules.py`](../../src/sp_mcp_server/main_ops_rules.py) | `ISP_OPS_PROTECTION` (~10)<br>`ISP_OPS_MAINTENANCE` (~12)<br>`ISP_OPS_RULES` (~13) | DB backup/restore, DR media, replication, data movement, storage reclamation, automation rules, subrules, and alerts. |
| **Unified Server** | [`main.py`](../../src/sp_mcp_server/main.py) | Configurable via `--enable-servers` | Unified server combining all selected modules over stdio or HTTP. |

---

## 7. Core Component Reference

### 7.1 Entry Points (`main.py` / `main_*.py`)

**Responsibilities:**
- Parse command-line arguments (`--enable-servers`, `--mode`)
- Invoke `secure_startup()` for `.env` permission and credential checks
- Select and enable server modules based on configuration
- Initialize the async runtime and start the MCP server

### 7.2 MCP Factory (`mcp_factory.py`)

**Responsibilities:**
- Instantiate command classes with appropriate CLI wrappers
- Enforce `SESSIONSECURITY=STRICT` and lockout policy checks at startup
- Query SP administrator privilege class and filter tools accordingly
- Resolve ephemeral session leases deterministically (Arg → ContextVar → Connection ID)
- Enforce OIDC subject binding and prevent cross-client session reuse (`DAUTH-10`)
- Enforce target server stanza binding (`DAUTH-7`)
- Emit compound dual-identity audit records to ACTLOG via `DEFINE SCRATCHPADENTRY` (`POL-4`/`NR-1`)
- Route tool calls: privilege check → session/subject check → target server check → audit record → command execution
- Configure rotating file logs with credential redaction filters and console output

### 7.3 Server Groups (`server_groups.py`)

Organizes command classes into named functional groups that entry points register selectively via `--enable-servers`. Enables least-privilege scoping at the process level.

### 7.4 Command Layer (`commands/`)

Three abstract base classes drive all command implementations:

| Base Class | CLI Wrapper | Use Case | Examples |
| :--- | :--- | :--- | :--- |
| `BaseCommand` | `DsmAdmcWrapper` | Online administrative commands; active server connection required | `RegisterNode`, `DefineStoragePool`, `QueryClient` |
| `BaseOfflineCommand` | `DsmServWrapper` | Offline database operations; no active server connection needed | `QueryOfflineDBSpace`, `QueryOfflineLog` |
| `BaseServermonCommand` | `ServermonWrapper` | Server monitoring; parses XML output | `RunServerMon` |

**Command class structure:**

```python
class ExampleCommand(BaseCommand):
    @property
    def name(self) -> str: return "command_name"

    @property
    def description(self) -> str: return "Command description"

    @property
    def required_privilege(self) -> str:
        return "storage"            # system | policy | storage | operator | any

    @property
    def is_read_only(self) -> bool:
        return False                # True only for strictly read-only tools (default False)

    @property
    def args_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "param1": {"type": "string", "pattern": "^[A-Za-z0-9_.\\-+&]{1,30}$",
                           "maxLength": 30, "description": "..."},
            },
            "required": ["param1"],
        }

    def execute(self, arguments: dict) -> str:
        return self._execute_simple_query(f"QUERY ... {arguments['param1']}")
```

`is_read_only` is declared per class, defaults to `False` on all three base classes, and is never inferred from the tool name or from `required_privilege`. Every command declares its execution timeout through `timeout_seconds` (default 30 s for queries); commands whose foreground execution can legitimately run longer (those accepting `WAIT=YES`, and synchronous operations such as `MOVE DATA`, `MIGRATE STGPOOL`, `RECLAIM STGPOOL`) declare a larger value or are required to run with `WAIT=NO` and return a process id.

### 7.5 CLI Wrapper Layer (`cli_wrapper.py`)

| Wrapper | Binary | Key Behaviours |
| :--- | :--- | :--- |
| `DsmAdmcWrapper` | `dsmadmc` | Credentials delivered by a per-call `0600` `-CREDENTIALSFILE` in a private `0700` directory (`SP_MCP_CRED_DIR`), or by the optional stash (`PASSWORDACCESS GENERATE`, service accounts); never `-ID=`/`-PA=` with a password; `execute()` for standard commands; `execute_silent()` for password-bearing commands, delivered through a `0600` macro file run with the `MACRO` command so the secret is absent from argv and logs |
| `DsmServWrapper` | `dsmserv` | `sudo -u <instance_user>` execution; `LD_LIBRARY_PATH` management for offline DB access; accepts a per-command timeout |
| `ServermonWrapper` | `servermon` | `sudo -u <instance_user>` execution; XML output parsing; real-time metrics extraction; accepts a per-command timeout |

**Timeout contract.** All command execution goes through `_execute_simple_query` / `_execute_silent_query` (or an equivalent that takes `timeout_seconds`); direct `self.cli.execute(...)` / `execute_silent(...)` calls under `commands/` without a `timeout=` argument are flagged by `tests/test_cli_credentials.py::TestDirectCliCallsPassTimeout`. `BaseOfflineCommand._execute_utility` and `BaseServermonCommand._execute_servermon` accept a timeout and pass it to the wrappers instead of a hard-coded 30 s. An upper bound (for example `SP_MCP_MAX_TIMEOUT`) caps any declared value. On timeout (return code 124) the Storage Protect server may still be running the operation; results must say so and point to `QUERY PROCESS` / `QUERY SESSION`. For `BACKUP DB`, `WAIT=NO` is the default (the server runs the process in the background), so a foreground timeout matters only with `WAIT=YES`.

### 7.6 Configuration Management (`config.py`)

**Required variables:**
- `SP_ADMIN_ID` — Administrator username
- `SP_ADMIN_PASSWORD` — Administrator password

**Optional variables:**
- `TCPSERVERADDRESS` — Server hostname / IP
- `SP_SERVER_PORT` / `TCPPORT` — Server port (default: 1500)
- `SP_DSMSERV_PATH` — Path to `dsmserv` executable
- `SP_SERVER_INSTANCE_DIR` — Server instance directory
- `SP_SERVERMON_PATH` — Path to `servermon` executable
- `SP_SERVERMON_XML_DIR` — Directory for servermon XML output
- `SP_INSTANCE_USER` — TSM instance user (required for `dsmserv`/`servermon` commands)

The `secure_startup()` helper verifies that the `.env` file has POSIX `0600` permissions before loading it, and exits the process if the check fails.

---

## 8. Operation Modes

| Mode | Description | Command Types Available |
| :--- | :--- | :--- |
| **Full** (default) | All commands available; create, update, delete operations enabled | `is_read_only=True` and `is_read_only=False` |
| **Read-Only** | Query and informational commands only; no state-changing operations | `is_read_only=True` only (explicitly declared per class; missing attribute counts as mutating) |

The factory filters registered tool classes at startup based on the selected mode. Read-Only mode is suitable for monitoring, reporting, and auditing workflows.

---

## 9. Extension Points

### 9.1 Adding a New Command

**Step 1 — Implement the command class:**

```python
# src/sp_mcp_server/commands/clients/new_command.py
from ..base import BaseCommand

class NewCommand(BaseCommand):
    name = "new_command"
    description = "Description of the command"
    required_privilege = "any"
    read_only = True

    args_schema = {
        "type": "object",
        "properties": {
            "param": {"type": "string", "description": "Target node name"}
        },
        "required": ["param"]
    }

    def execute(self, args: dict) -> str:
        return self.cli.execute("SP COMMAND NODE=%s" % args["param"]).stdout
```

**Step 2 — Register in the relevant server group:**

```python
# src/sp_mcp_server/server_groups.py
from sp_mcp_server.commands.clients.new_command import NewCommand

ISP_CLIENTS_CORE = [
    # ... existing commands
    NewCommand,
]
```

**Step 3 — Verify via the unified entry point:**

```bash
python -m sp_mcp_server.main --enable-servers clients
```

### 9.2 Adding a New Server Group

**Step 1 — Define the group in `server_groups.py`:**

```python
ISP_NEW_GROUP = [
    Command1,
    Command2,
]
```

**Step 2 — Register in `main.py`:**

```python
SERVER_GROUPS = {
    # ... existing groups
    "new_group": ISP_NEW_GROUP,
}
```

**Step 3 — Enable via CLI:**

```bash
python -m sp_mcp_server.main --enable-servers new_group
```

---

## 10. Deployment Patterns

### 10.1 Standalone (Co-located)

MCP server runs on the same host as IBM Storage Protect:

```mermaid
graph LR
    A["MCP Client\n(AI Agent)"] -->|stdio / SSH| B["IBM Storage Protect Host\n(MCP Server + dsmadmc + dsmserv + servermon)"]
```

### 10.2 Remote over SSH

MCP server runs on the client machine; commands forwarded over SSH:

```mermaid
graph LR
    A["MCP Client\n(Mac / Linux)"] -->|SSH stdio| B["IBM SP Server\n(MCP Server + IBM SP Components)"]
```

### 10.3 Multi-Server

A single AI agent connects to multiple independent MCP server instances, one per SP server:

```mermaid
graph TD
    A["MCP Client\n(AI Agent)"] --> B["SP-1\nMCP Server"]
    A --> C["SP-2\nMCP Server"]
    A --> D["SP-3\nMCP Server"]
    A --> E["SP-4\nMCP Server"]
```

---

## 11. Logging & Monitoring

### Log Configuration

| Property | Value |
| :--- | :--- |
| Primary location | `/var/log/ibm-sp-mcp-server/mcp-server.log` |
| Fallback location | `<tmpdir>/ibm-sp-mcp-server-<uid>/` (per-uid, must be a real directory owned by the service user; forced to `0700`). If it fails validation, file logging is disabled and only stderr is used |
| Permissions | Log files `0600`; directories created by the server `0700` |
| Rotation | 10 MB max file size, 5 backup files |
| File log level | INFO (`SP_MCP_LOG_LEVEL` to change). Third-party SDK/HTTP loggers (`mcp`, `httpx`, `httpcore`, `starlette`) are pinned to WARNING so raw request bodies are never persisted. A redaction filter masks `password`/`token`/`secret`/`Bearer` values as a backstop |
| Console log level | INFO |
| Initialisation | Explicit `setup_logging()` call from each entry point, after `secure_startup()` and before `create_mcp_server()`; importing any module has no filesystem side effects (module-level code only calls `logging.getLogger("ibm-sp-mcp-server")`). Records emitted before initialisation go to the root logger's default handler (stderr, WARNING and above) only. **Status: target design — the source still calls `setup_logging()` at import (`mcp_factory.py:278`); relocating the call is outstanding** |
| Format | `timestamp · logger · level · file:line · message` |

### Log Categories

- **Server Lifecycle** — startup, shutdown, configuration changes
- **Tool Execution** — tool calls, arguments (with secret masking), results
- **CLI Operations** — command execution, output parsing, return codes
- **Security Events** — privilege denials, session lifecycle, audit write failures
- **Errors** — exceptions, schema validation failures, CLI errors

### Monitoring Points

- Tool execution latency
- CLI command success/failure rates
- Error patterns and frequencies
- Session creation, expiry, and revocation events
- Server resource utilization (via `servermon`)

---

## 12. Performance Considerations

1. **Async Execution**: Tool calls execute in a thread pool; MCP protocol I/O is non-blocking; concurrent command execution is supported.
2. **CLI Optimization**: Output parsing is optimized to avoid buffering large result sets; `dsmadmc` stash authentication avoids per-call credential round-trips.
3. **Resource Management**: CLI sub-processes are cleaned up after each invocation; log rotation prevents disk exhaustion.
4. **Timeouts**: Each command declares its timeout (`timeout_seconds`; default 30 s). Long foreground operations declare larger values or run with `WAIT=NO`; see the timeout contract in §7.5.

---

## 13. Testing Strategy

| Test Layer | Scope | Key Areas |
| :--- | :--- | :--- |
| **Unit** | Individual classes and functions | Command validation logic, output parsing, JSON Schema validation |
| **Integration** | CLI wrapper functionality | End-to-end command execution, error handling, mode filtering |
| **Security Regression** | `tests/test_sec_*.py` | 259 tests covering all audit remediation items (AUD-07, AUD-08, DAUTH-7, DAUTH-10, POL-4, OIDC scopes, transport isolation, session lifecycle, credential delivery, command contracts) |
| **Full Suite** | All modules | 431 automated tests passing across unit, integration, and security controls |

Run the full test suite:

```bash
pytest tests/ -v
```

The baseline `pytest` invocation requires only `pytest` and `pytest-asyncio`; it must not depend on optional plugins. Allure reporting is an opt-in layer enabled explicitly (`pytest tests/ --alluredir=allure-results --clean-alluredir`, typically in CI). `-v` may remain in `addopts`; `--alluredir` and `--clean-alluredir` must not.

---

## 14. Security Design References

For domain-specific detailed security control specifications:
- [`docs/design/security-dynamic-authn.md`](../design/security-dynamic-authn.md) — Dynamic & Delegated User Authentication (Challenge-Response, Multi-Client Isolation).
- [`docs/design/security-network.md`](../design/security-network.md) — Network Security, SSH Transport & TLS Enforcement.
- [`docs/design/security-identity-credentials.md`](../design/security-identity-credentials.md) — Tiered Credentials, Stash Mode & Keyring Integration.
- [`docs/design/security-access.md`](../design/security-access.md) — Tool Privilege Gating & Sudoers Execution.
- [`docs/design/security-policy.md`](../design/security-policy.md) — Command Approval, Password Policies & ACTLOG Audit Trail.
- [`docs/design/security-integrations.md`](../design/security-integrations.md) — OAuth 2.1 / OIDC HTTP Transport & Secrets Reference Resolution.
- [`docs/design/security-non-repudiation.md`](../design/security-non-repudiation.md) — Non-Repudiation, Activity Log Attribution & Forensic Correlation.

---

## 15. Directory Structure & Key Files

```
storage-protect-mcp-server/
├── pyproject.toml                     # Package dependencies, CLI entry points
├── src/sp_mcp_server/
│   ├── __init__.py                    # Package exports
│   ├── cli_wrapper.py                 # DsmAdmcWrapper, DsmServWrapper, ServermonWrapper
│   ├── config.py                      # ServerConfig, secure_startup(), credential resolution
│   ├── http_server.py                 # FastAPI / Starlette OIDC Bearer Token middleware, SSE transport
│   ├── mcp_factory.py                 # Core MCP server factory, security gates, audit logging
│   ├── session.py                     # Ephemeral SessionManager, SessionLease, transport scoping
│   ├── server_groups.py               # Tool group definitions across all modules
│   ├── main.py                        # Unified server entry point (--enable-servers)
│   ├── main_*.py                      # Domain-specific and legacy micro-server entry points
│   └── commands/                      # Command implementations
│       ├── base.py                    # BaseCommand, BaseOfflineCommand, BaseServermonCommand
│       ├── offline.py                 # Offline DB/log tools (dsmserv)
│       ├── servermon.py               # Servermon diagnostic tools
│       ├── clients/                   # assoc.py, groups.py, info.py, node.py, opt.py
│       ├── storage/                   # content.py, datamover.py, device.py, drive.py, ...
│       ├── policies/                  # copy.py, domain.py, mgmt.py, policyset.py, ...
│       ├── system/                    # admin.py, auth.py (AuthenticateSession, LogoutSession), config.py, conn.py, logs.py, script.py, ...
│       └── operations/                # alerts.py, approval.py, backupset.py, catalog.py, ...
├── config/
│   └── dsm.sys.template               # dsmadmc client-options template (SSL Yes, SSLREQUIRED Yes, PASSWORDACCESS GENERATE)
├── scripts/
│   └── provision-sp-service-accounts.sh  # Idempotent SP service account provisioning (5 tiers, SESSIONSECURITY=STRICT)
├── tests/                             # Test suite (431 automated tests passing)
│   ├── conftest.py                    # Windows event loop and mock test fixtures
│   ├── fixtures.py                    # Mock CLI responses and SP outputs
│   ├── sse_helpers.py                 # SSE test helpers
│   ├── command_inventory.py           # Command inventory used by contract tests
│   ├── test_cli_credentials.py        # CRED-1/CRED-2 credential tiers, credentials-file delivery, wrapper backstop, timeouts (92)
│   ├── test_cli_wrapper.py            # CLI wrapper tests (13)
│   ├── test_commands.py               # Base command tests (10)
│   ├── test_config.py                 # Configuration loader tests (8)
│   ├── test_core_components.py        # Core component integration tests (7)
│   ├── test_privileges_parser.py      # SP privilege parsing and session-security parsing (24)
│   ├── test_sec_audit_trail.py        # POL-4 / NR-1 ACTLOG and TLS tests (8)
│   ├── test_sec_command_contracts.py  # Argument validation, read-only default-deny, dispatcher tests (116)
│   ├── test_sec_dynamic_auth.py       # Dynamic challenge, OIDC scopes, DAUTH-10 multi-client tests (27)
│   ├── test_sec_log_hardening.py      # Log hardening & credential redaction tests (23)
│   ├── test_sec_oauth2.py             # OA-8 SSE session context and token lifetime tests (7)
│   ├── test_sec_password_commands.py  # Silent password command tests (12)
│   ├── test_sec_session_lifecycle.py  # Session lifecycle, zeroing, target-server tests (18)
│   ├── test_sec_sse_binding.py        # DAUTH-11 SSE stream binding tests (25)
│   └── test_sec_startup.py            # SessionSecurity, env permissions, lockout tests (23)
└── docs/                              # Comprehensive documentation
    ├── design/                        # Domain-specific security design specifications
    ├── architecture/                  # System & module-specific architecture docs
    ├── analysis/                      # Security design analysis & gap closure validation
    ├── traceability/                  # Traceability matrix and gap analysis
    └── guides/                        # User, installation, configuration, and troubleshooting guides
```

---

## 16. Future Enhancements

1. **Command Result Caching**: Cache query results for frequently accessed data with TTL-based invalidation.
2. **Batch Operations**: Multi-command transactions with atomic rollback support.
3. **Advanced Monitoring**: Real-time metrics streaming and alerting integration.
4. **High Availability**: Failover support, load balancing across SP server replicas, and state synchronization.
