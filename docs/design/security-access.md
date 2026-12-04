# Security Design: Access Management

* **Domain**: Access Management
* **Status**: Implemented baseline — static, dynamic-session, and OIDC call-time gates are present
* **Implementation spec**: [`docs/implement/impl-security-access.md`](../implement/impl-security-access.md)
* **Gaps closed**: A1, A2, A3, A4 (from [`docs/analysis/security-design-analysis.md`](../analysis/security-design-analysis.md))

---

## Overview

The implementation adds per-tool privilege annotations, static service-account tool registration filtering, dynamic-session privilege checks, OIDC call-time authorization, and replaces `su` with `sudo` to align with the sudoers allowlist model.

| Change | ID | Gaps closed |
|--------|-----|-------------|
| `required_privilege` property on all base command classes | ACC-1 | A1, A2 |
| Self-narrowing tool registration in `mcp_factory.py` | ACC-2 | A1, A2, A3 |
| Annotate all ~130 concrete command classes & dynamic call-time gate | ACC-3 | A2, A3 |
| Replace `su` with `sudo -u -- ` in `DsmServWrapper` / `ServermonWrapper` | ACC-4 | A4 |
| Live SSE session context synchronization & call-time token expiration / privilege gating | OA-8 | OA-8, VUL0790479 |

---

## Architecture

### Privilege Hierarchy

IBM Storage Protect defines five privilege classes. They are **not** a single ladder: `system` satisfies every tier; `policy`, `storage` and `operator` are mutually independent; every account satisfies `any`.

```
system  ⊃  { policy, storage, operator }  ⊃  any      (policy, storage, operator are mutually independent)
```

The satisfaction relation is defined **once**, in `config.py` (`PRIVILEGE_SATISFIES` / `privilege_satisfies(account, required)`), and imported by the command layer, the factory, the credential selector and the HTTP server. No component may keep a private ordering or rank of tiers. The tuple `PRIVILEGE_TIERS` lists valid tier names only; its order carries no semantics.

A service account at a given tier **satisfies** the following tiers:

| Account privilege | Satisfies | Does NOT satisfy |
|-------------------|-----------|-----------------|
| `system` | system, policy, storage, operator, any | — |
| `policy` | policy, any | system, storage, operator |
| `storage` | storage, any | system, policy, operator |
| `operator` | operator, any | system, policy, storage |
| `any` | any | system, policy, storage, operator |

### Tool Registration Flow (ACC-2)

The flow below describes service-account registration. Dynamic and OIDC modes add the call-time authorization gate in `handle_call_tool()`.

```mermaid
flowchart TD
    A[create_mcp_server] --> B[load_config]
    B --> C{SP_MCP_AUTH_MODE\n== 'dynamic'?}
    C -- yes --> D[Register all available tools\nEnforce privilege dynamically at call time]
    C -- no --> E[DsmAdmcWrapper NET-1 gate]
    E --> F[QUERY ADMIN credentials]
    F --> G[parse_sp_privileges: SELECT FROM ADMINS → set of classes]
    G --> H{account privilege classes}
    H --> I[PRIVILEGE_SATISFIES lookup]
    I --> J{for each tool class}
    J --> K{required_privilege\nin satisfies?}
    K -- yes --> L[register tool]
    K -- no --> M[skip tool\nlog debug]
    L --> N[Server ready with\nfiltered tool set]
    D --> N
```

**ACC-2 Parsing & Registration Invariants:**
1. **Single Shared, Position-Independent Parsing**: Startup privilege detection and `authenticate_session` both call one function, `parse_sp_privileges()`, which returns the **set** of privilege classes the administrator holds. It reads the `ADMINS` table (`SELECT admin_name, system_priv, policy_priv, storage_priv, operator_priv FROM admins WHERE ...`), whose column order is fixed by the select list, rather than indexing into `QUERY ADMIN` CSV output. If only `FORMAT=DETAILED` output is available, the parser keys on field labels, never on column indexes. A value of `YES` or `INCLUDED WITH SYSTEM` grants the class; `system` is granted only by the System column. Output that cannot be parsed yields `{"any"}` and a startup warning; it never yields a higher tier. No other module may implement its own privilege parsing. *(The presence of `operator_priv` in `ADMINS` and the CSV column order of `QUERY ADMIN` must be confirmed against a live server before implementation; see the fixture requirement in [`impl-security-access.md`](../implement/impl-security-access.md) ACC-2.)*
2. **Dynamic Mode Bypass**: When `SP_MCP_AUTH_MODE == "dynamic"`, static tool filtering at startup is bypassed, and all tools are registered. This ensures dynamically authenticated administrators (e.g. system or policy level) are not blocked from administrative tools due to the presence of a minimal or read-only startup service account.

### Dynamic & OIDC Call-Time Authorization Gate (ACC-3 & OA-8)

While static service-account tool registration filters available tools at startup (ACC-2), runtime invocation over multi-tenant network transports requires dynamic call-time evaluation:

1. **Stdio Transport**: Tool execution evaluates `current_request_privilege.get()`.
2. **HTTP/SSE Transport (`OA-8`)**:
   - Because Starlette/AnyIO SSE executes `mcp_server.run()` in a long-lived task that captures static connection-time context, tool execution dynamically resolves live context from `get_sse_session_context(connection_id)`.
   - **Fail-Closed Privilege Invariant**: If tool invocation occurs over HTTP/SSE and `effective_privilege` cannot be resolved (or is `None`), the request is immediately rejected with `AUTHORIZATION_DENIED`. It must never fail open.
   - **Token Expiration Gate**: Prior to privilege checks, the gate verifies `time.time() <= session_ctx.active_exp`. If expired, execution fails closed with `AUTHENTICATION_REQUIRED` (`code: -32001`).
   - **Dynamic Scope Enforcement**: The gate verifies `_privilege_satisfies(session_ctx.active_privilege, tool_privilege)`. If the caller's active POST token does not possess the required privilege tier, execution fails closed with `AUTHORIZATION_DENIED` (`code: -32001`).
   - **Single Source of Truth**: The privilege vocabulary, the satisfaction relation and `privilege_satisfies()` are defined once, in `config.py`, and imported by the command layer, the factory, the credential selector and the HTTP server. `system` satisfies every tier; `policy`, `storage` and `operator` are mutually independent and each satisfies only itself and `any`. `http_server.py` keeps no private rank function: a token carrying several scopes grants the *set* of corresponding tiers.
   - **Explicit Transport**: The entry point tells the factory the active transport (`create_mcp_server(..., transport="stdio" | "http")`). The fail-closed rule above is evaluated against that value and is never inferred from `ServerConfig`. Entry points that do not pass it (all `main_*.py` micro-servers) are stdio-only.

### Privilege Annotation and Read-Only Classification (ACC-1 & ACC-3)

Every concrete command class overrides `required_privilege`. In addition, to prevent unsafe tool classification, tool safety is determined by an explicit `is_read_only` boolean property on the base command classes:
* Relying on name substring matching (e.g. `"info" in self.name`) or on `required_privilege == "any"` is prohibited, as mutating tools such as `update_*_info` or `withdraw_pending_command` would otherwise be incorrectly exposed in read-only mode (`--mode read-only`).
* Tools default to `is_read_only = False`, and query/read-only command classes explicitly declare `is_read_only = True`.
* The default applies to `BaseCommand`, `BaseOfflineCommand` and `BaseServermonCommand` alike. `tool_type` is derived solely from `is_read_only`. The tool-mode filter treats any class without an explicit `is_read_only = True` as mutating; there is no `"read-only"` fallback for a missing attribute.
* `required_privilege == "any"` does not imply read-only. Privilege answers "who may run it"; `is_read_only` answers "does it change state".
* A tool is read-only only if every code path issues `QUERY` / `SELECT` / `SHOW` / `HELP`-class commands. `authenticate_session` and `logout_session` touch only server-local session state; whether they are exposed in read-only mode is an explicit documented exception, not a side effect of a heuristic.
* A CI classification test (see [`impl-security-access.md`](../implement/impl-security-access.md) ACC-3) rejects a read-only class whose `execute()` can emit a state-changing SP verb.

```mermaid
classDiagram
    class BaseCommand {
        +required_privilege() str
        +is_read_only() bool
        +tool_type() str
    }
    class DefineAdmin {
        +required_privilege() str  "system"
    }
    class QueryAdminUser {
        +required_privilege() str  "any"
    }
    class RegisterNode {
        +required_privilege() str  "policy"
    }
    class DefineStoragePool {
        +required_privilege() str  "storage"
    }
    class BackupDB {
        +required_privilege() str  "operator"
    }
    BaseCommand <|-- DefineAdmin
    BaseCommand <|-- QueryAdminUser
    BaseCommand <|-- RegisterNode
    BaseCommand <|-- DefineStoragePool
    BaseCommand <|-- BackupDB
```

### sudo-Based Privilege Escalation (ACC-4)

```mermaid
sequenceDiagram
    participant MCP as MCP Server (mcp-runner)
    participant Sudo as sudo
    participant Kernel as OS Kernel
    participant Proc as dsmserv / servermon (tsmsvr01)

    Note over MCP,Proc: Old: su - tsmsvr01 -c "dsmserv ..." (shell injection risk)
    Note over MCP,Proc: New: sudo -u tsmsvr01 -- /path/to/dsmserv [args...]

    MCP->>Sudo: sudo -u tsmsvr01 -- /opt/.../dsmserv -i /instance DISPLAY DBSPACE
    Sudo->>Kernel: check /etc/sudoers.d/mcp-server allowlist
    Kernel-->>Sudo: allowed
    Sudo->>Proc: exec as tsmsvr01
    Proc-->>MCP: stdout / returncode
```

The `sudo` approach prevents shell-injection attacks that were possible with `su - user -c "joined_string"`. Each argument is passed directly to `exec()` without a shell.

---

## Required sudoers Rule

Deploy this file on each SP server at `/etc/sudoers.d/mcp-server`:

```bash
# /etc/sudoers.d/mcp-server
# Allows mcp-runner to run specific SP binaries as the instance user.
# Adjust paths to match your SP installation.

mcp-runner ALL=(tsmsvr01) NOPASSWD: /opt/tivoli/tsm/server/bin/dsmserv
mcp-runner ALL=(tsmsvr01) NOPASSWD: /opt/tivoli/tsm/server/bin/servermon
```

---

## Privilege Mapping by Command Group

### System commands

| Class | `required_privilege` |
|-------|---------------------|
| `DefineAdmin`, `UpdateUser`, `DeleteAdmin`, `SetUserLock` | `system` |
| `GrantAuthority`, `RevokeAuthority`, `RegisterLicense` | `system` |
| `DefineServer`, `UpdateServer`, `DeleteServer` | `system` |
| `DefineServerGroup`, `UpdateServerGroup`, `DeleteServerGroup` | `system` |
| `DefineGroupMember`, `DeleteGroupMember` | `system` |
| `DefineEventServer`, `DeleteEventServer` | `system` |
| `DefineConnection`, `UpdateConnection`, `DeleteConnection` | `system` |
| `DefineMachine`, `UpdateMachine`, `DeleteMachine` | `system` |
| `DefineScript`, `UpdateScript`, `DeleteScript` | `system` |
| `QueryAdminUser`, `QueryLicenseInfo`, `QueryServerStatus`, `QueryServerOption` | `any` |
| `QueryCatalog*`, `QuerySystemInfo`, `QueryMonitoring*` | `any` |
| `QueryRecoveryLog`, `QueryEnabled/EventRules/Receiver` | `any` |
| `QueryAutomationScript` | `any` |

### Client commands

| Class | `required_privilege` |
|-------|---------------------|
| `RegisterNode`, `RenameClient`, `UpdateNode`, `DeleteClient/Node` | `policy` |
| `DefineAssociation`, `DeleteAssociation` | `policy` |
| `DefineNodeGroup`, `DefineNodeGroupMember`, `UpdateNodeGroup`, `RemoveClientFromGroup`, `DeleteNodeGroup` | `policy` |
| `DefineClientOpt*`, `UpdateClientOpt*`, `UpdateProfile`, `DeleteClientOpt*` | `policy` |
| `SetClientLock` | `operator` |
| All `Query*` client commands | `any` |

### Storage commands

| Class | `required_privilege` |
|-------|---------------------|
| `DefineStoragePool`, `DefineStoragePoolDirectory`, `UpdateStoragePool/Target`, `DeleteStorage*` | `storage` |
| `DefineVolume`, `UpdateVolumeHistory`, `DeleteVolume` | `storage` |
| `DefineLibrary`, `UpdateLibrary`, `DeleteLibrary` | `storage` |
| `DefineDrive`, `UpdateDrive`, `DeleteDrive` | `storage` |
| `DefineDeviceClass`, `UpdateDeviceClass`, `DeleteDeviceClass` | `storage` |
| `DefineDataMover`, `UpdateDataMover`, `DeleteDataMover` | `storage` |
| `DefinePath`, `UpdatePath`, `DeletePath` | `storage` |
| `UpdateVolume` | `operator` |
| All `Query*` storage commands | `any` |

### Policy commands

| Class | `required_privilege` |
|-------|---------------------|
| `DefinePolicyDomain`, `UpdatePolicyDomain`, `UpdateObjectDomain`, `DeletePolicyDomain` | `policy` |
| `DefinePolicySet`, `UpdatePolicySet`, `ActivatePolicySet`, `ValidatePolicySet`, `DeletePolicySet` | `policy` |
| `DefineManagementClass`, `UpdateManagementClass`, `DeleteManagementClass`, `AssignDefMgmtClass` | `policy` |
| `DefineCopyGroup`, `UpdateCopyGroup`, `DeleteCopyGroup` | `policy` |
| `DefineSchedule`, `UpdateSchedule`, `DeleteSchedule` | `policy` |
| All `Query*` policy commands | `any` |

### Operations commands

| Class | `required_privilege` |
|-------|---------------------|
| `BackupDB`, `ProtectCatalog` | `operator` |
| `DefineAlertTrigger`, `UpdateAlertTrigger/Status`, `DeleteAlertTrigger` | `operator` |
| `DefineBackupSet`, `UpdateBackupSet`, `DeleteBackupSet` | `operator` |
| `DefineRecoveryMedia`, `UpdateRecoveryMedia`, `DeleteRecoveryMedia` | `operator` |
| `DefineScratchPadEntry`, `UpdateScratchPadEntry`, `DeleteScratchPadEntry` | `operator` |
| `MoveDataContainer`, `MoveClientData`, `MigrateStorageTarget`, `ReclaimStorageSpace` | `storage` |
| `UpdateCollocationGroup` | `storage` |
| `DefineStorageRule`, `UpdateStorageRule`, `DeleteStorageRule` | `storage` |
| `DefineSpaceTrigger`, `UpdateSpaceTrigger`, `DeleteSpaceTrigger` | `storage` |
| `DefineStatusThreshold`, `UpdateStatusThreshold`, `DeleteStatusThreshold` | `operator` |
| `DefineHold`, `DeleteHold`, `DefineRetentionRule` | `policy` |
| `DefineSubRule`, `UpdateSubRule`, `DeleteSubRule` | `policy` |
| `DefineClientAction` | `policy` |
| `DefineObjectDomain`, `DefineVirtualFSMapping`, `UpdateVirtualFSMapping`, `DeleteVirtualFSMapping` | `policy` |
| `RestoreDB`, `RestoreCatalog` | `system` |
| All `Query*` operations commands | `any` |

### Offline / Servermon

| Class | Base default |
|-------|-------------|
| `QueryOfflineDBSpace`, `QueryOfflineLog` | `system` (via `BaseOfflineCommand`) |
| `RunServerMon` | `operator` (via `BaseServermonCommand`) |

---

## Files Changed

| File | Change |
|------|--------|
| [`src/sp_mcp_server/commands/base.py`](../../src/sp_mcp_server/commands/base.py) | ACC-1: `required_privilege` property added to all three base classes; explicit `is_read_only` (default `False`) on all three; imports the tier vocabulary from `config.py` |
| [`src/sp_mcp_server/config.py`](../../src/sp_mcp_server/config.py) | Single source of truth for `PRIVILEGE_TIERS`, `PRIVILEGE_SATISFIES` and `privilege_satisfies()` |
| [`src/sp_mcp_server/mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | ACC-2: shared `parse_sp_privileges()` call, privilege gate in `create_mcp_server()`, explicit `transport` argument |
| All `src/sp_mcp_server/commands/**/*.py` (41 files) | ACC-3: `required_privilege` injected into every concrete command class |
| [`src/sp_mcp_server/cli_wrapper.py`](../../src/sp_mcp_server/cli_wrapper.py) | ACC-4: `su` → `sudo -u <user> --` in `DsmServWrapper` and `ServermonWrapper` |
| [`tests/test_cli_wrapper.py`](../../tests/test_cli_wrapper.py) | Updated test assertions for sudo pattern |
| [`tests/test_core_components.py`](../../tests/test_core_components.py) | Updated test assertions for sudo pattern |

---

## Deployment Checklist

```
[ ] Deploy /etc/sudoers.d/mcp-server on each SP server
[ ] Verify: sudo visudo -cf /etc/sudoers.d/mcp-server (no syntax errors)
[ ] Verify: sudo -u tsmsvr01 /opt/.../dsmserv -? (runs without password prompt)
[ ] Confirm no su calls remain: grep -r "\"su\"" src/
[ ] Test read-only deployment: configure only SP_ADMIN_ID_READONLY,
    verify only Query* tools appear in tool list
[ ] Test system deployment: configure SP_ADMIN_ID_SYSTEM,
    verify all tools appear in tool list
```
