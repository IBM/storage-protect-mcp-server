# Implementation: Non-Repudiation & Forensic Auditability

* **Domain**: Non-Repudiation & Forensic Auditability
* **Status**: Partially implemented — audit correlation and fail-closed controls exist; credential-level identity binding and deployment verification remain qualified
* **Analysis reference**: [`docs/analysis/security-design-analysis.md § 7`](../analysis/security-design-analysis.md)
* **Design reference**: [`docs/design/security-non-repudiation.md`](../design/security-non-repudiation.md)
* **Gaps addressed**: NR-1, NR-2, NR-3, NR-4, NR-5
* **Files changed**: `src/sp_mcp_server/mcp_factory.py`, `src/sp_mcp_server/http_server.py`, `tests/test_sec_audit_trail.py`

---

## 1. Overview

This document records the implemented audit controls and the remaining work required for high-assurance non-repudiation. The current scratchpad record can identify a dynamic/OIDC user, but command execution still uses the configured service-account wrapper unless and until delegated credential binding is implemented.

---

## 2. Implemented Code Changes

### 2.1 NR-1: Identity Context Propagation & Enriched Scratchpad Payload

In `src/sp_mcp_server/mcp_factory.py`, a `contextvars.ContextVar` captures the active user/subject:
```python
current_audit_user: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("current_audit_user", default=None)
```

In `src/sp_mcp_server/http_server.py`, the `OIDCBearerMiddleware` sets this context variable for the duration of the request:
```python
from .mcp_factory import current_audit_user
token_ctx = current_audit_user.set(scope["state"]["mcp_subject"])
try:
    await self.app(scope, receive, send)
finally:
    current_audit_user.reset(token_ctx)
```

In `handle_call_tool()`, the audit payload binds the user identity into the `DEFINE SCRATCHPADENTRY` message:
```python
raw_user = current_audit_user.get() or os.environ.get("SP_MCP_USER") or "local"
# Sanitize to prevent SP command syntax breakage and length exceedance
user_id = str(raw_user).replace('"', "").replace("'", "").strip()[:64]
audit_msg = (
    f"MCP_AUDIT user={user_id} "
    f"tool={name} "
    f"priv={tool_privilege} "
    f"corr={correlation_id}"
)[:250]
```

### 2.2 NR-4: Strict Fail-Closed Audit Mode & Context Cleanup

When `SP_MCP_STRICT_AUDIT=1` is set in the server environment, `handle_call_tool()` blocks execution if the SP ACTLOG scratchpad write fails. To prevent delegated credential leakage across failed audits, credential assignment is wrapped in an overarching `try...finally` block:
```python
strict_audit = os.environ.get("SP_MCP_STRICT_AUDIT", "0") == "1"
try:
    if _code != 0:
        logger.error("SECURITY [POL-4 / RG-4 / NR-4]: Audit write FAILED...")
        if strict_audit:
            raise RuntimeError(f"Strict audit failure: unable to record ACTLOG entry ({_stderr})")
    result = await asyncio.to_thread(cmd.execute, arguments or {})
finally:
    current_execution_credentials.set(None)
```

### 2.3 NR-5: ISO 8601 UTC Timestamp Formatting

In `setup_logging()` in `src/sp_mcp_server/mcp_factory.py`, formatters enforce UTC standard timestamps. `setup_logging()` is idempotent and is specified to be **called explicitly from each entry point** (after `secure_startup()`, before `create_mcp_server()`), not at module import, so that importing `mcp_factory` has no filesystem side effects. *Current source still runs `logger = setup_logging()` at import (`mcp_factory.py:278`); moving the call site is outstanding (R-8).*
```python
detailed_formatter = logging.Formatter(
    '%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s',
    datefmt='%Y-%m-%dT%H:%M:%SZ'
)
detailed_formatter.converter = time.gmtime
```

---

## 3. Storage Protect Host Hardening & Forensic Retention

### 3.1 Retain Scratchpad and Activity Logs (NR-2, NR-3)
On the IBM Storage Protect Server, configure adequate audit retention windows (minimum 90 days for compliance):
```
* Set scratchpad entry retention to 90 days
SET SCRATCHPADRETENTION 90

* Set Activity Log retention to 90 days
SET ACTLOGRETENTION 90

* Enable logging receivers for file and console
ENABLE EVENTS FILE ALL
ENABLE EVENTS CONSOLE ALL
```

### 3.2 Protecting Log Files on Host (NR-2)
Ensure `/var/log/ibm-sp-mcp-server` has restricted access and optionally set append-only file attributes on Linux:
```bash
chmod 700 /var/log/ibm-sp-mcp-server
chown -R mcp-runner:mcp-runner /var/log/ibm-sp-mcp-server

# Optional: set append-only attribute to prevent tampering (requires root)
chattr +a /var/log/ibm-sp-mcp-server/mcp-server.log
```

---

## 4. Verification & Testing

The command below is a verification procedure, not a passing-result claim. The complete test suite currently requires an installed package and declared dependencies; see [`audit-report.md`](../traceability/audit-report.md) AUD-04.

Verify non-repudiation and audit controls:
```bash
# Run security test suite including NR-1, NR-4, NR-5
.venv/bin/pytest tests/test_sec_audit_trail.py -k "TestAuditTrail"
```
