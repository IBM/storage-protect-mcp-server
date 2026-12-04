# Security Design: Dynamic & Delegated User Authentication

* **Domain**: Identity, Credentials & Delegated Authentication
* **Revision**: 2026-11 (Remediation Specification — DAUTH-10 Stdio Session Persistence & DAUTH-11 SSE Stream Principal Invariant Enforcement)
* **Status**: Specification updated — defines deterministic single-tenant stdio lease fallback (DAUTH-10), reverse-chronological lease resolution, and mandatory SSE stream ownership validation on POST message ingress (DAUTH-11)
* **Implementation spec**: [`docs/implement/impl-security-dynamic-authn.md`](../implement/impl-security-dynamic-authn.md)
* **Analysis reference**: [`docs/analysis/security-dynamic-authn-analysis.md`](../analysis/security-dynamic-authn-analysis.md) · [`docs/analysis/security-design-analysis.md`](../analysis/security-design-analysis.md)
* **Cross-reference**: [`docs/design/security-identity-credentials.md`](security-identity-credentials.md) · [`docs/design/security-integrations.md`](security-integrations.md) · [`docs/design/security-non-repudiation.md`](security-non-repudiation.md) · [`docs/design/security-access.md`](security-access.md) · [`docs/design/security-policy.md`](security-policy.md)
* **IBM Storage Protect Reference**: [`docs/reference/b_srv_admin_ref_linux.pdf`](../reference/b_srv_admin_ref_linux.pdf) (v8.1.26 Linux)

---

## 1. Overview & Problem Statement

In automated, production-grade AI assistant environments (e.g., Claude Desktop, web frontends, autonomous scripts), AI agents act directly on behalf of human administrators. However:
1. **Persistent Static Credentials in AI Chats Are Unsafe**: Large Language Models (LLMs) cannot securely hold persistent administrator passwords across sessions without risking credential exposure.
2. **Shared Service Accounts Obscure Individual Attribution**: While static 5-tier service accounts ([`security-identity-credentials.md`](security-identity-credentials.md)) isolate daemon privileges, end-user interactive sessions require direct verification of the requesting human administrator.
3. **Interactive Step-Up & Re-authentication**: Highly privileged actions require dynamic credential challenges and short-lived session authorization leases.

To address this, the IBM Storage Protect MCP Server defines **Dynamic Authentication (Challenge-Response)** as an alternative and complementary model alongside static tiered service accounts. The implementation verifies credentials, creates a bounded ephemeral lease, records the authenticated identity, enforces the lease privilege at tool invocation, and applies the delegated credentials to command execution.

---

## 2. Authentication Architecture Comparison

The MCP Server supports two primary operational authentication models:

```mermaid
flowchart TD
    A[MCP Client Invocation] --> B{Authentication Model}
    
    B -->|Model A: Service Accounts| C[Static Tiered Service Accounts]
    C --> C1[Stored in .env / OS Keyring / dsm.sys stash]
    C1 --> C2[5 Privilege Classes: system, policy, storage, operator, readonly]
    C2 --> C3[Automated pipelines / Background daemons / Headless execution]

    B -->|Model B: Dynamic Challenge-Response| D[Dynamic & Delegated Authentication]
    D --> D1[Interactive Client / Chat User]
    D1 --> D2[Tool checks active session context]
    D2 -->|No Active Lease| D3[MCP returns AUTHENTICATION_REQUIRED Challenge]
    D3 --> D4[AI prompts User for Admin ID & Password]
    D4 --> D5[AI calls authenticate_session tool]
    D5 --> D6[SP Server validates via zero-trace execute_silent]
    D6 --> D7[Ephemeral In-Memory Lease Token Issued TTL=15m]
    D7 --> D8[current_audit_user context set for Forensics]
```

### Model Comparison Matrix

| Feature | Model A: Tiered Service Accounts | Model B: Dynamic Challenge-Response |
|:---|:---|:---|
| **Primary Use Case** | Headless CI/CD, batch automation, cron jobs | Interactive AI chat (Claude Desktop, OpenWebUI), ad-hoc operations |
| **Credential Storage** | Local `.env` (0600), OS keyring, `dsm.sys` stash | Ephemeral in-memory lease; credentials provided at runtime by human |
| **Identity Attribution** | Service account name (`mcp-svc-*`) | Actual human administrator ID bound into `current_audit_user` and used for delegated command execution |
| **Session Lifetime** | Persistent daemon lifetime | Short-lived lease (15-minute sliding TTL, max 60 minutes) |
| **Transport Compatibility**| stdio, SSE, HTTP | stdio (single-process isolated); HTTP/SSE (requires connection & OIDC subject binding; see § 2.1) |
| **MFA Compatibility** | Exemption with compensating controls (CRED-4) | Native SP password verification + potential MFA challenge |

---

### 2.1 Transport Modes & Concurrency Isolation Requirements

A critical architectural distinction exists between transport modes regarding state isolation, concurrency, and task lifetimes:

1. **`stdio` Transport (Single-Tenant Local Process — Control DAUTH-10)**:
   * The MCP server runs as a dedicated child process spawned by a single client application (e.g., Claude Desktop).
   * Process memory is private to that single client process boundary.
   * **Task Boundary & Context Decay:** In asynchronous MCP server dispatchers, each incoming JSON-RPC request executes within a distinct `asyncio.Task`. Mutations to Python `contextvars.ContextVar` performed in one task (such as `AuthenticateSession.execute()`) do not persist to subsequent sibling tasks.
   * **Deterministic Stdio Lease Fallback:** Because no OIDC subject or network connection ID exists in stdio mode, `authenticate_session` binds the created lease to `connection_id="stdio"` and `transport_mode="stdio"`.
   * **Lease Resolution Invariant:** During tool execution under stdio, `mcp_factory.handle_call_tool()` resolves the candidate session lease using deterministic fallback: explicit argument $\rightarrow$ task context $\rightarrow$ connection map $\rightarrow$ stdio fallback (`get_session_id_for_connection("stdio")`).
   * **Reverse-Chronological Lease Search:** `SessionManager.get_session_id_for_connection()` evaluates active leases in reverse chronological order (`reversed(list(self._sessions.items()))`), ensuring that subsequent authentications under different administrative accounts immediately supersede prior leases.

2. **`HTTP/SSE` Transport (Multi-Tenant Shared Daemon — Controls DAUTH-10 & DAUTH-11)**:
   * The MCP server runs as a long-lived network service (`--transport http`), accepting concurrent Server-Sent Events (SSE) connections and HTTP POST messages from multiple distinct clients.
   * **Strict Elimination of Process Globals:** Module-level global variables (`_process_session_id`, `_process_audit_user`) are strictly prohibited. Storing client session state in module globals causes catastrophic cross-client credential bleeding (`DAUTH-10`).
   * **Mandatory Cryptographic Principal & Connection Binding (`DAUTH-10`)**:
     * Every ephemeral `SessionLease` created over network transports must record:
       1. `oidc_subject`: The cryptographically validated OIDC `sub` claim extracted by `OIDCBearerMiddleware`.
       2. `connection_id`: The unique transport connection / SSE stream identifier assigned during connection initialization.
       3. `transport_mode`: Explicitly marked as `"http"` or `"stdio"`.
     * **Invocation-Time Enforcement:** Before executing any tool using a delegated lease, the server interceptor verifies that the lease's `oidc_subject` matches the active caller's `request.state.mcp_subject`. If an IDOR or cross-client session attempt is detected, execution is immediately aborted with `AUTHORIZATION_DENIED`.

---

### 2.2 Ingress Protection & SSE Stream Principal Invariant (Control DAUTH-11)

In Starlette and AnyIO SSE transport architectures, stream reception (`GET /mcp/sse`) and message transmission (`POST /mcp/messages?session_id=<UUID>`) are decoupled. The long-lived `mcp_server.run()` loop executes within the asynchronous context of the `GET` request handler. Consequently, any tool call enqueued into that stream executes within the stream creator's task context.

To prevent cross-client tool injection, session hijacking, and identity spoofing (`CWE-284` / `CWE-613` / `ASI03`):
1. **Deterministic, Race-Free Stream Ownership Registration:**
   * The stream identifier is the `session_id` that `SseServerTransport.connect_sse()` generates and advertises in the `endpoint` SSE event. `handle_sse` wraps the ASGI `send` it passes to `connect_sse()`, parses `session_id` from the first `endpoint` event, and registers the owner **before** forwarding that event to the client. Because the client cannot POST until it has received the endpoint URL, ownership is guaranteed to exist before the first POST can arrive.
   * Snapshotting or diffing private transport state (such as `_read_stream_writers`) is prohibited: the diff spans `await` points and, under concurrent connections, can attribute another connection's stream to the wrong caller.
   * If no `endpoint` event is observed, or registration fails, the handler closes the connection and never starts `mcp_server.run()` (fail closed).
   * `StreamOwnershipRegistry` is **register-once**: a second registration for an existing stream id is refused and logged as a security violation, regardless of whether the subject is the same or different. Client-controlled query parameters (e.g. `?session_id=...`) are never an input to registration.
   * Defence in depth: `OIDCBearerMiddleware` also populates `scope["user"]` with an SDK `AuthenticatedUser` (client id, issuer, `sub`), which activates the SDK's own session-owner check (`SseServerTransport._session_owners`; a mismatch answers 404). A plain `dict` in `scope["user"]` does **not** engage that check. This requires an MCP SDK release that provides `AuthorizationContext.subject` (verified in `mcp 2.3.0`); the minimum version is pinned in the dependency files.
2. **Fail-Closed Ingress POST Ownership Validation:**
   * On every incoming HTTP POST to `/mcp/messages?session_id=<UUID>`, the ingress guard middleware (`guarded_post_messages`) inspects the query parameter, normalizes the UUID, and looks up the registered owner in `StreamOwnershipRegistry`.
   * **Strict Fail-Closed Enforcement:** If the `session_id` query parameter is missing, if the stream ID is unknown/unregistered in the registry, or if the registered owner's subject does not match the active caller's authenticated `request.state.mcp_subject`, the request is immediately aborted with **HTTP 403 Forbidden** and a JSON-RPC error payload (`code: -32001, message: "Forbidden: stream does not belong to authenticated user"`).
   * A POST message is never forwarded to `sse_transport.handle_post_message()` or enqueued onto the stream unless explicit, verified ownership has been established.
3. **Lifecycle Cleanup:**
   * When an SSE stream terminates or disconnects, its entry is cleanly expunged from the registry and active session context cache.

---

### 2.3 Dynamic Authentication Tool Registration & Startup Policy

A fundamental distinction exists between static service-account deployments and dynamic authentication:
* In static service-account mode, tool registration at startup narrows the available tools based on the service account's discovered privilege tier (ACC-2).
* In **dynamic authentication mode (`SP_MCP_AUTH_MODE == "dynamic"`)**, human administrators authenticate at runtime via `authenticate_session`. Often, no service account is configured at startup or only a minimal read-only account is present.
* **Dynamic Registration Invariant:** When dynamic authentication is enabled, the server must **not** suppress higher-privilege tools at startup based on the service account. All supported tools are registered with the MCP server, and authorization is enforced dynamically at invocation time by `mcp_factory.handle_call_tool()` inspecting the caller's active ephemeral `SessionLease`. This prevents system-level and policy-level administrators from being locked out of administrative tools.

---

## 3. Dynamic Challenge-Response Architecture

### 3.1 Interaction Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    participant User as Human Administrator
    participant AI as AI Assistant (LLM Client)
    participant MCP as MCP Server Runtime
    participant SessionStore as Ephemeral Session Cache
    participant SP as IBM Storage Protect Server (dsmadmc)

    User->>AI: List all registered nodes and their storage usage
    AI->>MCP: call_tool query_node
    Note over MCP: Intercept tool call and check active session cache

    critical Check Active Session
    option No Active Session (Challenge-Response)
        MCP-->>AI: Error AUTHENTICATION_REQUIRED challenge
        AI-->>User: Prompt for IBM SP credentials
        User->>AI: Provides username and password
        AI->>MCP: call_tool authenticate_session
        Note over MCP: Zero-trace verification via execute_silent
        MCP->>SP: dsmadmc QUERY STATUS
        SP-->>MCP: Authenticated ANR0000I
        Note over MCP: Mint ephemeral lease token (TTL=15m)
        MCP->>SessionStore: Store session token (bound to oidc_sub or connection_id='stdio')
        Note over MCP: Set identity context for task
        MCP-->>AI: Authentication success
        AI->>MCP: call_tool query_node (Discrete asyncio Task)
        Note over MCP: Resolve lease: Arg -> ContextVar -> Connection Map -> Stdio Fallback
        MCP->>SP: dsmadmc QUERY NODE
        SP-->>MCP: Node records output
        MCP-->>AI: Tool result payload
        AI-->>User: Formatted node listing
    option Active Session Valid
        MCP->>SP: dsmadmc QUERY NODE
        SP-->>MCP: Node records output
        MCP-->>AI: Tool result payload
        AI-->>User: Formatted node listing
    end
```

---

## 4. Challenge Schema & Tool Design

### 4.1 Standardized Challenge Schema

When a tool requires authentication or step-up verification, it yields an error response structured to guide the AI assistant without revealing sensitive internal details:

```json
{
  "is_error": true,
  "error_type": "AUTHENTICATION_REQUIRED",
  "message": "Authentication required. Please provide your IBM Storage Protect administrator credentials.",
  "challenge": {
    "server": "tsm_server_01",
    "required_fields": ["username", "password"],
    "supported_schemes": ["basic_delegated", "oidc_bearer"],
    "auth_tool": "authenticate_session"
  }
}
```

### 4.2 `authenticate_session` Tool Interface

* **Tool Name**: `authenticate_session`
* **Access Class**: `any` (Available to all callers without prior authentication)
* **Schema Definition**:
  ```json
  {
    "name": "authenticate_session",
    "description": "Authenticate an interactive session with IBM Storage Protect administrator credentials to obtain a temporary lease.",
    "inputSchema": {
      "type": "object",
      "properties": {
        "username": {
          "type": "string",
          "description": "IBM Storage Protect administrator ID"
        },
        "password": {
          "type": "string",
          "description": "IBM Storage Protect administrator password"
        },
        "target_server": {
          "type": "string",
          "description": "Optional target server stanza name if multi-server routing is configured"
        }
      },
      "required": ["username", "password"]
    }
  }
  ```

### 4.3 Zero-Trace Credential Verification

In accordance with security requirement **CRED-2** and **RG-3**, the password supplied to `authenticate_session` must **never** be logged or passed to shell processes where it could be visible in process listings (`ps aux`, `/proc/<pid>/cmdline`) or file logs (`mcp-server.log`). This applies to credential **verification** and to every later **delegated command**: both deliver the credentials to `dsmadmc` through `-CREDENTIALSFILE` (see [`security-identity-credentials.md`](security-identity-credentials.md) CRED-2).

1. **Zero-Trace Validation**: Credential validation uses `DsmAdmcWrapper.execute_silent()` — the command string and credentials are never written to any log handler, and the credentials reach `dsmadmc` only through a per-call `-CREDENTIALSFILE` (never `-ID=` / `-PA=`). Because IBM does not allow `-CREDENTIALSFILE` for MFA administrators, an MFA-configured account **fails verification** exactly like a wrong password (same generic message, same rate-limit accounting); no account-enumeration signal is added.
2. **Ephemeral In-Memory Lease & Lifecycle (AUD-08)**: The session lease retains the verified password in-memory for delegated command execution. Sliding inactivity expiration is evaluated using monotonic time (`time.monotonic()`) to eliminate clock drift vulnerabilities. `SessionLease.password` is dereferenced and set to `None` on every removal path — explicit `revoke_session()`, inactivity/absolute TTL expiry in `get_session()`, bulk `cleanup_expired()`, and `clear()` at shutdown. *(Note: Because Python strings are immutable, setting `password = None` clears object references but cannot guarantee in-place C-level memory zeroization).*
3. **Execution Credential Safety (CRED-2)**: Delegated credentials cannot use the `dsm.sys` stash. For each tool call the wrapper writes `current_execution_credentials` to a per-call, owner-only (`0600`, `O_EXCL`) file inside a private `0700` directory (`SP_MCP_CRED_DIR`, tmpfs where available), passes only `-CREDENTIALSFILE=<path>` to `dsmadmc`, and removes the file in a `finally` block on success, failure and timeout. No ID or password appears in argv, so `/proc/<pid>/cmdline` and `ps` expose nothing. Design and open items: [`security-identity-credentials.md`](security-identity-credentials.md) and [`impl-security-identity-credentials.md`](../implement/impl-security-identity-credentials.md) CRED-2. The former `-PA=` path, the `SP_MCP_ALLOW_ARGV_PASSWORD` opt-in and `SP_MCP_DELIVERY_MODE` are removed. Host-level hardening (`hidepid=2`, dedicated host) is optional defence in depth, not the control.
4. **ContextVar Scope & Truthiness Invariant (DAUTH-10)**: `current_execution_credentials` holds `(username, password)` strictly for the duration of the tool execution and is reset to `None` (never truthy `(None, None)`) inside a guaranteed `finally` block in `mcp_factory.handle_call_tool()`.
5. **Target-server binding (DAUTH-7):** `_check_session_target_server()` validates `SessionLease.target_server` against `config.server_address` immediately after privilege confirmation. Mismatched sessions are rejected with `AUTHORIZATION_DENIED`; single-server deployments (no `target_server` set) are unaffected.
6. **Explicit Logout**: The `logout_session` tool (`required_privilege: any`) allows users to explicitly revoke their session before TTL expiry. In network mode, `logout_session` enforces that the requesting caller's OIDC subject matches the lease's `oidc_subject` before revoking. Both outcomes are specified: revocation succeeds (`success: true`, credentials cleared, context variables reset), or the lease no longer exists / has expired between lookup and revoke (`success: false`, "not found or already expired"). A caller attempting to revoke another connection's session receives `AUTHORIZATION_DENIED`.

---

## 5. Security & Forensic Alignment

### 5.1 Dual-Identity Compound Audit Trail (NR-1 & POL-4)

To prevent forensic attribution collapse and non-repudiation failures in multi-tenant environments (`DAUTH-10`), the server enforces a **compound audit trail** binding both the calling OIDC identity and the delegated Storage Protect administrator ID:

1. **Dual Attribution Capture**:
   * `oidc_user`: The authenticated OIDC subject (`request.state.mcp_subject`), immutable across the network session.
   * `sp_admin`: The IBM Storage Protect administrator username (`session.username`) whose delegated credentials execute the command.
2. **Activity Log Correlation Format**:
   All mutating commands executed in dynamic authentication mode emit a structured compound audit record to the IBM Storage Protect Activity Log via `DEFINE SCRATCHPADENTRY`. Audit strings are strictly sanitized (double quotes stripped, length capped at 250 characters) to prevent command injection:
   ```
   DEFINE SCRATCHPADENTRY MCP_AUDIT <tool> <corr> LINE=1 DATA="MCP_AUDIT oidc_user=bob_oidc sp_admin=admin_alice tool=delete_node priv=policy corr=e8f7a192b0c3"
   ```
3. **Forensic Guarantees**:
   * If User Bob (`bob_oidc`) invokes an MCP tool using Alice's delegated SP lease (`admin_alice`), the audit record irrevocably binds both principals, making unauthorized delegation or rogue actions instantly discoverable in forensic reviews.
   * In single-tenant `stdio` mode where no OIDC token is present, `oidc_user` defaults to `stdio` or `local`, preserving the dual-parameter structure.
   * Under strict audit fail-closed mode (`SP_MCP_STRICT_AUDIT=1` / `NR-4`), failure to write this compound entry immediately aborts the tool execution.

### 5.2 Native Lockout Protection (POL-3) & Application-Layer Throttling
1. **Server-Side Lockout**: Authentication attempts directly exercise the IBM Storage Protect authentication engine. Failed attempts increment the administrator's failed sign-on counter on the SP server, preserving native brute-force protection (`SET INVALIDPWLIMIT`).
2. **Application Throttling**: In dynamic auth mode over network transports, `authenticate_session` implements an in-memory sliding-window rate limiter to defend against credential brute-forcing independently of SP server settings: at most 5 failed attempts per 60 seconds for each (connection, username) pair and 20 failed attempts per 60 seconds per connection, with the tracking table bounded at 1024 keys (`commands/system/auth.py`). The limiter protects the MCP layer only; `SET INVALIDPWLIMIT` remains the server-side lockout control.
3. **Interactive Chat Security Warning**: When human administrators provide passwords in interactive AI chats, credentials reside temporarily within the conversational context window of the LLM. Deployments must advise users of this operational risk and enforce short-lived session leases.

---

## 6. Cross-References

* Analysis Document: [`docs/analysis/security-dynamic-authn-analysis.md`](../analysis/security-dynamic-authn-analysis.md)
* Implementation Specification: [`docs/implement/impl-security-dynamic-authn.md`](../implement/impl-security-dynamic-authn.md)
* Identity & Credentials Design: [`docs/design/security-identity-credentials.md`](security-identity-credentials.md)
* Integrations Design: [`docs/design/security-integrations.md`](security-integrations.md)
* Non-Repudiation Design: [`docs/design/security-non-repudiation.md`](security-non-repudiation.md)
* Access Management Design: [`docs/design/security-access.md`](security-access.md)
* Policy Management Design: [`docs/design/security-policy.md`](security-policy.md)
* Traceability Matrix: [`docs/traceability/traceability-matrix.md`](../traceability/traceability-matrix.md)
