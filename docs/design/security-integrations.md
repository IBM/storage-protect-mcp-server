# Security Design: Secure Integrations

* **Domain**: Secure Integrations
* **Status**: Implemented baseline — token validation and call-time scope authorization are present
* **Implementation spec**: [`docs/implement/impl-security-integrations.md`](../implement/impl-security-integrations.md)
* **Gaps closed**: SI1, SI2, SI3, SI4, RG-5 (from [`docs/analysis/security-design-analysis.md`](../analysis/security-design-analysis.md))

---

## Overview

The integration work adds keyring-first credential resolution, secret references, OIDC bearer-token validation, HTTP TLS startup checks, and call-time enforcement of the mapped OIDC privilege.

| Change | ID | Gaps closed |
|--------|-----|-------------|
| LDAP authentication for SP service accounts (deployment runbook) | INT-1 | SI1 |
| OAuth 2.1 / OIDC HTTP/SSE transport (opt-in) | INT-2 | SI2 |
| Secrets-reference pattern in `define_connection` / `update_connection` | INT-3 | SI3 |
| `keyring`-first credential resolution in `config.py` | INT-4 | SI4 |
| TLS certificate/key presence enforced before HTTP transport binds | RG-5 | RG-5 |

---

## INT-1: LDAP Authentication for SP Service Accounts

This is a **server-side configuration change only** — no Python source code is modified.

When enabled, IBM SP delegates service account password verification to an LDAP/Active Directory server. The MCP server continues to use the same `SP_ADMIN_ID_*` / `SP_ADMIN_PASSWORD_*` environment variables, but those passwords are now the AD account passwords, governed by AD policy (automatic rotation, account disablement on HR offboarding, centralized MFA controls).

```mermaid
sequenceDiagram
    participant MCP as MCP Server (dsmadmc)
    participant SP as IBM SP Server
    participant LDAP as LDAP / Active Directory

    MCP->>SP: dsmadmc -CREDENTIALSFILE=<per-call 0600 file> QUERY STATUS
    SP->>LDAP: LDAP BIND: mcp-svc-system + <ad-password> (TLS, port 636)
    LDAP-->>SP: Bind OK
    SP-->>MCP: authenticated
```

Deployment steps are documented in [`docs/implement/impl-security-integrations.md § INT-1`](../implement/impl-security-integrations.md).

---

## INT-2: OAuth 2.1 / OIDC HTTP/SSE Transport

The default stdio transport is local-only and has no client authentication. The opt-in HTTP transport (`--transport http`) wraps the MCP SSE handler in a Starlette app with OIDC bearer token middleware.

### Architecture

```mermaid
flowchart TD
    A[MCP Client] -->|Bearer token| B[OIDCBearerMiddleware]
    B --> C{token valid?}
    C -- no --> D[401 Unauthorized]
    C -- yes --> E[Extract Claims: sub, scope, exp, connection_id]
    E --> F[Populate scope user & state: mcp_subject, mcp_privilege, mcp_exp]
    F --> G[SSE Stream /mcp/sse & Guarded POST /mcp/messages]
    G --> H[SSESessionContext Registry OA-8 & StreamOwnershipRegistry DAUTH-11]
    H --> I{SP_MCP_AUTH_MODE}
    I -->|service_account| J[Dynamic Runtime Privilege & Expiration Gate OA-8]
    J --> K{time.time > active_exp?}
    K -- yes --> L[AUTHENTICATION_REQUIRED: Token Expired]
    K -- no --> M{_privilege_satisfies active_privilege, tool_priv?}
    M -- no --> N[AUTHORIZATION_DENIED: Insufficient Scope]
    M -- yes --> O[Execute Command with Service Account Credentials]
    I -->|dynamic| P[Dynamic Session Resolver DAUTH-10]
    P --> Q{Validate session.oidc_subject == mcp_subject}
    Q -- Mismatch IDOR --> R[AUTHORIZATION_DENIED: Cross-Client Bleed Blocked]
    Q -- Match --> S[Execute with Delegated SP Credentials]
    S --> T[Compound Audit: oidc_user=sub sp_admin=username]
    O --> U[Compound Audit: user=mcp_subject tool=tool corr=uuid]
```

### Context Propagation to Dynamic Session Management (DAUTH-10)

When the HTTP transport is deployed alongside Dynamic Authentication (`SP_MCP_AUTH_MODE=dynamic`), the OIDC caller's identity and transport stream must be propagated into the dynamic authentication engine:

1. **Identity & Connection Context Injection**:
   * `OIDCBearerMiddleware` extracts the validated subject claim (`payload["sub"]`) into `request.state.mcp_subject` and injects it into the task context variable `current_audit_user`.
   * The SSE transport connection handler tracks the individual client transport stream and injects `current_connection_id`.
2. **Session Lease Binding (`DAUTH-10`)**:
   * When `authenticate_session` is invoked, the resulting `SessionLease` stores `oidc_subject = request.state.mcp_subject` and `connection_id = current_connection_id.get()`.
   * Ephemeral leases are thus cryptographically bound to the authenticated caller identity.
3. **Cross-Client Hijacking & IDOR Prevention**:
   * In `mcp_factory.py`, before any tool is executed under a dynamic lease, the interceptor enforces:
     `session.oidc_subject == current_audit_user.get()`
   * Any attempt by an authenticated OIDC user to pass or resolve another user's session ID returns `AUTHORIZATION_DENIED`, completely neutralizing cross-client session hijacking in multi-tenant environments (`DAUTH-10`).
4. **Dual-Identity Compound Audit Trail (`POL-4` / `NR-1`)**:
   * All mutating operations emit a compound audit record containing both the OIDC caller and the delegated Storage Protect administrator ID:
     `DEFINE SCRATCHPADENTRY MCP_AUDIT <tool> <corr> LINE=1 DATA="MCP_AUDIT oidc_user=<mcp_subject> sp_admin=<session.username> tool=<tool> ..."`
5. **SSE Route Mounting**:
   * `SseServerTransport("messages")` mounted under Starlette's `/mcp` mount correctly advertises `/mcp/messages` to MCP clients, preventing double-prefix 404 errors (`/mcp/mcp/messages`).
6. **SSE Stream Ownership Validation on POST Messages (`DAUTH-11`)**:
   * In decoupled SSE transport architectures, incoming tool calls arrive via HTTP POST to `/mcp/messages?session_id=<UUID>` while the MCP server reader loop executes inside the asynchronous task context established during `GET /mcp/sse`.
   * **Deterministic Stream ID Derivation**: The stream UUID is captured from the transport's `endpoint` SSE event by wrapping the ASGI `send` passed to `connect_sse()`, and registered before the event reaches the client. Snapshotting internal transport dictionaries is prohibited (see [`security-dynamic-authn.md` §2.2](security-dynamic-authn.md)).
   * **Register-Once Ownership**: `StreamOwnershipRegistry` rejects any second registration for an existing stream id, whether by the same or a different subject.
   * **Fail-Closed Ingress Guard**: The message intake handler (`guarded_post_messages`) inspects incoming POSTs. If `session_id` is missing, unknown in the registry, or owned by a different subject, the request is immediately rejected with **HTTP 403 Forbidden** and JSON-RPC error payload (`code: -32001, message: "Forbidden: stream does not belong to authenticated user"`), preventing foreign command injection before the payload can enter the stream queue.
7. **Per-Message SSE Privilege & Expiration Enforcement (`OA-8`)**:
   * **The Asynchronous Context Disconnect**: In Starlette and AnyIO SSE transports, `handle_sse` creates a long-lived worker task running `mcp_server.run()`, capturing the initial connection's `ContextVar`s (e.g. `mcp:system`). When subsequent `POST /mcp/messages?session_id=<UUID>` requests arrive, incoming tool calls are placed on an in-memory AnyIO queue and executed by the worker task in the **initial `GET` request's task context**, bypassing the `POST` request's validated scopes and expiry.
   * **Live Session Context Synchronization**: Control **`OA-8`** eliminates this disconnect via a thread-safe `SSESessionContext` registry (`_sse_session_contexts`) in `http_server.py`.
   * **ASGI `scope["user"]` Integration**: `OIDCBearerMiddleware` populates `scope["state"]` (`mcp_subject`, `mcp_privilege`, `mcp_exp`) for the ingress guard, and populates `scope["user"]` with an SDK `AuthenticatedUser` so the MCP Python SDK's native session-owner check engages. A plain `dict` in `scope["user"]` does **not** engage that check.
   * **Stream Ingress Synchronization**: `guarded_post_messages` validates stream ownership (`owner_sub == caller_sub`) and dynamically updates the stream's `active_privilege`, `active_exp`, and `last_post_at` with incoming POST claims.
   * **Call-Time Token Expiration & Privilege Gating**: In `mcp_factory.py`, `handle_call_tool()` resolves `session_ctx = get_sse_session_context(conn_id)`:
     1. **Token Expiration Gate**: If `time.time() > session_ctx.active_exp`, tool execution is rejected with `AUTHENTICATION_REQUIRED` (`code: -32001, message: "OIDC access token has expired. Please re-authenticate."`).
     2. **Dynamic Privilege Gate**: If `effective_privilege` is missing, or `not _privilege_satisfies(session_ctx.active_privilege, tool_privilege)`, tool execution fails closed with `AUTHORIZATION_DENIED` (`code: -32001, message: "OIDC token does not have the privilege required by this tool."`).
   * This prevents in-stream privilege retention across token expirations or scope downgrades.
8. **Asynchronous & Resilient Token Validation**:
   * `OIDCBearerMiddleware` instantiates a single cached `jwt.PyJWKClient` on startup with key rotation caching enabled.
   * `get_signing_key_from_jwt()` is executed off the main event loop via `asyncio.to_thread()` to prevent blocking concurrent async requests.
   * Token decoding accepts issuer URLs with or without trailing slashes (accommodating IdPs such as Auth0).
   * Scope parsing natively handles space-delimited strings, JSON arrays, and Azure AD `scp` claims.
   * Cryptographic validation requires `PyJWT[crypto]>=2.8.0` for asymmetric algorithms (`RS256`, `ES256`).

### Token scope → privilege mapping

| OIDC scope | Privilege tier | Tools accessible |
|------------|---------------|-----------------|
| `mcp:read` | `any` | All `QUERY` / read-only tools |
| `mcp:operator` | `operator` | Operator tools + read-only tools |
| `mcp:storage` | `storage` | Storage tools + read-only tools |
| `mcp:policy` | `policy` | Policy tools + read-only tools |
| `mcp:system` | `system` | All tools |

A token carrying several scopes grants the **set** of corresponding tiers (evaluated with the shared satisfaction relation defined in `config.py`; see [`security-access.md`](security-access.md)); there is no single "highest scope" ranking.

### Activation

```bash
# Start HTTP transport with OIDC (TLS required)
SP_OIDC_ISSUER=https://login.microsoftonline.com/<tenant>/v2.0 \
SP_OIDC_AUDIENCE=sp-mcp-server \
SP_TLS_CERT=/etc/certs/sp-mcp.crt \
SP_TLS_KEY=/etc/certs/sp-mcp.key \
python3 -m sp_mcp_server.main --transport http --port 8443
```

### TLS Enforcement & Loopback Plaintext Isolation (RG-5 & NET-3)

**RG-5 (closed)**: `main.py` validates TLS certificate presence before binding the HTTP listener. Startup behaviour:

| `SP_TLS_CERT` / `SP_TLS_KEY` | `SP_MCP_ALLOW_HTTP_PLAINTEXT` | Host Bind Restriction | Result |
|------------------------------|-------------------------------|-----------------------|--------|
| Both set and files exist | (any) | `SP_MCP_HOST` or `0.0.0.0` | ✅ TLS listener started |
| Missing or file not found | not set / `0` | N/A | ❌ `sys.exit(1)` with `SECURITY [RG-5]` error |
| Missing | `1` | Strict loopback: `127.0.0.1` / `localhost` | ⚠ `ERROR` logged (`PRODUCTION UNSAFE`), plaintext HTTP started on loopback only |

`SP_MCP_ALLOW_HTTP_PLAINTEXT=1` is a last-resort escape hatch for loopback-only test deployments. The server enforces that non-loopback addresses (`0.0.0.0`, external IPs) are strictly refused when TLS is disabled, preventing plaintext network eavesdropping.

### New file: [`src/sp_mcp_server/http_server.py`](../../src/sp_mcp_server/http_server.py)

Contains `OIDCBearerMiddleware`, `create_http_app()`, and `SCOPE_PRIVILEGE_MAP`.

---

## INT-3: Secrets-Reference Pattern for Cloud Credentials

### The problem

The `define_connection` tool previously accepted raw `identity` (Access Key ID) and `password` (Secret Access Key) as plain JSON string arguments — visible in:
- The MCP tool call payload
- The MCP server log (`_execute_simple_query` logs the command)
- The `dsmadmc` process argument list

### The solution: secrets references

Arguments are now opaque references resolved at execution time:

| Reference format | Resolution |
|-----------------|-----------|
| `keyring:<key-name>` | OS credential store (macOS Keychain, Linux Secret Service) |
| `env:MY_VAR` | Environment variable read at call time |
| *(literal)* | Passed as-is (warns in log) |

```mermaid
sequenceDiagram
    participant AI as AI Agent
    participant MCP as MCP Server
    participant KR as OS Keyring
    participant SP as IBM SP Server

    AI->>MCP: define_connection {identity: "keyring:s3-prod-access-key", password: "keyring:s3-prod-secret-key", ...}
    MCP->>KR: get_password("sp-mcp-cloud-connections", "s3-prod-access-key")
    KR-->>MCP: "AKIAIOSFODNN7EXAMPLE"
    MCP->>KR: get_password("sp-mcp-cloud-connections", "s3-prod-secret-key")
    KR-->>MCP: "wJalrXUtnFEMI..."
    MCP->>SP: DEFINE CONNECTION S3_PROD CLOUDTYPE=S3 BUCKETNAME=... IDENTITY="AKIA..." PASSWORD="wJalr..." (not logged)
    SP-->>MCP: ANR0000I defined
    MCP-->>AI: Success
```

Credentials are **never logged** — `execute_silent()` was added to `DsmAdmcWrapper` for this purpose.

---

## INT-4: `keyring`-First Credential Resolution

### Resolution order in `load_config()`

```mermaid
flowchart TD
    A[load_config] --> B{SP_ADMIN_ID_SYSTEM set?}
    B -- yes --> C{keyring.get_password ibm-sp-mcp-server mcp-svc-system?}
    C -- found --> D[use keyring password]
    C -- not found --> E{SP_ADMIN_PASSWORD_SYSTEM set?}
    E -- yes --> F[use env var password\nlog debug warning]
    E -- no --> G[skip this tier]
    D & F --> H[build ModuleCredential]
    B -- no --> G
    G --> I[continue to next tier]
```

### `.env` after keyring migration

Once credentials are stored in the OS keyring, `.env` only needs account IDs:

```dotenv
# .env — no passwords stored here
TCPSERVERADDRESS=sp-server-01.example.com
SP_SERVER_PORT=1500

SP_ADMIN_ID_READONLY=mcp-svc-readonly
SP_ADMIN_ID_OPERATOR=mcp-svc-operator
SP_ADMIN_ID_STORAGE=mcp-svc-storage
SP_ADMIN_ID_POLICY=mcp-svc-policy
SP_ADMIN_ID_SYSTEM=mcp-svc-system
```

### One-time keyring population

```bash
python3 << 'EOF'
import keyring
SERVICE = "ibm-sp-mcp-server"
for account in ["mcp-svc-readonly","mcp-svc-operator","mcp-svc-storage",
                "mcp-svc-policy","mcp-svc-system"]:
    import getpass
    pwd = getpass.getpass(f"Password for {account}: ")
    keyring.set_password(SERVICE, account, pwd)
    print(f"Stored: {account}")
EOF
```

---

## Files Changed

| File | Change |
|------|--------|
| [`src/sp_mcp_server/http_server.py`](../../src/sp_mcp_server/http_server.py) | INT-2 / NR-1 / DAUTH-10: `OIDCBearerMiddleware`, `create_http_app()`, `SCOPE_PRIVILEGE_MAP`, propagates `mcp_subject` and sets `current_audit_user` / `current_connection_id` ContextVars |
| [`src/sp_mcp_server/main.py`](../../src/sp_mcp_server/main.py) | INT-2: `--transport` and `--port` arguments; uvicorn HTTP startup branch; **RG-5**: TLS cert/key validation |
| [`src/sp_mcp_server/commands/system/conn.py`](../../src/sp_mcp_server/commands/system/conn.py) | INT-3: `_resolve_secret()`, updated `DefineConnection`/`UpdateConnection` |
| [`src/sp_mcp_server/cli_wrapper.py`](../../src/sp_mcp_server/cli_wrapper.py) | INT-3: `DsmAdmcWrapper.execute_silent()` |
| [`src/sp_mcp_server/config.py`](../../src/sp_mcp_server/config.py) | INT-4: `_get_password()`, keyring-first resolution in `load_config()` |

---

## Deployment Checklist

```
INT-1 (LDAP — optional):
  [ ] Install LDAP CA cert in IBM SP key database (dsmcert.kdb)
  [ ] SET LDAPURL, SET LDAPBINDDN, SET LDAPBINDPW, SET LDAPUSERDN on SP server
  [ ] UPDATE ADMIN mcp-svc-* AUTHENTICATION=LDAP
  [ ] Verify: QUERY ADMIN mcp-svc-* FORMAT=DETAILED | grep Authentication

INT-2 (HTTP transport — optional):
  [ ] Configure SP_OIDC_ISSUER and SP_OIDC_AUDIENCE in .env
  [ ] Provide SP_TLS_CERT=/path/to/cert.crt and SP_TLS_KEY=/path/to/key.key (RG-5)
  [ ] Confirm both files exist on the server filesystem before starting
  [ ] Start with: python3 -m sp_mcp_server.main --transport http --port 8443
  [ ] Test: curl -H "Authorization: Bearer <token>" https://sp-mcp-01:8443/health
  [ ] Never set SP_MCP_ALLOW_HTTP_PLAINTEXT=1 in production (RG-5)

INT-3 (Secrets references):
  [ ] Store cloud credentials in keyring under service 'sp-mcp-cloud-connections'
  [ ] Update all define_connection / update_connection tool calls to use 'keyring:<key>'
  [ ] Verify: execute_silent is used (no raw credential strings in logs)

INT-4 (keyring):
  [ ] Install keyring backend: pip install secretstorage (Linux) or use macOS Keychain
  [ ] Populate keyring: python3 << 'EOF' (see above)
  [ ] Remove SP_ADMIN_PASSWORD_* from .env after verification
  [ ] Verify: SP_ADMIN_PASSWORD_* env vars are unset; server starts successfully
```
