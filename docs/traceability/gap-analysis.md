# IBM Storage Protect MCP Server — Gap Analysis

* **Revision**: 2026-11 (Post-Audit Remediation Aligned — Complete Closure of All Security Domains, Log Hardening, Modular Test Suites)
* **Cross-reference**: [`docs/traceability/traceability-matrix.md`](traceability-matrix.md) · [`docs/analysis/security-design-analysis.md`](../analysis/security-design-analysis.md) · [`docs/traceability/audit-report.md`](audit-report.md)
* **Source reference**: `src/sp_mcp_server/` · `tests/`

---

## 1. Executive Summary

All audit findings have been remediated. All historical security gaps, 7 post-implementation residual gaps (RG-1 through RG-7), 5 Non-Repudiation gaps (NR-1 through NR-5), all Dynamic Authentication (DAUTH-1 through DAUTH-11) items, and all 6 Log Hardening & Host Defense controls (LH-1 through LH-6 / VUL0790697) are now closed and independently verified.

Post-remediation additions: CRED-5 (idempotent SP service account provisioning script — AUD-07), DAUTH-8 (credential lifecycle zeroing on all removal paths — AUD-08), and DAUTH-9 (`logout_session` explicit revocation tool — AUD-08). DAUTH-7 (target-server binding) is fully implemented via `_check_session_target_server()` in `mcp_factory.py` and covered by 6 regression tests. DAUTH-10 (stdio session persistence & multi-client isolation) and DAUTH-11 (SSE stream ownership enforcement) are fully implemented and verified. Control OA-8 (per-message SSE privilege & expiration enforcement / VUL0790479) addresses the asynchronous AnyIO context disconnect, bridging live POST claims to MCP worker tasks. In addition, unit tests for INT-3 (secrets indirection) and INT-4 (keyring-first resolution) have been added and verified.

**Test suite total: 152 tests collected across 11 test modules** (136 passed on Windows / 16 platform-constrained skips; 152 passed on Linux; 0 failures).

---

## 2. Active Security Posture & Gap Status by Domain

| Security Domain | Requirements | Resolved / Closed | Open Gaps | Current Posture Status |
| :--- | :---: | :---: | :---: | :---: |
| **1. Network Security** | 4 | 4 | **0** | ✅ Fully Compliant (`SESSIONSECURITY=STRICT`, TLS 1.2/1.3, SSH Key Auth, NET-4 Loopback) |
| **2. Identity & Credentials** | 6 | 6 | **0** | ✅ Fully Compliant (5-Tier Credentials, Stash Auth, POSIX 0600 `.env` Check, Provisioning Script) |
| **3. Access Management** | 4 | 4 | **0** | ✅ Fully Compliant (Privilege Gate, Self-Narrowing Registry, Sudoers Execution) |
| **4. Policy Management** | 4 | 4 | **0** | ✅ Fully Compliant (Command Approval, `MINPWLENGTH` Check, ACTLOG Audit Attribution) |
| **5. Secure Integrations** | 6 | 6 | **0** | ✅ Fully Compliant (OIDC Auth, TLS, Secrets Indirection, Keyring, OA-8 Live SSE Sync / VUL0790479) |
| **6. Non-Repudiation & Forensics** | 5 | 5 | **0** | ✅ Fully Compliant (User Identity Binding, Fail-Closed Audit, ISO 8601 UTC) |
| **Post-Implementation Residuals (RG)** | 7 | 7 | **0** | ✅ Fully Compliant (Production Guards, Silent Execution, Automated Tests) |
| **7. Dynamic Authentication (DAUTH)** | 13 | 13 | **0** | ✅ Fully Compliant (DAUTH-1..11, Stdio Fallback, SSE Stream Ownership, Zeroing) |
| **8. Log Hardening & Host Defense (LH)**| 6 | 6 | **0** | ✅ Fully Compliant (Root INFO, Redaction Filter, 0600/0700 Modes, Per-UID /tmp / VUL0790697) |
| **Total** | **55** | **55** | **0** | **✅ 55/55 Closed — All Gaps Remediated & Fully Verified** |

---

## 3. Security Domains & Validated Controls

### 3.1 Domain 1: Network Security
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - `_validate_session_security()` in [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) enforces `SESSIONSECURITY=STRICT` across all configured accounts at startup.
  - Startup bypass flag (`SP_MCP_SKIP_SECURITY_CHECKS=1`) is strictly blocked in production environments (`SP_MCP_ENV=production` → `sys.exit(1)`).
  - SSH Ed25519 public key authentication with `StrictHostKeyChecking=yes` replaces legacy `sshpass`.
  - Client configuration template `config/dsm.sys.template` mandates `SSLREQUIRED Yes` and `SSL Yes`.
  - Plaintext HTTP loopback isolation (NET-4) binds strictly to loopback when TLS is disabled.

### 3.2 Domain 2: Identity & Credentials Management
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - Five isolated privilege-tiered service accounts supported (`system`, `policy`, `storage`, `operator`, `readonly`) via [`config.ServerConfig`](../../src/sp_mcp_server/config.py).
  - Idempotent provisioning script ([`scripts/provision-sp-service-accounts.sh`](../../scripts/provision-sp-service-accounts.sh)) registers all five tiered accounts on the SP server with `SESSIONSECURITY=STRICT` and `MFAREQUIRED=NO` (CRED-5 / AUD-07).
  - Encrypted password stash mode (`SP_MCP_USE_PASSWORD_STASH=1`) eliminates plaintext `-PA=` arguments from process execution.
  - POSIX file permission verification (`secure_startup()`) strictly rejects world- or group-readable `.env` files across all 26 server entry points.
  - Keyring-first resolution (`_get_password()`) resolves service account passwords from OS keyring prior to environment variables.

### 3.3 Domain 3: Access Management
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - Every tool command derives from `BaseCommand`, `BaseOfflineCommand`, or `BaseServermonCommand`, declaring an explicit `required_privilege`.
  - Self-narrowing tool registration (`_PRIVILEGE_SATISFIES`) dynamically queries the connected administrator's SP authority and registers only authorized tools.
  - Controlled offline privilege escalation uses `sudo -u <instance_user> -- <binary>` under `/etc/sudoers.d/sp-mcp-server` allowlists.

### 3.4 Domain 4: Policy Management
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - Command approval lifecycle tools (`ApprovePendingCmd`, `RejectPendingCmd`, `WithdrawPendingCmd`) implement two-person integrity for destructive operations.
  - Password pre-validation (`_validate_password_policy`) queries `QUERY OPTION MINPWLENGTH` before issuing user or node registration commands.
  - Startup lockout check (`_check_lockout_policy`) verifies `INVALIDPWLIMIT > 0` on the Storage Protect server.
  - Audit trail correlation emits `DEFINE SCRATCHPADENTRY MCP_AUDIT` before write operations; failures trigger `SECURITY [POL-4 / RG-4]` error alerts.

### 3.5 Domain 5: Secure Integrations
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - `OIDCBearerMiddleware` validates OAuth 2.1 / OIDC JWT tokens and maps token scopes (`mcp:*`) to SP privilege classes on HTTP transport.
  - Application-layer TLS verification enforces `SP_TLS_CERT` and `SP_TLS_KEY` presence before binding HTTP SSE endpoints.
  - Cloud storage connections (`commands/system/conn.py`) resolve access keys via secrets indirection (`keyring:`, `env:`), executing silently without exposing credentials in logs (tested in `tests/test_commands.py`).
  - Keyring-first password resolution (`_get_password`) tested and verified in `tests/test_config.py`.
  - **OA-8 (Per-Message SSE Privilege & Expiration Enforcement / VUL0790479)**: Bridges the AnyIO memory stream context disconnect via `SSESessionContext` registry; populates ASGI `scope['user']`; synchronizes incoming POST token scope and expiry; enforces call-time token expiration (`AUTHENTICATION_REQUIRED`) and privilege satisfaction (`AUTHORIZATION_DENIED`) in `mcp_factory.py`.

### 3.6 Domain 6: Non-Repudiation & Forensic Auditability
- **Status**: 0 Open Gaps.
- **Implemented Controls**:
  - `current_audit_user` ContextVar captures authenticated OIDC subject (`sub`) or `SP_MCP_USER` in [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) and [`http_server.py`](../../src/sp_mcp_server/http_server.py) (**NR-1**).
  - Activity Log scratchpad entry embeds full identity: `DEFINE SCRATCHPADENTRY MCP_AUDIT DESCRIPTION="MCP_AUDIT user=<id> tool=<name> priv=<priv> corr=<uuid>"` (**NR-1**).
  - Strict audit fail-closed mode (`SP_MCP_STRICT_AUDIT=1`) aborts administrative write operations if ACTLOG audit recording fails (**NR-4**).
  - Standardized ISO 8601 UTC timestamp format (`%Y-%m-%dT%H:%M:%SZ`) configured across all logging handlers via `time.gmtime` (**NR-5**).
  - Storage Protect host hardening runbooks define tamper-resistant log attributes (`chattr +a`), restricted directories (`0700`), and 90-day retention (`SET SCRATCHPADRETENTION 90`, `SET ACTLOGRETENTION 90`) (**NR-2**, **NR-3**).

### 3.7 Domain 7: Dynamic & Delegated Authentication (DAUTH)
- **Status**: 0 Open Gaps.
- **Implemented Controls** (DAUTH-1 through DAUTH-11):
  - `SP_MCP_AUTH_MODE=dynamic` triggers a structured `AUTHENTICATION_REQUIRED` challenge for unauthenticated tool calls in [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) (**DAUTH-1**).
  - `AuthenticateSession.execute()` in [`commands/system/auth.py`](../../src/sp_mcp_server/commands/system/auth.py) verifies credentials via zero-trace `execute_silent()`, parses SP authority, and mints a bounded `SessionLease` (**DAUTH-2**).
  - `SessionManager` enforces sliding inactivity TTL and absolute `MAX_SESSION_TTL_SECONDS`; all operations synchronized via `RLock` (**DAUTH-3**, **DAUTH-6**).
  - Session privilege is enforced at tool invocation; insufficient privilege yields `AUTHORIZATION_DENIED` before command execution (**DAUTH-4**).
  - Delegated session credentials (`username`, `password`) are applied through `current_execution_credentials` context variable; cleared in the `finally` block after each tool call (**DAUTH-5**, **DAUTH-5b**).
  - Dedicated subprocess assertions confirm that `-ID=` and `-PA=` arguments are passed when `current_execution_credentials` is set (**DAUTH-5a**).
  - `_check_session_target_server()` enforces `SessionLease.target_server` binding; sessions authenticated against one server stanza are rejected with `AUTHORIZATION_DENIED` if reused against a different one (**DAUTH-7**). Single-server deployments skip the check.
  - `SessionLease.password` is dereferenced and set to `None` on every removal path — `revoke_session()`, expiry in `get_session()`, bulk `cleanup_expired()`, and `clear()` at shutdown (**DAUTH-8** / AUD-08). Sliding inactivity TTL is evaluated using `time.monotonic()`.
  - `LogoutSession` tool (`logout_session`, `required_privilege: any`) allows users to explicitly revoke their session, zeroing the in-memory credential and clearing audit context variables (**DAUTH-9** / AUD-08).
  - **DAUTH-10 (Multi-Client Transport Isolation & Stdio Session Persistence)**: Binds `SessionLease` to caller OIDC subject and transport connection ID. In single-tenant stdio mode, binds `connection_id="stdio"`, enabling turn-to-turn session lookup via fallback resolution in `mcp_factory.py` and reverse-chronological search in `SessionManager`. Resets execution context with `current_execution_credentials.set(None)`.
  - **DAUTH-11 (SSE Stream Principal Invariant Enforcement)**: Enforces stream ownership via `guarded_post_messages` middleware; rejects HTTP POSTs to `/mcp/messages?session_id=<UUID>` where caller OIDC `sub` does not match the registered stream owner in `StreamOwnershipRegistry` with HTTP 403 Forbidden. Enforces strict fail-closed rejection when `session_id` is missing or unassigned, and refuses overwriting established stream ownership.
  - **CRED-1 / ACC-2 Alignment**: `config.credential_for` searches upwards from requested tier to `system` (narrowest satisfying credential). `parse_sp_privileges` handles both comma-delimited CSV and verbose formats. In dynamic mode, tool registration bypasses startup filtering so all tools are available to dynamically authenticated users.
  - **NET-4 (Plaintext Loopback Isolation)**: When running without TLS (`SP_MCP_ALLOW_HTTP_PLAINTEXT=1`), the server strictly binds to loopback (`127.0.0.1`, `SP_MCP_HOST`) and refuses non-loopback interfaces.

### 3.8 Domain 8: Log Hardening & Host Defense (LH / VUL0790697)
- **Status**: 0 Open Gaps.
- **Implemented Controls** (LH-1 through LH-6):
  - Root logger defaults to `INFO`; SDK loggers (`mcp`, `httpx`, `httpcore`, `starlette`) pinned to `WARNING` to prevent plaintext request bodies reaching persistent logs.
  - Defensive regex filter (`_RedactingFilter`) scrubs credential key-value pairs and bearer tokens from all log output.
  - Log files forced to `0600` and directories to `0700` with automatic startup permission tightening.
  - `/tmp` fallback strictly isolated to per-UID verified directory (`<tmpdir>/ibm-sp-mcp-server-<uid>`), rejecting planted symlinks.
  - Offline and diagnostic commands redact argument values from operational logs.
  - Startup discovery and security warnings issued if legacy unredacted log artifacts exist.

---

## 4. Residual & Non-Repudiation Gap Verification Summary

All 7 post-implementation residual gaps (RG-1 through RG-7) are closed and covered by automated regression tests:

| Item | Control Focus | Source Implementation | Test Validation | Current Status |
| :--- | :--- | :--- | :--- | :--- |
| **RG-1** | Production startup guard | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_startup.py::TestProductionGuard` | ✅ Validated |
| **RG-2** | Atomic `.env` permission check | [`config.py`](../../src/sp_mcp_server/config.py) | `test_sec_startup.py::TestEnvFilePermissions`, `TestSecureStartup` | ✅ Validated |
| **RG-3** | Silent execution for password tools | [`commands/base.py`](../../src/sp_mcp_server/commands/base.py) | `test_sec_password_commands.py::TestPasswordCommandsSilentExecution` | ✅ Validated |
| **RG-4** | SIEM-alertable audit write logging | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_audit_trail.py::TestAuditTrail` | ✅ Validated |
| **RG-5** | Application-layer HTTP TLS gate | [`main.py`](../../src/sp_mcp_server/main.py) | `test_sec_audit_trail.py::TestHttpTransportTLS` | ✅ Validated |
| **RG-6** | Automated regression test coverage | Modular test suite | 152 total tests across 11 test modules | ✅ Validated |
| **RG-7** | Node group member tools confirmation | [`commands/clients/groups.py`](../../src/sp_mcp_server/commands/clients/groups.py) | Source verified | ✅ Validated |
| **NR-1** | User identity binding in SP ACTLOG | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py)<br>[`http_server.py`](../../src/sp_mcp_server/http_server.py) | `test_sec_audit_trail.py::TestAuditTrail::test_scratchpad_entry_called_before_write` | ✅ Validated |
| **NR-2** | Local log tamper resistance | Host runbooks & SIEM forwarding | Deployment & OS permissions | 📋 Hardened |
| **NR-3** | Selective read auditability | Architecture design & `query_activity_log` | `test_commands.py::test_query_activity_log_*` | ✅ Validated |
| **NR-4** | Strict audit fail-closed enforcement | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_audit_trail.py::TestAuditTrail::test_strict_audit_fail_closed_aborts_execution` | ✅ Validated |
| **NR-5** | Standardized ISO 8601 UTC timestamps | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_log_hardening.py` | ✅ Validated |
| **DAUTH-1..6** | Dynamic authentication (challenge, auth, TTL, privilege, delegation) | [`session.py`](../../src/sp_mcp_server/session.py) · [`auth.py`](../../src/sp_mcp_server/commands/system/auth.py) · [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_dynamic_auth.py` | ✅ Validated |
| **DAUTH-7** | `target_server` binding via `_check_session_target_server()` | [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_session_lifecycle.py::TestTargetServerBinding` | ✅ Validated |
| **DAUTH-8** | `SessionLease.password` zeroed on all removal paths | [`session.py`](../../src/sp_mcp_server/session.py) | `test_sec_session_lifecycle.py::TestSessionCredentialLifecycle` | ✅ Validated |
| **DAUTH-9** | `logout_session` explicit revocation tool | [`commands/system/auth.py`](../../src/sp_mcp_server/commands/system/auth.py) | `test_sec_session_lifecycle.py::TestSessionCredentialLifecycle` | ✅ Validated |
| **DAUTH-10** | Stdio session persistence & multi-client isolation | [`session.py`](../../src/sp_mcp_server/session.py) · [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_dynamic_auth.py::TestMultiClientDynamicAuthIsolation` | ✅ Validated |
| **DAUTH-11** | SSE stream principal invariant enforcement | [`http_server.py`](../../src/sp_mcp_server/http_server.py) | `test_sec_dynamic_auth.py::TestMultiClientDynamicAuthIsolation` | ✅ Validated |
| **OA-8** | Live SSE session context synchronization & token lifetime bounding (VUL0790479) | [`http_server.py`](../../src/sp_mcp_server/http_server.py) · [`mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | `test_sec_oauth2.py` (TC-OA8-00..06) | ✅ Validated |
| **CRED-5** | Tiered service account provisioning script | [`scripts/provision-sp-service-accounts.sh`](../../scripts/provision-sp-service-accounts.sh) | Script present; deployment execution | ✅ Validated |

---

## 5. Ongoing Operational Recommendations

To maintain the established security baseline, operators should:
1. Run `bash scripts/provision-sp-service-accounts.sh` once per IBM SP server to register tiered service accounts with `SESSIONSECURITY=STRICT` and `MFAREQUIRED=NO` (idempotent).
2. Configure `PASSWORDACCESS GENERATE` in `dsm.sys` (template: `config/dsm.sys.template`) and initialize credentials via interactive `dsmadmc` once per account.
3. Configure `SET COMMANDAPPROVAL ON` and `SET APPROVERSREQUIREAPPROVAL ON` on the Storage Protect server for destructive command protection.
4. Set server-wide account lockout thresholds (`SET INVALIDPWLIMIT 5`) and password minimum length (`SET MINPWLENGTH 15`).
5. Run automated test suites (`pytest tests/`) before and after any deployment updates.
