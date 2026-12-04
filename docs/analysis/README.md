# Analysis

Security design analysis and audit findings for the IBM Storage Protect MCP Server.

---

## Documents

| Document | Description |
|---|---|
| [`security-design-analysis.md`](security-design-analysis.md) | Comprehensive security architecture and active controls analysis across six domains: Network Security, Identity & Credentials, Access Management, Policy Management, Secure Integrations, Non-Repudiation & Forensics, and Dynamic Authentication with Multi-Client Isolation. Validated by 259 automated security regression tests (431 tests overall). |
| [`code-recommendations.md`](code-recommendations.md) | Source-code change recommendations (C-1 … C-15) for the outstanding and partially resolved findings in [`verification-report.md`](verification-report.md) and every item in [`code-analysis.md`](code-analysis.md): SSE stream-ownership binding, single privilege hierarchy and explicit transport, shared privilege parser, per-tool credential binding, default-deny `is_read_only`, SEC-INJECT coverage, argv-password handling, lazy logging, broken micro-server entry points, dynamic-auth hardening, wrapper de-duplication, tool-description drift, servermon argument handling and regression tests for already-resolved items. Includes a coverage matrix against `code-analysis.md` (with stale claims called out), test impacts, implementation order and live-server open items. |
| [`code-analysis.md`](code-analysis.md) | Original code and security review (15 findings, historical snapshot taken against a 141-test tree). All findings are now resolved in source; see the verification report. |
| [`verification-report.md`](verification-report.md) | Per-finding verification of `code-analysis.md` against the current source and tests (re-verified 2026-12-03): 15/15 resolved (finding 9 / CRED-2 confirmed on a real `dsmadmc`), environment caveat on the `mcp` pin, and open items carried forward (G-2 policy). |
| [`design-recommendations.md`](design-recommendations.md) | Design-document change recommendations (R-1 … R-9) for the same findings. Historical; R-6 is superseded by the CRED-2 redesign. |
| [`security-dynamic-authn-analysis.md`](security-dynamic-authn-analysis.md) | Dynamic & delegated user authentication design analysis — challenge-response workflow, stateful session verification, structured authentication challenge schema, zero-trace credential validation, privilege enforcement, target-server binding (DAUTH-7), credential-lifecycle zeroing (AUD-08), multi-client transport isolation (DAUTH-10), and dual-identity compound audit trails (POL-4 / NR-1). |

---

## Summary

The analysis covers the following security domains:

| Domain | Controls | Status |
|---|---|---|
| Network Security | `SESSIONSECURITY=STRICT` validation, SSH Ed25519 key auth, TLS 1.2/1.3 | ✅ 0 open gaps |
| Identity & Credentials | 5-tier service accounts, POSIX `0600` `.env` enforcement, per-call `-CREDENTIALSFILE` delivery (CRED-2), password stash support | ✅ CRED-2 implemented; real-`dsmadmc` behaviour confirmed (O-4b–O-4e) |
| Access Management | Per-tool privilege gate, self-narrowing tool registry, `sudo` execution | ✅ 0 open gaps |
| Policy Management | Command approval workflow, `MINPWLENGTH` pre-validation, ACTLOG audit attribution | ✅ 0 open gaps |
| Secure Integrations | OAuth 2.1 / OIDC bearer auth, HTTP TLS enforcement, keyring secret resolution | ✅ 0 open gaps |
| Dynamic Auth & Multi-Client Isolation | Ephemeral challenge-response, zero-trace verification, transport & OIDC subject binding (DAUTH-10), anti-IDOR checks, compound dual attribution | ✅ 0 open gaps |

**Open items outside the domain table** (details in [`verification-report.md`](verification-report.md) and [`code-recommendations.md`](code-recommendations.md) §15): No engineering gap remains open: G-9 / CRED-2 is closed (O-4b–O-4e confirmed on a real `dsmadmc`); G-2 is a documented policy decision and G-10 an accepted limitation. G-1, G-3 to G-9 are resolved (431 tests pass; `mcp` pinned to `>=2.3.0,<2.4.0`).

---

## Cross-References

- Security design specs: [`../design/`](../design/)
- Implementation notes: [`../implement/`](../implement/)
- Traceability matrix: [`../traceability/traceability-matrix.md`](../traceability/traceability-matrix.md)
- Gap status: [`../traceability/gap-analysis.md`](../traceability/gap-analysis.md)
- IBM SP reference: [`../reference/b_srv_admin_ref_linux.pdf`](../reference/b_srv_admin_ref_linux.pdf)
