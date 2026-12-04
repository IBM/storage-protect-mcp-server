# IBM Storage Protect MCP Server — Gap Analysis

* **Revision**: 2026-12 (Post-Implementation & Extended Security Test Suite Alignment — 15 Test Modules, 431 Tests)
* **Cross-reference**: [`traceability-matrix.md`](traceability-matrix.md) · [`audit-report.md`](audit-report.md) · [`../analysis/code-recommendations.md`](../analysis/code-recommendations.md) · [`../analysis/verification-report.md`](../analysis/verification-report.md)
* **Source reference**: `src/sp_mcp_server/` · `tests/`

---

## 1. Executive Summary

This gap analysis tracks the end-to-end security posture of the IBM Storage Protect (SP) MCP Server across all architectural, design, implementation, and operational dimensions. Following the implementation of code recommendations C-1 through C-15 and gap remediations, all core security domains, post-implementation residual controls (RG-1 through RG-7), Non-Repudiation requirements (NR-1 through NR-5), Log Hardening & Host Defense controls (LH-1 through LH-6 / VUL0790697), Dynamic Authentication (DAUTH-1 through DAUTH-11), Live SSE Session Context Synchronization (OA-8 / VUL0790479), and Execution Guardrails (READONLY-1, TIMEOUT-1) are fully implemented and verified.

**Test Automation Baseline**: **431 tests collected across 15 test modules** (**431 passed**, 0 failed, 0 xfail), also from a clean environment built from `requirements.txt` (`mcp>=2.3.0,<2.4.0`, resolves to 2.3.0). Re-verified 2026-12-03.

### Summary Posture
* **Total Primary Requirements & Controls Analyzed**: 60 (rows of the traceability matrix §2)
* **Fully Implemented & Verified**: 55
* **Deployment Configuration Controls**: 5
* **Partially Implemented**: 0 (**CRED-2** / G-9 closed — `-ID`/`-PA=` replaced by `-CREDENTIALSFILE`; O-4b–O-4e confirmed against a real `dsmadmc`)
* **Active Engineering Gaps Tracked**: none. **G-2** is a documented policy decision (name length limits and character set; no code change). Resolved: **G-1**, **G-3**, **G-4**, **G-5**, **G-6**, **G-7**, **G-8**, **G-9**; **G-10** is an accepted limitation.

---

## 2. Active Security Posture & Gap Status by Domain

> Domain counts group related controls (including RG-1…RG-7) and differ from the 60 requirement rows of the traceability matrix §2 used in the summary above.

| Security Domain | Total Controls | Resolved / Closed | Open / Partial | Current Posture Status |
| :--- | :---: | :---: | :---: | :---: |
| **1. Network Security (NET)** | 4 | 4 | 0 | ✅ Fully Compliant (`SESSIONSECURITY=STRICT`, TLS 1.2/1.3, SSH Key Auth, NET-4 Loopback) |
| **2. Identity & Credentials (CRED)** | 6 | 6 | 0 | ✅ Fully Compliant (5-Tier Credentials, Per-Call `-CREDENTIALSFILE`, Stash Auth, POSIX 0600 `.env`) |
| **3. Access Management (ACC)** | 4 | 4 | 0 | ✅ Fully Compliant (Privilege Gate, Position-Independent Parser, Self-Narrowing Registry, Sudoers Execution) |
| **4. Policy Management & Injection (POL/SEC)** | 5 | 5 | 0 | ✅ Fully Compliant (Command Approval, `MINPWLENGTH` Check, ACTLOG Audit, Input Validation & Backstop) |
| **5. Secure Integrations (INT/OA-8)** | 6 | 6 | 0 | ✅ Fully Compliant (OIDC Auth, TLS, Secrets Indirection, Keyring, OA-8 Live SSE Sync / VUL0790479) |
| **6. Non-Repudiation & Forensics (NR)** | 5 | 5 | 0 | ✅ Fully Compliant (User Identity Binding, Tamper Resistance, Fail-Closed Audit, ISO 8601 UTC) |
| **Post-Implementation Residuals (RG)** | 7 | 7 | 0 | ✅ Fully Compliant (Production Guards, Atomic `.env` Checks, Silent Execution, Automated Tests) |
| **7. Dynamic Authentication (DAUTH)** | 13 | 13 | 0 | ✅ Fully Compliant (DAUTH-1..11, Stdio Multi-Turn, Wire-Level SSE Stream Ownership, Reference Dropping) |
| **8. Log Hardening & Host Defense (LH)** | 6 | 6 | 0 | ✅ Fully Compliant (Root INFO, Redaction Filter, 0600/0700 Modes, Per-UID `/tmp` / VUL0790697) |
| **9. Execution Guardrails (READONLY/TIMEOUT)** | 2 | 2 | 0 | ✅ Fully Compliant (Default-Deny `is_read_only`, Per-Class Timeouts & 3600s Ceiling) |
| **Total** | **58** | **58 Closed** | **0** | **✅ 58/58 Closed — All controls verified; CRED-2 closed (O-4b–O-4e confirmed)** |

---

## 3. Security Domains & Validated Controls Breakdown

### 3.1 Domain 1: Network Security (NET)
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - `_validate_session_security()` in [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) enforces `SESSIONSECURITY=STRICT` across all configured accounts at startup (**NET-1**, **NET-1b**).
  - Session security parsing is performed by `parse_session_security()` in [`privileges.py`](../../src/sp_mcp_server/privileges.py), supporting both labelled lines and value-based records (**NET-1a**).
  - Startup bypass flag (`SP_MCP_SKIP_SECURITY_CHECKS=1`) is strictly blocked in production environments (`SP_MCP_ENV=production` → `sys.exit(1)`) (**NET-1c**).
  - SSH Ed25519 public key authentication with `StrictHostKeyChecking=yes` replaces legacy password authentication (**NET-2**).
  - Client configuration template `config/dsm.sys.template` mandates `SSLREQUIRED Yes` and `SSL Yes` (**NET-3**).
  - Plaintext HTTP loopback isolation (**NET-4**) strictly binds to loopback (`127.0.0.1`, `::1`, `localhost`) and rejects non-loopback interfaces when TLS is disabled.

### 3.2 Domain 2: Identity & Credentials Management (CRED)
- **Status**: 0 Open Gaps (**CRED-2** / G-9 closed).
- **Implemented Controls**:
  - Five isolated privilege-tiered service accounts supported (`system`, `policy`, `storage`, `operator`, `any`) via [`config.ServerConfig`](../../src/sp_mcp_server/config.py). `credential_for()` selects the narrowest satisfying configured account according to orthogonal tiers where `system` satisfies all (**CRED-1**).
  - Idempotent provisioning script ([`scripts/provision-sp-service-accounts.sh`](../../scripts/provision-sp-service-accounts.sh)) registers all five tiered accounts on the SP server with `SESSIONSECURITY=STRICT` and `MFAREQUIRED=NO` (**CRED-5**).
  - Encrypted password stash mode (`SP_MCP_USE_PASSWORD_STASH=1`) is an optional alternative that passes only the non-secret `-ID=` for **service-account** execution (**CRED-2**). The designed default is a per-call `-CREDENTIALSFILE` (see below).
  - POSIX file permission verification (`secure_startup()`) strictly rejects world- or group-readable `.env` files and symlinks owned by other UIDs across all 26 server entry points (**CRED-3**, **CRED-3a**, **CRED-3b**).
  - Keyring-first resolution (`_get_password()`) resolves service account passwords from OS keyring prior to environment variables (**INT-4**).
- **Resolved Gap**:
  - **CRED-2 / G-9**: Delegated dynamic-mode passwords cannot use the client stash, so every credential goes to `dsmadmc` through a per-call `0600` `-CREDENTIALSFILE` (secret-bearing commands via a `MACRO` file) ([`security-identity-credentials.md`](../design/security-identity-credentials.md#credential-delivery-to-dsmadmc-cred-2)); `-ID`/`-PA=` is gone and `test_delegated_password_absent_from_argv` passes. Real-`dsmadmc` behaviour is confirmed (O-4b–O-4e, [details](../design/security-identity-credentials.md#confirmed-dsmadmc-behaviour-o-4be)): `-CREDENTIALSFILE` combines with `-SE=` and `PASSWORDACCESS GENERATE`; `dsmadmc` only reads the file (no rewrite, no permission or ownership change), so create / write / delete-in-`finally` needs no locking; an unreadable, malformed or rejected file yields standard batch authentication errors (the wrapper fails closed, never falling back to `-PA=`); with `-DATAONLY=YES`, `macro <file>` suppresses `ANS8000I`/`ANS8001I`/`ANS8002I`, still prints `ANR…` messages and propagates the failing command's return code to the exit status. The wrapper behaviour is pinned by `TestDsmadmcConfirmedBehaviour` (13 tests) using a fake `dsmadmc`. MFA-enabled humans cannot be delegated (IBM: credentials file is not usable with MFA IDs).

### 3.3 Domain 3: Access Management (ACC)
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - Every tool command derives from `BaseCommand`, `BaseOfflineCommand`, or `BaseServermonCommand`, declaring an explicit `required_privilege` (**ACC-1**, **ACC-3**).
  - Position-independent privilege parsing via `src/sp_mcp_server/privileges.py` (`parse_sp_privileges`, `parse_admins_select`, `discover_privileges`) replaces fragile positional CSV parsing. Tool registration dynamically gates tools against SP administrator authority (**ACC-2**).
  - Controlled offline privilege escalation uses `sudo -u <instance_user> -- <binary>` under `/etc/sudoers.d/sp-mcp-server` allowlists (**ACC-4**, **ACC-4a**).

### 3.4 Domain 4: Policy Management & Input Validation (POL / SEC-INJECT)
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - Command approval lifecycle tools (`ApprovePendingCmd`, `RejectPendingCmd`, `WithdrawPendingCmd`) implement two-person integrity for destructive operations (**POL-1**).
  - Password pre-validation (`_validate_password_policy`) queries `QUERY OPTION MINPWLENGTH` before issuing user or node registration commands (**POL-2**).
  - Startup lockout check (`_check_lockout_policy`) verifies `INVALIDPWLIMIT > 0` on the Storage Protect server (**POL-3**).
  - Audit trail correlation emits `DEFINE SCRATCHPADENTRY MCP_AUDIT` before write operations; failures trigger `SECURITY [POL-4 / RG-4]` error alerts (**POL-4**, **POL-4a**).
  - **SEC-INJECT Defense-in-Depth**:
    - JSON Schema enforcement via `validated_schema()` advertising per-kind regex patterns and enums.
    - Automatic subclass wrapping via `BaseCommand.__init_subclass__` running `prepare_arguments` and `validate` before any command execution.
    - Strict identifier validation (`validate_sp_identifier`, `SP_FIELD_KINDS`, `SP_NAME_MAX`) rejecting semicolons, newlines, quotes, spaces, control characters, and leading dashes.
    - Sanitization of free-text description fields.
    - CLI wrapper execution backstop in `cli_wrapper.py` rejecting control characters, newlines, null bytes, and leading dashes without invoking subprocesses.

### 3.5 Domain 5: Secure Integrations & Secrets (INT / OA-8)
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - `OIDCBearerMiddleware` validates OAuth 2.1 / OIDC JWT tokens using cached `PyJWKClient` and non-blocking `asyncio.to_thread` lookup; maps token scopes (`mcp:*`, list/`scp` claims) to set-valued SP privilege classes on HTTP transport (**INT-2**, **INT-2a**).
  - Application-layer TLS verification enforces `SP_TLS_CERT` and `SP_TLS_KEY` presence before binding HTTP SSE endpoints (**INT-2b**).
  - Cloud storage connections (`commands/system/conn.py`) resolve access keys via secrets indirection (`keyring:`, `env:`), executing silently without exposing credentials in logs (**INT-3**, **INT-3a**).
  - Keyring-first password resolution (`_get_password`) tested and verified in `tests/test_config.py` (**INT-4**).
  - **OA-8 (Per-Message SSE Privilege & Expiration Enforcement / VUL0790479)**: Bridges AnyIO memory stream context disconnect via `SSESessionContext` registry; synchronizes incoming POST token scope and expiry; enforces call-time token expiration (`AUTHENTICATION_REQUIRED`) and privilege satisfaction (`AUTHORIZATION_DENIED`) in `mcp_factory.py`.

### 3.6 Domain 6: Non-Repudiation & Forensic Auditability (NR)
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - `current_audit_user` ContextVar captures authenticated OIDC subject (`sub`) or `SP_MCP_USER` in [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) and [`http_server.py`](../../src/sp_mcp_server/http_server.py) (**NR-1**).
  - Activity Log scratchpad entry embeds full identity: `DEFINE SCRATCHPADENTRY MCP_AUDIT <tool> <corr> LINE=1 DATA="MCP_AUDIT user=<id> tool=<name> priv=<priv> corr=<uuid>"` (**NR-1**).
  - Strict audit fail-closed mode (`SP_MCP_STRICT_AUDIT=1`) aborts administrative write operations if ACTLOG audit recording fails (**NR-4**).
  - Standardized ISO 8601 UTC timestamp format (`%Y-%m-%dT%H:%M:%SZ`) configured across all logging handlers via `time.gmtime` (**NR-5**).
  - Storage Protect host hardening runbooks define tamper-resistant log attributes (`chattr +a`), restricted directories (`0700`), and 90-day retention (`SET SCRATCHPADRETENTION 90`, `SET ACTLOGRETENTION 90`) (**NR-2**, **NR-3**).

### 3.7 Domain 7: Dynamic & Delegated Authentication (DAUTH)
- **Status**: 0 Open Gaps.
- **Implemented Controls** (DAUTH-1 through DAUTH-11):
  - `SP_MCP_AUTH_MODE=dynamic` triggers a structured `AUTHENTICATION_REQUIRED` challenge for unauthenticated tool calls (**DAUTH-1**).
  - `AuthenticateSession` in [`commands/system/auth.py`](../../src/sp_mcp_server/commands/system/auth.py) verifies credentials via zero-trace `execute_silent()`, validates username against injection, and mints a bounded `SessionLease` (**DAUTH-2**).
  - Authentication failures return structured errors, suppress SP error output and password reflections, and enforce bounded rate-limiting (5 failures/60s per user+conn, 20/60s per conn, table bounded at 1024) (**DAUTH-2a**).
  - `SessionManager` enforces sliding inactivity TTL (default 900s) and absolute `MAX_SESSION_TTL_SECONDS` (3600s) evaluated using `time.monotonic()`; invalid env vars fall back safely (**DAUTH-3**, **DAUTH-6**).
  - Tool invocation gates session privilege with `AUTHORIZATION_DENIED` before execution (**DAUTH-4**).
  - Delegated credentials applied via `current_execution_credentials` ContextVar and passed via `execute_silent()`; reset to `None` in `finally` blocks and on validation errors (**DAUTH-5**, **DAUTH-5a**, **DAUTH-5b**).
  - `_check_session_target_server()` enforces `target_server` binding at invocation time (**DAUTH-7**).
  - `SessionLease.password` reference is dropped (`None`) on all removal paths (revoke, expiry, cleanup, clear) (**DAUTH-8**).
  - `LogoutSession` tool explicitly revokes leases and clears audit context (**DAUTH-9**).
  - **DAUTH-10**: Binds `SessionLease` to caller OIDC subject and transport connection ID. In single-tenant stdio mode, binds `connection_id="stdio"` with multi-turn fallback resolution and reverse-chronological search.
  - **DAUTH-11 (Wire-Level SSE Stream Ownership Binding)**: Stream ownership is captured from the wire-level `endpoint` event via wrapped ASGI `send` in `http_server.py`. Ingress guard `guarded_post_messages` enforces fail-closed rejection with `HTTP 403 Forbidden` (`code: -32001`) for unassigned or cross-user POST requests, registers once, and populates SDK `AuthenticatedUser`.

### 3.8 Domain 8: Log Hardening & Host Defense (LH / VUL0790697)
- **Status**: 0 Open Gaps.
- **Implemented Controls** (LH-1 through LH-6):
  - Root logger defaults to `INFO`; SDK loggers (`mcp`, `httpx`, `httpcore`, `starlette`) pinned to `WARNING`; lazy logging setup invoked after `secure_startup()` across all 26 entry points (**LH-1**).
  - Defensive regex filter (`_RedactingFilter`) scrubs credential key-value pairs and bearer tokens from all log output (**LH-2**).
  - Log files forced to `0600` and directories to `0700` with automatic startup permission tightening (**LH-3**).
  - `/tmp` fallback strictly isolated to per-UID verified directory (`<tmpdir>/ibm-sp-mcp-server-<uid>`), rejecting planted symlinks (**LH-4**).
  - Offline and diagnostic commands redact argument values from operational logs (**LH-5**).
  - Startup discovery and security warnings issued if legacy unredacted log artifacts exist (**LH-6**).

### 3.9 Domain 9: Execution Guardrails (READONLY / TIMEOUT)
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - **READONLY-1**: Default-deny read-only tool classification (`is_read_only = False` on base classes; every concrete command explicitly declares its status; factory defaults unknown tool types to destructive). Verified by 11 regression tests.
  - **TIMEOUT-1**: Configurable CLI execution timeouts with hard ceiling (`SP_MCP_MAX_TIMEOUT`, default 3600s); per-class overrides (`DefineVolume(wait=YES)` uses 600s); informative timeout error messages citing SP `QUERY PROCESS` / `QUERY SESSION`. Verified by 11 regression tests.

---

## 4. Detailed Open Technical Gaps & Inconsistencies

The following table details the active engineering gaps, residual risks, and inconsistencies identified across the repository:

| Gap ID | Title | Priority | Type | Resolution Status | Description & Current Behavior | Recommended Remediation / Resolution Details |
|:---|:---|:---:|:---:|:---:|:---|:---|
| **G-1** | Discovery Loop Credential Awareness | P1 | Source | ✅ **Resolved** | In [`src/sp_mcp_server/mcp_factory.py:571`](../../src/sp_mcp_server/mcp_factory.py:571), `discover_privileges` executes each account query using its own configured credential tier (`lambda cmd, t=tier: admc_cli.execute(cmd, privilege=t)`). In [`mcp_factory.py:621`](../../src/sp_mcp_server/mcp_factory.py:621), the registration gate skips tools when `config.credential_for(tool_priv)` returns `None`. | Resolved in `mcp_factory.py` and validated by 3 automated unit tests in [`tests/test_cli_credentials.py::TestDiscoveryCredentialAwareness`](../../tests/test_cli_credentials.py). |
| **G-2** | Unconfirmed Name Length Limits | P2 | Source / Decision | 📋 **Documented Policy** | [`base.py:12`](../../src/sp_mcp_server/commands/base.py:12) enforces per-kind maximum lengths (`SP_NAME_MAX`) and strict character sets (`+`, `&`) that have not been confirmed on a live SP release. A release that permits longer names (e.g. 31-char stgpools) would have valid commands rejected. | Decision recorded: the limits are **policy** (strict by design), stated in [`docs/design/security-policy.md`](../design/security-policy.md) with instructions to change `SP_NAME_MAX` and the table together if a live release requires it. Re-open only if a live server contradicts a limit. |
| **G-3** | Numeric Argument Range Validation | P3 | Source | ✅ **Resolved** | `BaseCommand.validate()` ([`base.py:239`](../../src/sp_mcp_server/commands/base.py:239)) now has a numeric branch: for any argument declared `integer`/`number` it rejects strings, booleans, lists and non-integral floats, and enforces declared `minimum`/`maximum`. Previously 26 numeric arguments (e.g. `"5 WAIT=YES"`) relied on SDK schema validation only. | Validated by `TestInjectionValidation::test_numeric_argument_rejects_string_payload`, `test_numeric_argument_accepts_numbers` and `test_numeric_argument_honours_minimum_and_maximum` in [`tests/test_sec_command_contracts.py`](../../tests/test_sec_command_contracts.py). |
| **G-4** | `_build_command` Documentation Drift | P2 | Documentation | ✅ **Resolved** | Design documents specified a `_build_command` template builder. The source implements automatic subclass wrapping via `BaseCommand.__init_subclass__` (`base.py:206`) with `prepare_arguments` and `validate`. | [`security-policy.md`](../design/security-policy.md), [`impl-security-policy.md`](../implement/impl-security-policy.md) and the traceability documents now describe the `__init_subclass__` architecture; no `_build_command` reference remains. SEC-INJECT status in both documents is *Implemented & Tested*. |
| **G-5** | Rate-Limit & Memory Zeroing Wording | P2 | Documentation | ✅ **Resolved** | Design documents said "5 attempts per 5 minutes per connection/IP" and "zeroes the credential". Source: 5 failures / 60 s per (connection, username), 20 / 60 s per connection, 1024-key table ([`auth.py:28-36`](../../src/sp_mcp_server/commands/system/auth.py:28)); credential reference dropped (`password = None`), best-effort. | [`security-dynamic-authn.md`](../design/security-dynamic-authn.md) §5.2 states the implemented constants and that `SET INVALIDPWLIMIT` is the server-side control; [`module-system.md`](../architecture/module-system.md), [`architecture.md`](../architecture/architecture.md) and [`impl-security-dynamic-authn.md`](../implement/impl-security-dynamic-authn.md) use "reference dropped (best-effort)". AUD-08 ids and test names (`test_password_zeroed_on_*`) are unchanged. |
| **G-6** | MCP SDK Dependency Pin | P1 | Build / Config | ✅ **Resolved** | [`pyproject.toml:35`](../../pyproject.toml:35) and [`requirements.txt:13`](../../requirements.txt:13) pin `mcp>=2.3.0,<2.4.0`, as required. The source was written for the 1.x decorator API (`@server.list_tools()` / `@server.call_tool()`), which `mcp` 2.x removed (51 tests failed with `AttributeError: 'Server' object has no attribute 'list_tools'`). | **Ported to 2.x.** [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) now builds `Server(name, on_list_tools=…, on_call_tool=…)`; handlers take `(ctx, params)` and return `ListToolsResult` / `CallToolResult`; `Tool(input_schema=…)`; any exception becomes an `isError` result (1.x behaviour). `mcp` 2.x no longer validates arguments against the advertised schema, so the factory runs `jsonschema.validate` before authentication, auditing or `execute()` (`jsonschema>=4.20.0` is now a declared dependency; `TestSchemaGateMcp2`). Tests use `call_tool_handler()` / `list_tools_handler()` from `tests/fixtures.py` instead of the removed `server.request_handlers[...]`. Verified in a clean venv: `mcp` 2.3.0, **431 passed**, with `-W error::DeprecationWarning`; an end-to-end SSE session with the 2.x client (initialize, `tools/list`, `tools/call`, `mcp:read` token denied `delete_node`, `mcp:system` allowed) confirms `AuthenticatedUser`, `AccessToken.subject/claims` and the endpoint-event binding on 2.x. `TestResolvedControls::test_mcp_dependency_is_pinned` asserts the pin. |
| **G-7** | Direct CLI Execute Timeout Parameter | P3 | Source | ✅ **Resolved** | `_get_pw_min_length` ([`base.py:403`](../../src/sp_mcp_server/commands/base.py:403)) and the two `authenticate_session` verification calls ([`auth.py:157,191`](../../src/sp_mcp_server/commands/system/auth.py:157)) called the wrapper without `timeout=` (falling back to `DEFAULT_CLI_TIMEOUT`, 30 s). | All now pass `timeout=self.timeout_seconds`. Enforced by `TestDirectCliCallsPassTimeout::test_direct_cli_execute_calls_pass_timeout` in [`tests/test_cli_credentials.py`](../../tests/test_cli_credentials.py), an AST check over `commands/**` for every `cli.execute` / `cli.execute_silent` call. |
| **G-8** | Untracked Allure Artifacts & Documentation | P3 | Repo Hygiene | ✅ **Resolved** | `allure-results/` and `allure-report/` were not ignored and the allure command was undocumented. | Both directories added to [`.gitignore`](../../.gitignore); [`README.md`](../../README.md) "Running the Tests" documents `pytest` and `pytest --alluredir=allure-results --clean-alluredir`. `addopts` is `-v`, so plain `pytest` needs no plugin. |
| **G-9 / CRED-2** | Delegated Password Argv Exposure | P2 | Subprocess Security | ✅ **Resolved** | Delegated passwords used to reach `dsmadmc` via `-PA=`. Replaced by a per-call `-CREDENTIALSFILE` (mode `0600`, private dir `SP_MCP_CRED_DIR`) and a `MACRO` file for secret-bearing commands; `-ID`/`-PA=` and the interim switches are removed; `xfail` removed. Stash is not usable for dynamic leases. `-CREDENTIALSFILE` cannot be used with MFA administrators (IBM). O-4b–O-4e confirmed against a real `dsmadmc`: combines with `-SE=` and `PASSWORDACCESS GENERATE`; file is only read; bad files give standard batch auth errors; `-DATAONLY=YES` macro runs hide the `ANS800x` echo/summary, keep `ANR…` messages and propagate the exit status. | None. Optional re-verification procedure is in the design document. |
| **G-10** | Unclosed Stream on Refusal Path | P3 | Accepted Limitation | 🛡️ **Accepted Limitation** | When the SSE `endpoint` event is never emitted, the connection handler cancels the task group without calling the SDK's internal `aclose()`, generating a harmless `ResourceWarning` in test logs. | Accepted limitation; documented in [`docs/design/security-dynamic-authn.md`](../design/security-dynamic-authn.md); no action required unless an upstream SDK release alters stream handling. |

---

## 5. Residual & Non-Repudiation Gap Verification Summary

| Item | Control Focus | Source Implementation | Test Validation | Current Status |
| :--- | :--- | :--- | :--- | :--- |
| **RG-1** | Production startup guard | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_startup.py::TestProductionGuard` | ✅ Validated |
| **RG-2** | Atomic `.env` permission check | [`config.py`](../../src/sp_mcp_server/config.py) | `test_sec_startup.py::TestEnvFilePermissions`, `TestSecureStartup` | ✅ Validated |
| **RG-3** | Silent execution for password tools | [`commands/base.py`](../../src/sp_mcp_server/commands/base.py) | `test_sec_password_commands.py::TestPasswordCommandsSilentExecution` | ✅ Validated |
| **RG-4** | SIEM-alertable audit write logging | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_audit_trail.py::TestAuditTrail` | ✅ Validated |
| **RG-5** | Application-layer HTTP TLS gate | [`main.py`](../../src/sp_mcp_server/main.py) | `test_sec_audit_trail.py::TestHttpTransportTLS` | ✅ Validated |
| **RG-6** | Automated regression test coverage | Modular test suite | 431 total tests across 15 test modules | ✅ Validated |
| **RG-7** | Node group member tools confirmation | [`commands/clients/groups.py`](../../src/sp_mcp_server/commands/clients/groups.py) | Source verified | ✅ Validated |
| **NR-1** | User identity binding in SP ACTLOG | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py)<br>[`http_server.py`](../../src/sp_mcp_server/http_server.py) | `test_sec_audit_trail.py::TestAuditTrail::test_scratchpad_entry_called_before_write` | ✅ Validated |
| **NR-2** | Local log tamper resistance | Host runbooks & SIEM forwarding | Deployment & OS permissions | 📋 Hardened |
| **NR-3** | Selective read auditability | Architecture design & `query_activity_log` | `test_commands.py::test_query_activity_log_*` | ✅ Validated |
| **NR-4** | Strict audit fail-closed enforcement | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_audit_trail.py::TestAuditTrail::test_strict_audit_fail_closed_aborts_execution` | ✅ Validated |
| **NR-5** | Standardized ISO 8601 UTC timestamps | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_log_hardening.py` | ✅ Validated |
| **DAUTH-1..6** | Dynamic authentication (challenge, auth, TTL, privilege, delegation) | [`session.py`](../../src/sp_mcp_server/session.py) · [`auth.py`](../../src/sp_mcp_server/commands/system/auth.py) · [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_dynamic_auth.py`<br>`test_sec_command_contracts.py` | ✅ Validated |
| **DAUTH-7** | `target_server` binding via `_check_session_target_server()` | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_session_lifecycle.py::TestTargetServerBinding` | ✅ Validated |
| **DAUTH-8** | `SessionLease.password` reference dropped on all removal paths | [`session.py`](../../src/sp_mcp_server/session.py) | `test_sec_session_lifecycle.py::TestSessionCredentialLifecycle` | ✅ Validated |
| **DAUTH-9** | `logout_session` explicit revocation tool | [`commands/system/auth.py`](../../src/sp_mcp_server/commands/system/auth.py) | `test_sec_session_lifecycle.py::TestSessionCredentialLifecycle` | ✅ Validated |
| **DAUTH-10** | Stdio session persistence & multi-client isolation | [`session.py`](../../src/sp_mcp_server/session.py) · [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_dynamic_auth.py::TestMultiClientDynamicAuthIsolation` | ✅ Validated |
| **DAUTH-11** | Wire-level SSE stream principal invariant enforcement | [`http_server.py`](../../src/sp_mcp_server/http_server.py) | `test_sec_sse_binding.py` (25 tests) | ✅ Validated |
| **OA-8** | Live SSE session context synchronization & token lifetime bounding (VUL0790479) | [`http_server.py`](../../src/sp_mcp_server/http_server.py) · [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_oauth2.py` (7 tests) | ✅ Validated |
| **CRED-5** | Tiered service account provisioning script | [`scripts/provision-sp-service-accounts.sh`](../../scripts/provision-sp-service-accounts.sh) | Script present; deployment execution | ✅ Validated |

---

## 6. Ongoing Operational Recommendations

To maintain the established security baseline, operators and administrators should:
1. Run `bash scripts/provision-sp-service-accounts.sh` once per IBM SP server to register tiered service accounts with `SESSIONSECURITY=STRICT` and `MFAREQUIRED=NO` (idempotent).
2. Configure `PASSWORDACCESS GENERATE` in `dsm.sys` (template: `config/dsm.sys.template`) and initialize credentials via interactive `dsmadmc` once per account.
3. Configure `SET COMMANDAPPROVAL ON` and `SET APPROVERSREQUIREAPPROVAL ON` on the Storage Protect server for destructive command protection.
4. Set server-wide account lockout thresholds (`SET INVALIDPWLIMIT 5`) and password minimum length (`SET MINPWLENGTH 15`).
5. Run the automated test suite (`pytest tests/`) before and after any deployment updates to ensure all 431 test contracts pass.
