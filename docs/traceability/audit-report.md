# Comprehensive Project Audit & Review Report

* **Target System**: IBM Storage Protect MCP Server (`ibm-sp-mcp-server`) — Version 1.1.0
* **Audit Scope**: Complete Documentation (`docs/`), Source Code (`src/sp_mcp_server/`, `config/`, `build/`), and Test Automation (`tests/`)
* **Audit Date**: 2026-12-03 (Comprehensive Re-Audit & Post-Implementation Verification)
* **Assessment Focus**: Architectural integrity, security compliance, documentation-to-code consistency, test coverage validation, packaging completeness, and remediation verification
* **Test Suite Verification**: **431 tests collected** across 15 modules (**431 passed**, 0 failed, 0 xfail), including from a clean environment built from `requirements.txt` (`mcp>=2.3.0,<2.4.0`, resolved to 2.3.0).

---

## 1. Executive Summary

A comprehensive, multi-dimensional audit and post-remediation verification was conducted across the entire IBM Storage Protect (SP) MCP Server repository. The audit evaluated:
1. **Documentation Corpus** (`docs/`): Architecture, per-domain design specs, implementation notes, technical analysis, administrator & planning guides, sample prompts, and traceability records.
2. **Source Code & Configuration** (`src/`, `config/`, `build/`): Core MCP server framework, CLI subprocess wrappers, dynamic authentication session management, HTTP/SSE transport middleware, modular command implementations across five functional domains, client option templates, console script registrations, and packaging build scripts.
3. **Test-Automation Suite** (`tests/`): Test fixtures, mock wrappers, Allure reporting hooks, and 15 distinct test modules validating core configuration, command dispatch, subprocess security, and all security and host defense domains.

### Audit Verdict: **PASSED**
* **Core Security Architecture Posture**: **Hardened and Enterprise-Grade**. The server enforces TLS 1.2/1.3 (`SESSIONSECURITY=STRICT`), POSIX `.env` permission guards, 5-tier least-privilege credential escalation, sliding-window dynamic session authentication, fail-closed audit trail correlation (`DEFINE SCRATCHPADENTRY`), wire-level SSE stream ownership invariant enforcement (DAUTH-11), live call-time token expiration synchronization (OA-8 / VUL0790479), default-deny read-only tool gating, comprehensive input injection validation, and robust log credential redaction and file mode hardening (LH-1..6 / VUL0790697).
* **Remediation & Refactoring Status**: All primary code recommendations (C-1 through C-15) and G-1 discovery credential awareness have been implemented in source and validated by dedicated regression suites.
* **Test Suite Quality**: **431 tests collected across 15 modules** (**431 passed**, 0 xfailed), verified against the pinned `mcp` 2.3.0. (An intermediate pin to `mcp` 2.3.0 caused 51 failures because `mcp` 2.x removed `Server.list_tools`; `mcp_factory.py` was then ported to the 2.x API — G-6.)
* **Tracked Residuals**: no partially implemented security requirement (**CRED-2** / G-9 is closed: `-CREDENTIALSFILE` delivery is implemented and O-4b–O-4e are confirmed against a real `dsmadmc`). One documented policy decision (**G-2**, SP name length limits and character set) and one accepted limitation (**G-10**) remain. G-3 … G-9 were closed (see §7).

---

## 2. Audit Scope & Methodology

```mermaid
flowchart TD
    subgraph DocsReview [1. Documentation Review]
        D1[Guides & Examples] --> D2[Architecture & Design]
        D2 --> D3[Implementation Specs]
        D3 --> D4[Analysis & Traceability]
    end

    subgraph SourceAudit [2. Source Code & Config Audit]
        S1[Core: config, cli_wrapper, mcp_factory, privileges]
        S2[Transport & Auth: http_server, session, auth]
        S3[Command Domains: system, clients, storage, policies, ops]
        S4[Config & Build: dsm.sys, build_wheel.sh, pyproject.toml]
    end

    subgraph TestAudit [3. Test-Automation Audit]
        T1[Test Infrastructure: fixtures, conftest, sse_helpers, command_inventory]
        T2[Unit & Core Tests: test_config, test_cli_wrapper, test_commands, test_core_components]
        T3[Security Suites: test_sec_* - 8 domains, contracts, sse_binding, credentials, parser]
    end

    DocsReview <-->|Cross-Reference Validation| SourceAudit
    SourceAudit <-->|Verification & Coverage Audit| TestAudit
    DocsReview <-->|Claims vs Reality Validation| TestAudit
```

The audit applied the following verification techniques:
* **Static Specification Cross-Referencing**: Validating whether claims in design and implementation specifications match actual function signatures, parameter names, ContextVar bindings, and error codes in `src/sp_mcp_server/`.
* **Execution & Test Assertion Inspection**: Running the automated test suite under the project virtual environment, analyzing every test outcome and skip reason, and cross-checking test assertions against documented security guarantees.
* **Anti-Masking Inspection**: Confirming tests do not artificially inject execution states (such as bypass flags or pre-set task-local ContextVars) that mask production runtime failure modes.
* **Inventory & File-System Reconciliations**: Comparing lists of entry points, tools, configuration options, and scripts across `pyproject.toml`, directory listings, and documentation matrices.

---

## 3. Documentation Corpus Audit (`docs/`)

The documentation was reviewed systematically across all directories:

| Directory | Core Documents | Scope & Purpose | Status / Assessment |
|:---|:---|:---|:---|
| **Root** | [`docs/README.md`](../README.md) | Central entry point, directory map, reading order | Clean, well-structured navigation |
| **`docs/guides/`** | `planning-guide.md`, `install-guide.md`, `configure-guide.md`, `user-guide.md`, `troubleshoot.md`, `security-advisory-log-credentials.md`, `README.md` | Operator, administrator, and installation runbooks; deployment topologies; log hardening advisory | Exhaustive, production-grade operational runbooks with step-by-step CLI instructions |
| **`docs/example/`** | `sample-prompts.md`, `README.md` | 60+ natural language prompts across 7 enterprise administrative personas (Operator, Architect, Compliance, etc.) | High quality; establishes realistic deployment topology (`SPSVR01`) |
| **`docs/architecture/`** | `architecture.md`, `module-clients.md`, `module-operations.md`, `module-policies.md`, `module-storage.md`, `module-system.md`, `README.md` | System architecture, operating models (unified vs micro-MCP), module taxonomies, CLI wrapper interactions | Comprehensive; clearly articulates privilege tiers and transport modes |
| **`docs/design/`** | `security-network.md`, `security-identity-credentials.md`, `security-dynamic-authn.md`, `security-access.md`, `security-policy.md`, `security-integrations.md`, `security-non-repudiation.md`, `README.md` | Per-domain security design specifications (NET, CRED, DAUTH, ACC, POL, INT, NR) | Architecturally rigorous design rationale |
| **`docs/implement/`** | `impl-security-network.md`, `impl-security-identity-credentials.md`, `impl-security-dynamic-authn.md`, `impl-security-access.md`, `impl-security-policy.md`, `impl-security-integrations.md`, `impl-security-non-repudiation.md`, `README.md` | Implementation specs detailing Python functions, error handling, ContextVars, and CLI arguments | Highly detailed code-level tracing |
| **`docs/analysis/`** | `code-analysis.md`, `verification-report.md`, `design-recommendations.md`, `code-recommendations.md`, `security-design-analysis.md`, `security-dynamic-authn-analysis.md`, `README.md` | Deep technical findings, source verification reports, and implementation recommendations | Thorough and authoritative |
| **`docs/reference/`** | `b_srv_admin_ref_linux.pdf`, `README.md` | IBM Storage Protect Administrator's Reference for Linux (v8.1.26) | Direct vendor benchmark |
| **`docs/traceability/`** | `traceability-matrix.md`, `gap-analysis.md`, `audit-report.md`, `README.md` | Requirements traceability matrix, gap lifecycle status, independent audit record | Re-verified against the 431-test suite on 2026-12-03; gap status recorded in §7 |

---

## 4. Source Code & Security Controls Implementation Audit

The source code under `src/sp_mcp_server/` was audited against the 15 code recommendations (C-1 through C-15):

### 4.1 SSE Stream Ownership Binding (C-1 / DAUTH-11)
* **Finding**: The prior snapshot-and-compare approach around `connect_sse()` created a race window allowing cross-client stream ownership hijacking.
* **Implementation in Source**: `http_server.py` wraps the ASGI `send` callable in `handle_sse()`. When the wire-level `endpoint` event is emitted (`event: endpoint\ndata: ...?session_id=<UUID>`), stream ownership is recorded synchronously by `record_stream_owner` into `_sse_stream_owners` (via the `_OwnerBindingSend` wrapper) with register-once semantics, and the SDK `AuthenticatedUser` is populated. Ingress guard `guarded_post_messages` enforces fail-closed rejection with `HTTP 403 Forbidden` (`code: -32001`) if the caller's OIDC subject does not match the stream owner.
* **Verification**: Validated by 25 tests in `tests/test_sec_sse_binding.py` covering split chunks, re-registration refusal, unassigned stream rejection, and cross-client POST blocking.

### 4.2 Single Hierarchy & Privilege Normalization (C-2 / ACC-1 / INT-2a)
* **Finding**: Privilege hierarchy definitions were duplicated and inconsistent across `config.py` and `mcp_factory.py`, and token scopes were flattened into single strings.
* **Implementation in Source**: `config.py` defines the canonical `PRIVILEGE_TIERS` and `PRIVILEGE_SATISFIES` where tiers (`system`, `policy`, `storage`, `operator`, `any`) are orthogonal and `system` satisfies all. `OIDCBearerMiddleware` produces set-valued privileges (`frozenset[str]`). The factory accepts an explicit `transport` parameter and fails closed on unauthenticated HTTP requests.
* **Verification**: Validated by `tests/test_sec_sse_binding.py::TestSingleHierarchy` and `TestTransportFailClosed`.

### 4.3 Position-Independent Privilege Discovery (C-3 / ACC-2)
* **Finding**: `_parse_sp_privilege` relied on fixed CSV column indices in `QUERY ADMIN` output, which broke when labels shifted or data contained `"INCLUDED WITH SYSTEM"`.
* **Implementation in Source**: Created `src/sp_mcp_server/privileges.py` with `parse_sp_privileges`, `parse_admins_select`, `discover_privileges`, and `parse_session_security`. The parser prioritizes `SELECT ... FROM admins`, falls through to labelled `Key: value` parsing, handles `"INCLUDED WITH SYSTEM"`, and fails closed to `{"any"}` on unparseable output.
* **Verification**: Validated by 24 tests in `tests/test_privileges_parser.py`.

### 4.4 Per-Call Credential Selection (C-4 / CRED-1)
* **Finding**: `DsmAdmcWrapper` defaulted to `system` privilege at startup and never accepted per-tool credentials, defeating least-privilege isolation.
* **Implementation in Source**: `config.py::ServerConfig.credential_for` selects exact matching or narrowest satisfying configured service accounts. `DsmAdmcWrapper.execute` and `execute_silent` accept a `privilege=` parameter. `BaseCommand.execute` passes `privilege=self.required_privilege`. In `mcp_factory.py`, discovery executes each query using that account's own tier credential and tool registration skips tiers without satisfying credentials. Delegated session credentials override service accounts when present.
* **Verification**: Validated by 20 tests in `tests/test_cli_credentials.py::TestCredentialFor` (8), `TestPerCallPrivilege` (9), and `TestDiscoveryCredentialAwareness` (3). *(G-1 resolved)*.

### 4.5 Default-Deny Read-Only Tool Classification (C-5 / READONLY-1)
* **Finding**: Tool read-only status was derived from tool name prefixes (e.g. `QUERY_`, `SHOW_`), causing destructive tools with unlisted prefixes (such as `WithdrawPendingCmd`) to bypass read-only filtering.
* **Implementation in Source**: Base classes (`BaseCommand`, `BaseOfflineCommand`, `BaseServermonCommand`) define `is_read_only = False` (default-deny). Every concrete tool class explicitly declares its read-only status (`is_read_only = True` for query/status/session tools; `is_read_only = False` for all mutating tools). Factory falls back to destructive for unknown classes.
* **Verification**: Validated by 11 tests in `tests/test_sec_command_contracts.py::TestReadOnlyDefaultDeny`.

### 4.6 Defense-in-Depth Command Argument Validation (C-6 / SEC-INJECT)
* **Finding**: Command argument validation was missing or applied ad-hoc to only a few tool classes, risking command injection into `dsmadmc`.
* **Implementation in Source**:
  - `BaseCommand.__init_subclass__` wraps every concrete `execute` method with `prepare_arguments` and `validate`.
  - `validate_sp_identifier` enforces per-kind name rules (`SP_FIELD_KINDS`, `SP_NAME_MAX`, `SP_NAME_PATTERN`), rejecting semicolons, newlines, quotes, spaces, control characters, and leading dashes.
  - JSON Schema advertising via `validated_schema()` attaches regex patterns and enums.
  - Free-text fields are sanitized to strip control characters.
  - CLI wrapper execution backstop in `cli_wrapper.py` rejects control characters, newlines, null bytes, and leading dashes without invoking subprocesses.
* **Verification**: Validated by 55 tests in `tests/test_sec_command_contracts.py::TestInjectionValidation` (43, including numeric type/range checks — G-3) and `TestDispatcherValidation` (12), and 14 tests in `tests/test_cli_credentials.py::TestWrapperBackstop`.

### 4.7 Argv Password Exposure Controls (C-7 / CRED-2 / G-9)
* **Finding**: Passwords passed via `-PA=` CLI arguments are visible in process tables (`ps`, `/proc`).
* **Implementation in Source**: `-ID`/`-PA=` is removed. Every credential goes through a per-call `0600` `-CREDENTIALSFILE` (`O_EXCL`, private `0700` `SP_MCP_CRED_DIR`, removed in `finally`), or the optional stash for service accounts (`-ID=` only). Secret-bearing commands run through a `0600` `MACRO` file. `SP_MCP_ALLOW_ARGV_PASSWORD`, `SP_MCP_DELIVERY_MODE`, the warnings and the HTTP guard are gone; `enforce_credential_delivery()` fails closed at startup. The file follows IBM's documented two-line layout (ID, then password), produced only by `cli_wrapper._credentials_file_content()`, which refuses values it cannot represent. See [`security-identity-credentials.md`](../design/security-identity-credentials.md#credential-delivery-to-dsmadmc-cred-2).
* **Verification**: Validated by `tests/test_cli_credentials.py::TestArgvPassword` (34 tests; `test_delegated_password_absent_from_argv` now passes, no xfail). O-4b–O-4e are confirmed against a real `dsmadmc` (`TestDsmadmcConfirmedBehaviour`, 13 tests pin the wrapper side).

### 4.8 Lazy Logging Setup & Clean Entry Points (C-8, C-9 / CRED-3b / LH-1)
* **Finding**: `setup_logging()` ran at import time in `mcp_factory.py`, and multiple micro-MCP entry points were missing `secure_startup()` calls or async loops.
* **Implementation in Source**: `setup_logging()` is lazy and only invoked when called. All 26 entry points (`main.py` + all `main_*.py`) call `secure_startup()` first, followed by `setup_logging()`, and provide `async def main()` and `main_sync()` entry points mapped in `pyproject.toml`.
* **Verification**: Validated by `tests/test_sec_session_lifecycle.py::TestEntryPointStartup` and `tests/test_sec_log_hardening.py`.

### 4.9 Timeouts & Diagnostic Error Messages (C-10b / TIMEOUT-1)
* **Finding**: Fixed 30s timeouts caused long-running administrative operations to fail prematurely without informative guidance.
* **Implementation in Source**: Added `SP_MCP_MAX_TIMEOUT` (ceiling 3600s by default); per-class timeout overrides (e.g. `DefineVolume(wait=YES)` uses 600s); timeout error messages explicitly guide administrators to check `QUERY PROCESS` and `QUERY SESSION`.
* **Verification**: Validated by 11 tests in `tests/test_cli_credentials.py::TestTimeouts` and by `TestDirectCliCallsPassTimeout` (AST check that every direct `cli.execute` / `execute_silent` call under `commands/` passes `timeout=` — G-7).

### 4.10 Dynamic Auth Hardening (C-11 / DAUTH-2a)
* **Finding**: Dynamic authentication lacked input validation on usernames, detailed SP errors were leaked to callers, and rate-limiting was not connection-isolated.
* **Implementation in Source**: `authenticate_session` validates usernames against injection payloads, suppresses internal SP errors, and enforces bounded rate-limiting (5 failures/60s per user+conn, 20/60s per conn, table bounded at 1024). Audit description strings are sanitized and capped at 256 characters. Memory zeroing claims reworded to realistic reference dropping.
* **Verification**: Validated by 18 tests in `tests/test_sec_command_contracts.py::TestDynamicAuthHardening`.

### 4.11 Subprocess Wrapper Deduplication (C-12)
* **Finding**: Subprocess argument construction, error formatting, and servermon arguments were duplicated across base classes.
* **Implementation in Source**: Consolidated `_format_command_error` in `commands/base.py`, removed mid-file imports, unified `execute` and `execute_silent` argument building, and restricted servermon arguments to the `SERVERMON_ALLOWED_ARGS` allow-list (`commands/servermon.py`).
* **Verification**: Validated by `tests/test_cli_credentials.py::TestDeduplication`.

### 4.12 Tool Description Drift Alignment (C-13)
* **Finding**: Parameter names in tool docstrings drifted from actual schema definitions (e.g., `isp_server_name`, `UpdateScript.file_path`).
* **Implementation in Source**: Aligned docstrings across all command classes with real parameter names.
* **Verification**: Validated by `tests/test_sec_command_contracts.py::TestDescriptionDrift`.

### 4.13 Servermon Diagnostics Hardening (C-14)
* **Finding**: `servermon` arguments were passed unsanitized to subshell execution, and cached output files lacked path traversal checks.
* **Implementation in Source**: `RunServerMon` strictly allowlists arguments (`-standard`, `-dbonly`), gates execution behind `operator` privilege, and enforces exact process matching and directory containment checks on cached XML output.
* **Verification**: Validated by `tests/test_sec_command_contracts.py::TestServermonArguments` and `tests/test_cli_credentials.py::TestServermonCache`.

### 4.14 Security Controls Regression Tests (C-15)
* **Finding**: Several resolved security controls lacked explicit unit test assertions.
* **Implementation in Source**: Added dedicated test cases in `tests/test_sec_command_contracts.py::TestResolvedControls` covering `PyJWT[crypto]` pinning, plaintext loopback binding enforcement, `reset_execution_state()` ContextVar clearing, invalid TTL fallback handling, monotonic clock expiry, and `.env` file permissions.
* **Verification**: All 22 tests in `TestResolvedControls` pass. `test_mcp_dependency_is_pinned` asserts the `mcp>=2.3.0,<2.4.0` pin (G-6).

---

## 5. Test-Automation Suite Verification (431 Tests)

```mermaid
pie title Test Distribution by Module (431 Tests)
    "Command Contracts (test_sec_command_contracts.py)" : 121
    "CLI Credentials & Backstop (test_cli_credentials.py)" : 105
    "Dynamic Auth (test_sec_dynamic_auth.py)" : 27
    "SSE Binding (test_sec_sse_binding.py)" : 25
    "Privilege Parser (test_privileges_parser.py)" : 24
    "Startup & Privilege (test_sec_startup.py)" : 23
    "Log Hardening (test_sec_log_hardening.py)" : 23
    "Session Lifecycle (test_sec_session_lifecycle.py)" : 18
    "CLI Wrappers (test_cli_wrapper.py)" : 13
    "Password Commands (test_sec_password_commands.py)" : 12
    "Functional Commands (test_commands.py)" : 10
    "Audit Trail & TLS (test_sec_audit_trail.py)" : 8
    "Config Loader (test_config.py)" : 8
    "OAuth2 & SSE (test_sec_oauth2.py)" : 7
    "Core Components (test_core_components.py)" : 7
```

| Module | Test Count | Key Classes / Functions | Primary Focus | Verification Result |
|:---|:---:|:---|:---|:---:|
| **`test_sec_command_contracts.py`** | 121 | `TestReadOnlyDefaultDeny`<br>`TestInjectionValidation`<br>`TestDispatcherValidation`<br>`TestDynamicAuthHardening`<br>`TestDescriptionDrift`<br>`TestServermonArguments`<br>`TestResolvedControls`<br>`TestSchemaGateMcp2` | Default-deny read-only gating, input argument validation, command injection prevention, rate-limiting, schema consistency, servermon arguments, resolved security controls | **121 Passed** |
| **`test_cli_credentials.py`** | 105 | `TestCredentialFor`<br>`TestPerCallPrivilege`<br>`TestDiscoveryCredentialAwareness`<br>`TestDeduplication`<br>`TestWrapperBackstop`<br>`TestArgvPassword`<br>`TestDsmadmcConfirmedBehaviour`<br>`TestTimeouts`<br>`TestServermonCache` | Per-call credential tiering, discovery loop credential resolution, wrapper injection backstop, no-secret-on-argv credential delivery (credentials file, macro file, stash), timeout enforcement & ceiling, servermon cache directory confinement | **105 Passed** |
| **`test_sec_dynamic_auth.py`** | 27 | `TestDynamicAuthentication`<br>`TestDelegatedSubprocess`<br>`TestOIDCAuthorization`<br>`TestMultiClientDynamicAuthIsolation` | Ephemeral lease minting, TTL bounds, challenge interceptor, OIDC scope mapping, stdio multi-turn fallback, SSE cross-client POST 403 rejection | **27 Passed** |
| **`test_sec_sse_binding.py`** | 25 | `TestSSEOwnerBinding`<br>`TestOwnerBindingSend`<br>`TestRegisterOnce`<br>`TestSingleHierarchy`<br>`TestTransportFailClosed`<br>`TestMiddlewarePrivilegeSet` | Wire-level endpoint event stream owner registration, cross-user POST 403 rejection, single hierarchy enforcement, transport fail-closed, middleware privilege sets | **25 Passed** |
| **`test_privileges_parser.py`** | 24 | `TestParseSpPrivileges`<br>`TestAdminsSelect`<br>`TestDiscover`<br>`TestSessionSecurity`<br>`TestSingleParserUsed` | Label-first and `SELECT FROM admins` parsing, system grant propagation, fail-closed `any` fallback, session security parsing, shared parser deduplication | **24 Passed** |
| **`test_sec_startup.py`** | 23 | `TestValidateSessionSecurity`<br>`TestProductionGuard`<br>`TestEnvFilePermissions`<br>`TestSecureStartup`<br>`TestPrivilegeFiltering`<br>`TestLockoutPolicy` | `SESSIONSECURITY=STRICT` enforcement, production bypass block, POSIX `.env` mode 0600, 5-tier privilege filtering, `INVALIDPWLIMIT` lockout check | **23 Passed** |
| **`test_sec_log_hardening.py`** | 23 | `test_log_dir_0700...`<br>`test_redaction_filter...`<br>`test_fallback_is_per_uid...`<br>`test_sdk_quiet...`<br>`test_warns_legacy...` | Log file mode 0600, dir mode 0700, per-UID `/tmp` fallback, root INFO, SDK quiet pinning, credential redaction regex, legacy log detection | **23 Passed** |
| **`test_sec_session_lifecycle.py`** | 18 | `TestEntryPointStartup`<br>`TestSessionCredentialLifecycle`<br>`TestTargetServerBinding` | All 26 entry points call `secure_startup()`; `lease.password = None` on revoke/expiry/cleanup/clear; target server binding | **18 Passed** |
| **`test_cli_wrapper.py`** | 13 | `test_dsmadmc_execute...`<br>`test_dsmserv_execute...`<br>`test_servermon_execute...` | `dsmadmc`, `dsmserv`, and `servermon` argument formatting; sudoers execution; silent execution; argument masking | **13 Passed** |
| **`test_sec_password_commands.py`** | 12 | `TestPasswordCommandsSilentExecution` | Validates that all password-bearing tools (`DefineAdmin`, `UpdateUser`, `RegisterNode`, `UpdateNode`, `DefineDataMover`, etc.) strictly invoke `execute_silent()` | **12 Passed** |
| **`test_commands.py`** | 10 | `QueryServerStatus`<br>`QueryActivityLog`<br>`RunServerMon`<br>`DefineConnection`<br>`_resolve_secret` tests | Activity log search/filtering, servermon argument forwarding, cloud connection secrets indirection (`keyring:`, `env:`, literal) | **10 Passed** |
| **`test_sec_audit_trail.py`** | 8 | `TestAuditTrail`<br>`TestHttpTransportTLS` | Pre-execution `DEFINE SCRATCHPADENTRY MCP_AUDIT`; `ERROR` on audit failure; `SP_MCP_STRICT_AUDIT=1` abort; TLS cert/key gating | **8 Passed** |
| **`test_config.py`** | 8 | Config defaults, port precedence, validation, `_get_password` keyring tests | Environment parsing, precedence of `SP_SERVER_PORT` over `TCPPORT`, keyring-first password resolution and fallback | **8 Passed** |
| **`test_sec_oauth2.py`** | 7 | `TestOAuth2SSESessionBinding` | `SSESessionContext` registry; privilege downgrade rejection; call-time token expiry bounding (OA-8); ASGI `scope['user']` population | **7 Passed** |
| **`test_core_components.py`** | 7 | Config, wrapper, and command sanity tests | Environment parsing, credential presence, sudoers execution, servermon output cache reuse | **7 Passed** |
| **TOTAL** | **431** | **15 Test Modules** | **Comprehensive Security, Core, & Hardening Suite** | **431 Passed** |

---

## 6. End-to-End Security Controls Verification Matrix

| Control ID | Domain | Control Description | Source Implementation | Test Verification | Status |
|:---|:---|:---|:---|:---|:---:|
| **NET-1** | Network | Startup validation of `SESSIONSECURITY=STRICT` | `mcp_factory._validate_session_security()` | `test_sec_startup.py::TestValidateSessionSecurity` (5 tests) | ✅ Verified |
| **NET-1a** | Network | Parse session security from `QUERY ADMIN` output | `privileges.py::parse_session_security` | `test_privileges_parser.py::TestSessionSecurity` (3 tests) | ✅ Verified |
| **NET-1b** | Network | Immediate `sys.exit(1)` on non-strict session security | `mcp_factory.py` (`_validate_session_security`) | `test_sec_startup.py::TestValidateSessionSecurity` | ✅ Verified |
| **NET-1c** | Network | Block bypass flag in production (`SP_MCP_ENV=production`) | `mcp_factory.py` (`_validate_session_security`) | `test_sec_startup.py::TestProductionGuard` (3 tests) | ✅ Verified |
| **NET-2** | Network | SSH Ed25519 key auth, `StrictHostKeyChecking=yes` | `docs/guides/configure-guide.md` | Deployment runbook & host sshd verification | 📋 Verified |
| **NET-3** | Network | Mandate TLS (`SSL Yes`, `SSLREQUIRED Yes`) in client profile | `config/dsm.sys.template` | File presence, syntax, deployment guide | ✅ Verified |
| **NET-4** | Network | Plaintext HTTP loopback isolation (`SP_MCP_ALLOW_HTTP_PLAINTEXT=1`) | `main.py` (`host` check) | `test_sec_command_contracts.py::TestResolvedControls` | ✅ Verified |
| **CRED-1** | Credentials | Orthogonal 5-tier service accounts (`system`, `policy`, `storage`, `operator`, `any`); per-call privilege passing | `config.py::ServerConfig.credential_for`<br>`cli_wrapper.py::DsmAdmcWrapper.execute` | `test_cli_credentials.py::TestCredentialFor` (8 tests)<br>`test_cli_credentials.py::TestPerCallPrivilege` (9 tests) | ✅ Verified |
| **CRED-2** | Credentials | Per-call `-CREDENTIALSFILE` delivery (all accounts) plus `MACRO` file for secret-bearing commands; optional stash for service accounts; no `-PA=` anywhere | `cli_wrapper.py::DsmAdmcWrapper.execute`<br>`main.py` | `test_cli_credentials.py::TestArgvPassword` (34 tests)<br>`TestDsmadmcConfirmedBehaviour` (13 tests) | ✅ Implemented (G-9 closed) |
| **CRED-3** | Credentials | POSIX 0600 `.env` permission check | `config.py::check_env_file_permissions` | `test_sec_startup.py::TestEnvFilePermissions` (4 tests) | ✅ Verified |
| **CRED-3a** | Credentials | Atomic `secure_startup()` helper | `config.py::secure_startup` | `test_sec_startup.py::TestSecureStartup` (2 tests) | ✅ Verified |
| **CRED-3b** | Credentials | All 26 `main*.py` entry points call `secure_startup()` first | All `src/sp_mcp_server/main*.py` | `test_sec_session_lifecycle.py::TestEntryPointStartup` (5 tests) | ✅ Verified |
| **CRED-4** | Credentials | MFA exemption policy for automated service accounts | `docs/guides/configure-guide.md` | Deployment configuration | 📋 Verified |
| **CRED-5** | Credentials | Idempotent service account provisioning script | `scripts/provision-sp-service-accounts.sh` | Script presence and idempotency logic | ✅ Verified |
| **ACC-1** | Access | Explicit `required_privilege` on all command base classes | `commands/base.py` | `test_sec_startup.py::TestPrivilegeFiltering`<br>`test_cli_credentials.py` | ✅ Verified |
| **ACC-2** | Access | Position-independent SP authority discovery and self-narrowing tool registration | `privileges.py`<br>`mcp_factory.py` | `test_privileges_parser.py` (24 tests)<br>`test_sec_command_contracts.py` | ✅ Verified |
| **ACC-3** | Access | Explicit `required_privilege` on all concrete commands | All `src/sp_mcp_server/commands/` | `test_sec_startup.py::TestPrivilegeFiltering`<br>`test_sec_command_contracts.py` | ✅ Verified |
| **ACC-4** | Access | Offline privilege escalation via `sudo -u <user> -- <binary>` | `cli_wrapper.DsmServWrapper` / `ServermonWrapper` | `test_cli_wrapper.py`, `test_core_components.py` | ✅ Verified |
| **ACC-4a** | Access | Restricted `/etc/sudoers.d/sp-mcp-server` allowlist | `docs/guides/install-guide.md` | Host deployment verification | 📋 Verified |
| **POL-1** | Policy | Two-person command approval tools (`ApprovePendingCmd`, etc.) | `commands/operations/approval.py` | `test_sec_command_contracts.py::TestReadOnlyDefaultDeny` | ✅ Verified |
| **POL-2** | Policy | Password pre-validation against SP `MINPWLENGTH` | `commands/system/admin.py`, `commands/clients/node.py` | `test_sec_password_commands.py`<br>`test_cli_credentials.py` | ✅ Verified |
| **POL-3** | Policy | Startup lockout audit warns on `INVALIDPWLIMIT=0` | `mcp_factory._check_lockout_policy` | `test_sec_startup.py::TestLockoutPolicy` (3 tests) | ✅ Verified |
| **POL-4** | Policy | `DEFINE SCRATCHPADENTRY MCP_AUDIT` before write operations | `mcp_factory.handle_call_tool` | `test_sec_audit_trail.py::TestAuditTrail` (3 tests) | ✅ Verified |
| **POL-4a** | Policy | Audit write failure logged as `ERROR` (`SECURITY [POL-4/RG-4]`) | `mcp_factory.handle_call_tool` | `test_sec_audit_trail.py::TestAuditTrail` | ✅ Verified |
| **SEC-INJECT** | Policy | Defense-in-depth command argument validation: schema regex/enum, `__init_subclass__` validation, identifier rules, wrapper backstop | `commands/base.py`<br>`cli_wrapper.py`<br>`mcp_factory.py` | `test_sec_command_contracts.py::TestInjectionValidation` (43), `TestDispatcherValidation` (12)<br>`test_cli_credentials.py::TestWrapperBackstop` (14 tests) | ✅ Verified |
| **INT-1** | Integrations | SP LDAP directory integration for service accounts | IBM SP server configuration | Host deployment verification | 📋 Verified |
| **INT-2** | Integrations | OAuth 2.1 / OIDC Bearer Token auth on HTTP transport with cached JWKS and non-blocking lookup | `http_server.py::OIDCBearerMiddleware` | `test_sec_oauth2.py`, `test_sec_sse_binding.py` | ✅ Verified |
| **INT-2a** | Integrations | Set-valued scope-to-privilege mapping (`SCOPE_PRIVILEGE_MAP`) | `http_server.py` | `test_sec_dynamic_auth.py::TestOIDCAuthorization` (7 tests)<br>`test_sec_sse_binding.py` | ✅ Verified |
| **INT-2b** | Integrations | HTTP transport rejects startup without TLS cert/key | `main.py` | `test_sec_audit_trail.py::TestHttpTransportTLS` (5 tests) | ✅ Verified |
| **INT-3** | Integrations | Cloud storage credentials indirection (`keyring:`, `env:`) | `commands/system/conn.py::_resolve_secret` | `test_commands.py::test_resolve_secret_*`<br>`test_commands.py::test_define_connection_*` | ✅ Verified |
| **INT-3a** | Integrations | Silent execution suppresses credential logging | `cli_wrapper.py::execute_silent` | `test_sec_password_commands.py` (12 tests) | ✅ Verified |
| **INT-4** | Integrations | Keyring-first password resolution in `_get_password()` | `config.py::_get_password` | `test_config.py::test_get_password_*` (4 tests) | ✅ Verified |
| **OA-8** | Integrations | Live SSE Session Context Synchronization & Token Bounding (VUL0790479) | `http_server.py::SSESessionContext`<br>`mcp_factory.handle_call_tool` | `test_sec_oauth2.py` (7 tests)<br>`test_sec_sse_binding.py` | ✅ Verified |
| **NR-1** | Non-Repud. | End-user identity (`user=<id>`) bound into `SCRATCHPADENTRY` | `mcp_factory.current_audit_user`<br>`http_server.py` | `test_sec_audit_trail.py::TestAuditTrail` | ✅ Verified |
| **NR-2** | Non-Repud. | Local log tamper resistance (`chattr +a`, 0700) | `docs/guides/troubleshoot.md` | Deployment runbook | 📋 Verified |
| **NR-3** | Non-Repud. | Selective Activity Log audit query (`query_activity_log`) | `commands/operations/misc.py` | `test_commands.py::test_query_activity_log_*` | ✅ Verified |
| **NR-4** | Non-Repud. | Strict audit fail-closed mode (`SP_MCP_STRICT_AUDIT=1`) | `mcp_factory.handle_call_tool` | `test_sec_audit_trail.py::TestAuditTrail` | ✅ Verified |
| **NR-5** | Non-Repud. | Standardized ISO 8601 UTC timestamp format in logging | `mcp_factory.setup_logging` | `test_sec_log_hardening.py` | ✅ Verified |
| **DAUTH-1** | Dynamic Auth | `AUTHENTICATION_REQUIRED` challenge on unauthenticated tool call | `mcp_factory.handle_call_tool` | `test_sec_dynamic_auth.py::TestDynamicAuthentication` | ✅ Verified |
| **DAUTH-2** | Dynamic Auth | `authenticate_session` validates username and mints lease | `commands/system/auth.py` | `test_sec_dynamic_auth.py`<br>`test_sec_command_contracts.py` | ✅ Verified |
| **DAUTH-2a** | Dynamic Auth | Auth failure returns structured error; bounded rate-limiting | `commands/system/auth.py` | `test_sec_command_contracts.py::TestDynamicAuthHardening` | ✅ Verified |
| **DAUTH-3** | Dynamic Auth | Sliding inactivity TTL + absolute max TTL using monotonic clock | `session.py::SessionLease` | `test_sec_dynamic_auth.py`<br>`test_sec_command_contracts.py` | ✅ Verified |
| **DAUTH-4** | Dynamic Auth | Tool invocation gates session privilege (`AUTHORIZATION_DENIED`) | `mcp_factory._privilege_satisfies_for_session` | `test_sec_dynamic_auth.py::TestDynamicAuthentication` | ✅ Verified |
| **DAUTH-5** | Dynamic Auth | Verified session credentials applied via ContextVar | `cli_wrapper.current_execution_credentials` | `test_sec_dynamic_auth.py::TestDelegatedSubprocess` | ✅ Verified |
| **DAUTH-5a** | Dynamic Auth | Delegated credentials reach `dsmadmc` via per-call `-CREDENTIALSFILE` (no `-ID`/`-PA=` in argv) | `cli_wrapper.DsmAdmcWrapper.execute` / `execute_silent` | `test_sec_dynamic_auth.py::TestDelegatedSubprocess`<br>`test_cli_credentials.py::TestArgvPassword` | ✅ Verified |
| **DAUTH-5b** | Dynamic Auth | `current_execution_credentials` cleared in `finally` and error paths | `mcp_factory.handle_call_tool` | `test_sec_dynamic_auth.py`<br>`test_sec_command_contracts.py` | ✅ Verified |
| **DAUTH-6** | Dynamic Auth | Thread-safe lease management with `RLock` | `session.py::SessionManager` | `test_sec_dynamic_auth.py` | ✅ Verified |
| **DAUTH-7** | Dynamic Auth | Target-server binding enforcement (`_check_session_target_server`) | `mcp_factory.py` | `test_sec_session_lifecycle.py::TestTargetServerBinding` (6 tests) | ✅ Verified |
| **DAUTH-8** | Dynamic Auth | `SessionLease.password` reference dropped on all removal paths | `session.py` (revoke, expiry, cleanup, clear) | `test_sec_session_lifecycle.py::TestSessionCredentialLifecycle` (`test_password_zeroed_on_*`, 4 tests) | ✅ Verified |
| **DAUTH-9** | Dynamic Auth | `logout_session` tool revokes lease and clears credentials | `commands/system/auth.py::LogoutSession` | `test_sec_session_lifecycle.py::TestSessionCredentialLifecycle` (`test_logout_session_*`, 3 tests) | ✅ Verified |
| **DAUTH-10**| Dynamic Auth | Stdio session persistence & multi-client isolation | `session.py`, `mcp_factory.py` | `test_sec_dynamic_auth.py::TestMultiClientDynamicAuthIsolation` (10 tests) | ✅ Verified |
| **DAUTH-11**| Dynamic Auth | Wire-level SSE endpoint stream binding & fail-closed POST guard | `http_server.py::handle_sse`, `guarded_post_messages` | `test_sec_sse_binding.py` (25 tests) | ✅ Verified |
| **LH-1** | Log Hardening| Root logger defaults to `INFO`; quiet pinning for SDK loggers; lazy setup | `mcp_factory.setup_logging` | `test_sec_log_hardening.py` (23 tests) | ✅ Verified |
| **LH-2** | Log Hardening| Redaction filter scrubs passwords/tokens from all log records | `mcp_factory._RedactingFilter` | `test_sec_log_hardening.py` | ✅ Verified |
| **LH-3** | Log Hardening| Log files created mode `0600`; log directories mode `0700` | `mcp_factory._SecureRotatingFileHandler` | `test_sec_log_hardening.py` | ✅ Verified |
| **LH-4** | Log Hardening| Per-user validated `/tmp` fallback directory (`<tmpdir>/ibm-sp-mcp-server-<uid>`) | `mcp_factory._prepare_log_dir` | `test_sec_log_hardening.py` | ✅ Verified |
| **LH-5** | Log Hardening| Offline and servermon execution omits argument values from log | `cli_wrapper.DsmServWrapper` / `ServermonWrapper` | `test_cli_wrapper.py` | ✅ Verified |
| **LH-6** | Log Hardening| Startup warning on discovery of legacy version log artifacts | `mcp_factory.py` | `test_sec_log_hardening.py` | ✅ Verified |
| **READONLY-1** | Guardrails | Default-deny read-only tool classification across all command classes | `commands/base.py`, all `commands/**` | `test_sec_command_contracts.py::TestReadOnlyDefaultDeny` (11 tests) | ✅ Verified |
| **TIMEOUT-1** | Guardrails | Configurable timeouts with 3600s default ceiling and diagnostic guidance | `config.py`, `cli_wrapper.py` | `test_cli_credentials.py::TestTimeouts` (11 tests)<br>`TestDirectCliCallsPassTimeout` | ✅ Verified |

---

## 7. Active Technical Gaps & Inconsistencies Record

The audit identified the following active engineering gaps, residual risks, and inconsistencies:

| ID | Title | Severity | Impact Area | Current Status & Finding | Recommended Resolution |
|:---|:---|:---:|:---:|:---|:---|
| **G-1** | Discovery Loop Credential Awareness | Medium (P1) | Tool Registration | Resolved: In `mcp_factory.py:571`, `discover_privileges` executes each account query using its own configured credential tier (`lambda cmd, t=tier: admc_cli.execute(cmd, privilege=t)`). In `mcp_factory.py:621`, the registration gate skips tools when `config.credential_for(tool_priv)` returns `None`. | Resolved in `mcp_factory.py` and validated by 3 automated unit tests in `tests/test_cli_credentials.py::TestDiscoveryCredentialAwareness`. |
| **G-2** | Unconfirmed SP Name Length Bounds | Low (P2) | Input Validation | **Documented policy.** `base.py` enforces per-kind maximum lengths (`SP_NAME_MAX`) and strict character sets (`+`, `&`) not confirmed on a live SP release; a release permitting longer names would see valid commands rejected. | Recorded as policy in `docs/design/security-policy.md`; change `SP_NAME_MAX` and the table together if a live release requires. |
| **G-3** | Numeric Argument Range Checking | Low (P3) | Input Validation | **Resolved.** `BaseCommand.validate()` rejects non-numeric, boolean and non-integral values for `integer`/`number` arguments and enforces declared `minimum`/`maximum`. | Verified by `TestInjectionValidation::test_numeric_argument_*` (3 tests). |
| **G-4** | `_build_command` Documentation Drift | Low (P2) | Documentation | **Resolved.** `security-policy.md` and `impl-security-policy.md` now describe `BaseCommand.__init_subclass__` (`prepare_arguments` + `validate`); no `_build_command` reference remains. | None. |
| **G-5** | Rate-Limit & Memory Zeroing Wording | Low (P2) | Documentation | **Resolved.** `security-dynamic-authn.md` states 5 failures / 60 s per (connection, username), 20 / 60 s per connection, 1024-key table; "zeroed" wording replaced by "reference dropped (best-effort)" in `module-system.md`, `architecture.md`, `impl-security-dynamic-authn.md`. | None. |
| **G-6** | MCP SDK Dependency Pin | Medium (P1) | Build & Packaging | **Resolved.** `pyproject.toml:35` and `requirements.txt:13` pin `mcp>=2.3.0,<2.4.0`. The source was ported to the 2.x API (constructor `on_list_tools` / `on_call_tool` handlers; the factory now validates arguments against the advertised schema because 2.x no longer does). Before the port the pin broke 51 tests (`Server.list_tools` removed in 2.x). | Verified in a clean venv: resolves `mcp` 2.3.0, 431 tests pass; end-to-end SSE session verified with the 2.x client. |
| **G-7** | Direct CLI Execute Timeout Parameter | Low (P3) | Code Quality | **Resolved.** `base.py` (`_get_pw_min_length`) and `auth.py` (`authenticate_session`, 2 calls) now pass `timeout=self.timeout_seconds`. | Enforced by `TestDirectCliCallsPassTimeout` (AST check over `commands/**`). |
| **G-8** | Untracked Allure Artifacts & Documentation | Low (P3) | Repo Hygiene | **Resolved.** `allure-results/` and `allure-report/` added to `.gitignore`; `README.md` "Running the Tests" documents the allure command. | None. |
| **G-9 / CRED-2** | Delegated Password Argv Exposure | Medium (P2) | Subprocess Security | Delegated passwords were passed to `dsmadmc` via `-PA=`; now replaced by `-CREDENTIALSFILE` (fails closed on any delivery problem). Stash authentication is not supported for dynamic leases; IBM states `-CREDENTIALSFILE` cannot be used with MFA administrators. | Closed: O-4b–O-4e confirmed against a real `dsmadmc` (combines with `-SE=` / `PASSWORDACCESS GENERATE`; file only read; `-DATAONLY=YES` macro runs propagate exit status). |
| **G-10** | Unclosed Stream on Refusal Path | Low (P3) | SSE Transport | When the SSE `endpoint` event is never emitted, the connection handler cancels the task group without calling the SDK's internal `aclose()`, generating a harmless `ResourceWarning` in test logs. | Accepted limitation; no action required unless an upstream SDK release alters stream handling. |

---

## 8. Audit Verification Record & Sign-off

```
================================================================================
FINAL POST-REMEDIATION AUDIT VERIFICATION SIGN-OFF
--------------------------------------------------------------------------------
Repository:        IBM Storage Protect MCP Server (v1.1.0)
Remediation Scope: Documentation (docs/), Source Code (src/, config/, build/), Tests (tests/)
Test Environment:  Python 3.13.3, pytest 9.1.1, pluggy 1.6.0, macOS Darwin 27.2.0 (arm64) / Linux Compatible
Execution Result:  431 collected, 431 passed, 0 xfailed, 0 failed (≈8 s); also from a clean venv built from requirements.txt (mcp 2.3.0)
Remediation Rate:  15/15 Code Recommendations Implemented in source (CRED-2 / G-9 closed)
Final Status:      PASSED — AUDIT READY (G-2 DOCUMENTED POLICY, G-10 ACCEPTED LIMITATION)
Lead Auditor:      Independent Security & Architecture Review Automation
Sign-off Date:     2026-12-03 (re-verified)
================================================================================
```
