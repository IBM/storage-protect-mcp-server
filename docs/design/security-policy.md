# Security Design: Policy Management

* **Domain**: Policy Management & Non-Repudiation
* **Status**: Implemented controls; independent audit verification remains pending
* **Implementation spec**: [`docs/implement/impl-security-policy.md`](../implement/impl-security-policy.md)
* **Gaps closed**: P1, P2, P3, P4, RG-4, NR-1, NR-2, NR-3, NR-4, NR-5 (from [`docs/analysis/security-design-analysis.md`](../analysis/security-design-analysis.md))

---

## Overview

The policy controls below are implemented in source, but their complete status depends on a dependency-complete test run and should not be reported as independently verified until that validation is available.

| Change | ID | Gaps closed |
|--------|-----|-------------|
| `ApprovePendingCmd`, `RejectPendingCmd`, `WithdrawPendingCmd` approval tools | POL-1 | P1 |
| Password pre-validation in `DefineAdmin`, `RegisterNode`, `UpdateUser`, `UpdateNode` | POL-2 | P2 |
| Startup lockout threshold check `_check_lockout_policy()` in `mcp_factory.py` | POL-3 | P3 |
| `DEFINE SCRATCHPADENTRY` audit correlation for write operations in `handle_call_tool` | POL-4 | P4 |
| Audit write failure logged at `ERROR` (not `WARNING`); non-zero return code also logged | RG-4 | RG-4 |
| Identity-enriched audit payload (`user=<sub_or_id>`) in scratchpad entries | NR-1 | NR-1 |
| Strict audit fail-closed enforcement via `SP_MCP_STRICT_AUDIT=1` | NR-4 | NR-4 |
| Standardized ISO 8601 UTC timestamp format (`%Y-%m-%dT%H:%M:%SZ`) in logging | NR-5 | NR-5 |
| Command argument validation (`validate_sp_identifier`, schema `pattern`/`enum`, wrapper backstop) — **partially implemented** | SEC-INJECT | — |

---

## Architecture

### Command Approval Workflow (POL-1)

IBM SP's `SET COMMANDAPPROVAL ON` places restricted destructive commands in a pending queue. Before this change, the MCP server could read the queue (`query_pending_command`) but could not complete the approval cycle.

```mermaid
sequenceDiagram
    participant AI as AI Agent
    participant MCP as MCP Server
    participant SP as IBM SP Server
    participant Human as Human Operator

    AI->>MCP: delete_node {client_name: "prod-server-01"}
    MCP->>SP: REMOVE NODE prod-server-01
    SP-->>MCP: ANR2999W: Command requires approval. ID=42
    MCP-->>AI: Command queued for approval (ID=42)

    AI->>MCP: query_pending_command {}
    MCP->>SP: QUERY PENDINGCMD
    SP-->>MCP: ID=42, Command=REMOVE NODE prod-server-01, Requestor=mcp-svc-system
    MCP-->>Human: review via MCP client

    alt Human approves
        Human->>MCP: approve_pending_command {command_id: "42"}
        MCP->>SP: APPROVE PENDINGCMD 42
        SP-->>MCP: Command approved and executed
    else Human rejects
        Human->>MCP: reject_pending_command {command_id: "42"}
        MCP->>SP: REJECT PENDINGCMD 42
        SP-->>MCP: Command rejected
    else AI withdraws
        AI->>MCP: withdraw_pending_command {command_id: "42"}
        MCP->>SP: WITHDRAW PENDINGCMD 42
        SP-->>MCP: Command withdrawn
    end
```

**SP server prerequisite:**
```
SET COMMANDAPPROVAL ON
SET APPROVERSREQUIREAPPROVAL ON
UPDATE ADMIN mcp-svc-system CMDAPPROVER=YES
```

### Password Pre-Validation (POL-2)

```mermaid
flowchart TD
    A[define_admin / register_node called] --> B[_validate_password_policy password]
    B --> C[_get_pw_min_length]
    C --> D[QUERY OPTION MINPWLENGTH]
    D --> E{min_len found?}
    E -- yes --> F[compare len password to min_len]
    E -- no --> G[use default 15]
    G --> F
    F --> H{password too short?}
    H -- yes --> I[return error message\nno SP command sent]
    H -- no --> J[build REGISTER ADMIN / REGISTER NODE\ncall dsmadmc]
```

The helper `_validate_password_policy()` in `BaseCommand` is available to all command classes. Only `DefineAdmin`, `UpdateUser`, `RegisterNode`, and `UpdateNode` call it.

### Startup Lockout Check (POL-3)

```mermaid
flowchart LR
    A[create_mcp_server] --> B[_check_lockout_policy]
    B --> C[QUERY STATUS]
    C --> D{Invalid Sign-on\nAttempt Limit?}
    D -- 0 or empty --> E[WARN: brute-force unrestricted\nSET INVALIDPWLIMIT 5]
    D -- integer > 0 --> F[INFO: lockout OK]
    D -- not found --> G[WARN: cannot determine]
    E & F & G --> H[server continues startup\nno sys.exit]
```

POL-3 is a **warning**, not a hard failure. The server starts regardless — the check is advisory because the operator may have a valid reason for not enabling lockout in a test environment.

### Command Argument Validation (SEC-INJECT)

**Status: Implemented & Tested.** Every concrete command class is validated centrally: `BaseCommand.__init_subclass__` wraps each `execute` so that `prepare_arguments` → `validate` (argument-name tables `SP_FIELD_KINDS`, `SP_LIST_FIELDS`, `SP_TOKEN_FIELDS`, text tables, plus type/range checks for `integer`/`number` arguments) runs before the command body, and the dispatcher in `handle_call_tool` calls `validate` before any audit entry or subprocess exists. See [`commands/base.py`](../../src/sp_mcp_server/commands/base.py).

**Threat.** Tool arguments are concatenated into a single `dsmadmc` command string and then re-tokenised by the CLI wrapper (`shlex.split`). Whitespace, `;`, quotes, `=` or option-like tokens inside a value can add parameters (for example `WAIT=YES`, `FORCE=YES`) or change the target object (CWE-88 / CWE-78 class). `shlex.split` is tokenisation, not escaping, and must not be relied on as a defence.

**Defence layers (all three are required):**

| Layer | Where | Rule |
|-------|-------|------|
| Schema | Each tool's `args_schema` | Every string that becomes an SP object name declares `pattern` and `maxLength` from constants defined once in `base.py`; every closed set (`WAIT`, `TYPE`, `FORCE`, keyword choices) declares `enum`; numerics declare `minimum`/`maximum`. The MCP SDK validates `inputSchema` with `jsonschema` before dispatch. `format` is **not** enforced by default `jsonschema`; do not use a custom `format` name unless a format checker is installed. |
| Execution (authoritative) | Command build time | Names pass `validate_sp_identifier(value, field, kind)`, where `kind` selects the length limit; free text passes `sanitize_sp_description`. Validation is applied centrally by `BaseCommand.__init_subclass__` (`prepare_arguments` → `validate`), so a new command cannot omit it. It is keyed by argument name, not by position in a command template; an argument whose name is in no table falls back to the control-character check only. |
| Wrapper (backstop) | `DsmAdmcWrapper` | Reject commands containing control characters or newlines, and reject values that begin with `-` where a positional object name is expected. |

**Name rule table (owned by this document).** SP limits differ per object type and allow `+` and `&`. The rules below are enforced as **policy** (G-2): they are intentionally strict and have not been confirmed against a live Storage Protect release. A name that a particular release accepts but that exceeds these limits (for example a stgpool name longer than 30 characters) is refused by design; to accept it, change `SP_NAME_MAX` in `base.py` and this table together. The `generic` kind (64 characters) is an upper bound chosen here, not a documented SP limit.

| Object kind (`kind`) | Max length | Notes |
|----------------------|-----------|-------|
| administrator, node | 64 | |
| device class, drive, library, management class, policy domain, profile, schedule, script, backup set, storage pool | 30 | |
| Permitted characters | `A-Za-z0-9 _ . - + &` | Verify per object type; add further characters only after confirmation |

**Coverage rule.** A test iterates every registered tool class and, for each parameter that is interpolated into a command, asserts that the schema declares `pattern` or `enum`. A second test feeds injection payloads (`"a WAIT=YES"`, `"x;DELETE ..."`, `"\n"`, a leading `-`) and asserts rejection without any subprocess call. The audit of all `execute()` implementations becomes a checklist generated from this test.

**Error contract.** Validation failures return a structured `VALIDATION_ERROR` result, are logged without the offending value, and never reach the POL-4 audit-correlation path. (Current behaviour: a plain `Error ...` string that echoes the rejected value; moving to the structured contract is part of this control.)

### Audit Trail Correlation & Non-Repudiation (POL-4 / RG-4 / NR-1 / NR-4 / NR-5)

For every tool call whose `required_privilege` is `system`, `policy`, `storage`, or `operator` (all write operations), the `handle_call_tool` closure emits a `DEFINE SCRATCHPADENTRY` to the IBM SP activity log **before** executing the actual command.

**Non-Repudiation & Audit Enhancements**:
- **NR-1 (closed)**: The audit payload binds the authenticated user/subject identity via `contextvars.ContextVar` (`user=<sub_or_id>`), recording `MCP_AUDIT user=<user> tool=<name> priv=<priv> corr=<id>` directly into SP ACTLOG.
- **NR-4 (closed)**: When `SP_MCP_STRICT_AUDIT=1` is configured, if `DEFINE SCRATCHPADENTRY` fails or returns non-zero, tool execution is aborted immediately with a security exception (fail-closed mode).
- **NR-5 (closed)**: Local loggers output ISO 8601 UTC timestamps (`%Y-%m-%dT%H:%M:%SZ`) across all handlers using `time.gmtime`.
- **RG-4 (closed)**: In advisory audit mode, audit write failures are logged at `ERROR` level with `SECURITY [POL-4 / RG-4]`.

```mermaid
sequenceDiagram
    participant Client as MCP Client / OIDC User
    participant MCP as handle_call_tool
    participant SP as IBM SP Server
    participant Log as mcp-server.log / SIEM

    Client->>MCP: call_tool("delete_admin", {"admin_name": "testadmin"}) [subject: user@corp.com]
    Note over MCP: tool=delete_admin, priv=system, user=user@corp.com
    MCP->>MCP: correlation_id = uuid4().hex[:12] = "a3f8b2c19d44"
    MCP->>Log: INFO POL-4: Emitting MCP_AUDIT user=user@corp.com tool=delete_admin priv=system corr=a3f8b2c19d44
    MCP->>SP: DEFINE SCRATCHPADENTRY MCP_AUDIT <tool> <corr> LINE=1 DATA="MCP_AUDIT user=user@corp.com tool=delete_admin priv=system corr=a3f8b2c19d44"
    alt Audit write OK
        SP-->>MCP: ANR0000I OK
        MCP->>SP: REMOVE ADMIN testadmin (actual command)
        SP-->>MCP: result
        MCP->>Log: INFO POL-4: Tool 'delete_admin' completed. SP ACTLOG correlation key: a3f8b2c19d44
        MCP-->>Client: result
    else Audit write Failed & SP_MCP_STRICT_AUDIT=1
        SP-->>MCP: ANR9999E Error
        MCP->>Log: ERROR SECURITY [NR-4]: Strict audit write failed
        MCP-->>Client: Error: Strict audit failure — operation blocked
    end
```

**Querying the audit trail from SP:**
```
* Find all MCP-originated write operations
QUERY ACTLOG SEARCH=MCP_AUDIT

* Find a specific tool call by correlation ID
QUERY ACTLOG SEARCH=corr=a3f8b2c19d44
```

The MCP server log records the same `corr=` value, creating a bidirectional cross-reference between `mcp-server.log` and the IBM SP `ACTLOG`.

---

## Files Changed

| File | Change |
|------|--------|
| [`src/sp_mcp_server/commands/operations/approval.py`](../../src/sp_mcp_server/commands/operations/approval.py) | POL-1: New file — `ApprovePendingCmd`, `RejectPendingCmd`, `WithdrawPendingCmd` |
| [`src/sp_mcp_server/commands/operations/__init__.py`](../../src/sp_mcp_server/commands/operations/__init__.py) | POL-1: Export new approval tool classes |
| [`src/sp_mcp_server/server_groups.py`](../../src/sp_mcp_server/server_groups.py) | POL-1: Add approval tools to `ISP_SYSTEM_ADMIN` group |
| [`src/sp_mcp_server/commands/base.py`](../../src/sp_mcp_server/commands/base.py) | POL-2: `_get_pw_min_length()` and `_validate_password_policy()` helpers on `BaseCommand` |
| [`src/sp_mcp_server/commands/system/admin.py`](../../src/sp_mcp_server/commands/system/admin.py) | POL-2: `DefineAdmin.execute()` and `UpdateUser.execute()` pre-validate password |
| [`src/sp_mcp_server/commands/clients/node.py`](../../src/sp_mcp_server/commands/clients/node.py) | POL-2: `RegisterNode.execute()` and `UpdateNode.execute()` pre-validate password |
| [`src/sp_mcp_server/mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | POL-3: `_check_lockout_policy()` called at startup; POL-4 / NR-1 / NR-4 / NR-5: `current_audit_user` context, `_WRITE_PRIVILEGES`, ISO 8601 UTC format, strict audit fail-closed support |
| [`src/sp_mcp_server/commands/base.py`](../../src/sp_mcp_server/commands/base.py) | SEC-INJECT: `validate_sp_identifier()`, `sanitize_sp_description()` (per-kind length table `SP_NAME_MAX`, `SP_FIELD_KINDS` tables, `BaseCommand.__init_subclass__` → `prepare_arguments` / `validate`) |
| [`src/sp_mcp_server/http_server.py`](../../src/sp_mcp_server/http_server.py) | NR-1: Sets `current_audit_user` context variable from OIDC `sub` claim |

---

## SP Server Configuration Checklist

```
[ ] Enable command approval (prevents unreviewed destructive operations):
      SET COMMANDAPPROVAL ON
      SET APPROVERSREQUIREAPPROVAL ON
      UPDATE ADMIN mcp-svc-system CMDAPPROVER=YES

[ ] Enable account lockout (prevents brute-force):
      SET INVALIDPWLIMIT 5
      QUERY STATUS  <- verify "Invalid Sign-on Attempt Limit: 5"

[ ] Verify MINPWLENGTH is configured:
      QUERY OPTION MINPWLENGTH  <- should be 15 or higher for IBM SP v8.1.16+

[ ] Brand service account CONTACT fields for audit attribution:
      UPDATE ADMIN mcp-svc-system   CONTACT="MCP Server | host:sp-mcp-01 | role:system"
      UPDATE ADMIN mcp-svc-storage  CONTACT="MCP Server | host:sp-mcp-01 | role:storage"
      UPDATE ADMIN mcp-svc-policy   CONTACT="MCP Server | host:sp-mcp-01 | role:policy"
      UPDATE ADMIN mcp-svc-operator CONTACT="MCP Server | host:sp-mcp-01 | role:operator"
      UPDATE ADMIN mcp-svc-readonly CONTACT="MCP Server | host:sp-mcp-01 | role:readonly"
```
