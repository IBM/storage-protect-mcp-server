# Design Document Recommendations — Closing Outstanding & Partially Resolved Findings

**Input:** [`verification-report.md`](./verification-report.md) (findings 1, 2, 3, 15 outstanding; 8, 9, 11, 14 partially resolved; three low-severity items outstanding).
**Reference:** design docs in `docs/architecture`, `docs/design`, `docs/implement`; source in `src/`; IBM Storage Protect documentation; installed MCP SDK `mcp 1.30.0` (`requirements.txt` allows `mcp>=1.0.0,<2.0.0`).
**Scope:** changes to the **design documents only**. Code is cited as evidence; each recommendation says what the corrected design must state so the code can then be aligned to it.

> **Status (re-verified 2026-12-03).** The *Status* column in §1 and the "Findings worth correcting" list record the state **when this document was written** (historical). All fifteen findings of [`verification-report.md`](./verification-report.md) are now resolved in the source; the design-document edits were applied in the follow-up documentation pass (§ closing note), and R-6 was superseded by the CRED-2 redesign (per-call `-CREDENTIALSFILE`). Gaps are tracked in [`code-recommendations.md`](code-recommendations.md) §15 — G-4, G-5, G-6 and G-9 / CRED-2 are now closed; G-2 is a documented policy and G-10 an accepted limitation.

---

## 1. Summary

| # | Finding | Status | Root cause in the design docs | Primary docs to change | Priority |
|---|---------|--------|-------------------------------|------------------------|----------|
| R-1 | SSE stream-ownership race (DAUTH-11) | Outstanding | Docs require "deterministic" derivation but never say *how*; docs wrongly say a dict `scope["user"]` engages SDK ownership checks | [`security-dynamic-authn.md` §2.2](../design/security-dynamic-authn.md:85), [`impl-security-dynamic-authn.md` §4.5](../implement/impl-security-dynamic-authn.md:235), [`security-integrations.md` INT-2 items 6-7](../design/security-integrations.md:95) | P0 |
| R-2 | Startup privilege parser fails on CSV output | Outstanding | Docs describe a shared `parse_sp_privileges()` that does not exist; three inconsistent parser variants are documented/implemented | [`security-access.md` ACC-2](../design/security-access.md:44), [`impl-security-access.md` ACC-2](../implement/impl-security-access.md:184), [`architecture.md` §4](../architecture/architecture.md:115) | P0 |
| R-3 | CRED-1 per-tool credentials never applied; `credential_for` walks the wrong way | Outstanding | Docs claim per-tool wrapper binding (false) and define a linear hierarchy that contradicts the orthogonal satisfies-table | [`security-identity-credentials.md`](../design/security-identity-credentials.md:28), [`impl-security-identity-credentials.md` CRED-1](../implement/impl-security-identity-credentials.md:28), [`security-access.md`](../design/security-access.md:26) | P0 |
| R-4 | Substring-based `is_read_only` | Outstanding | Design already says explicit `False` default; code and architecture doc disagree; offline/servermon bases not covered | [`architecture.md` §7.4, §8](../architecture/architecture.md:261), [`security-access.md`](../design/security-access.md:82) | P0 |
| R-5 | Input validation only on `node.py`, `script.py` | Partial | No design section for SEC-INJECT exists at all | New section; [`architecture.md` principle 6](../architecture/architecture.md:50) | P1 |
| R-6 | Password on `-PA=` when stash is off | Partial | Docs state delegated credentials never touch the command line; they do | [`security-dynamic-authn.md` §4.3](../design/security-dynamic-authn.md:208), [`security-identity-credentials.md`](../design/security-identity-credentials.md:96), [`architecture.md`](../architecture/architecture.md:39) | P0 |
| R-7 | Duplicate `PRIVILEGE_TIERS`, rank mismatch, dead fail-closed branch | Partial | Docs claim "harmonized" hierarchy; code has two tier tuples, a linear rank, and a `getattr(config, "transport")` that can never be `"http"` | [`security-access.md`](../design/security-access.md:70), [`impl-security-access.md`](../implement/impl-security-access.md:197) | P0 |
| R-8 | `setup_logging()` at import | Partial | Docs do not specify when logging initializes | [`architecture.md` §4, §11](../architecture/architecture.md:115) | P2 |
| R-9 | Low severity: `auth.py:327-330`, per-command timeouts, `pytest addopts` | Outstanding | No timeout design; no test-tooling policy | [`architecture.md` §7.4/§7.5/§12](../architecture/architecture.md:293), [`§13`](../architecture/architecture.md:479) | P2-P3 |

### Findings worth correcting in the verification report itself

These came out of checking the report against the code and affect how R-7 and R-6 are scoped.

1. **Finding 11 is effectively unresolved, not partial.** [`mcp_factory.py:842`](../../src/sp_mcp_server/mcp_factory.py:842) reads `getattr(config, "transport", "stdio")`, but `ServerConfig` has no `transport` field, so `transport_type` is always `"stdio"` and the fail-closed branch at lines 843-848 is dead code. The transport is only known to `main.py` (`args.transport`, [`main.py:99`](../../src/sp_mcp_server/main.py:99)). Fail-closed behaviour on HTTP/SSE currently depends solely on `SSESessionContext` being populated.
2. **Finding 9: macro mode does not carry the password.** In [`cli_wrapper.py:228-239`](../../src/sp_mcp_server/cli_wrapper.py:228) the `-MACRO=` branch writes only the command into the macro file and adds no `-PA=`. The password is therefore not on the command line, but it is also not supplied at all. Only the macro-creation failure fallback (line 242) and the default `else` branch (line 246) use `-PA=`. Whether this mode authenticates anywhere other than a stash setup has not been demonstrated.
3. **Finding 15 has a concrete misclassification.** `withdraw_pending_command` ([`approval.py:115-154`](../../src/sp_mcp_server/commands/operations/approval.py:115)) issues `WITHDRAW PENDINGCMD` but, because its `required_privilege` is `"any"`, `is_read_only` returns `True` and the tool is exposed in `--mode read-only`. Conversely `query_offline_db_space` and `query_offline_log` are classified read-only only by name prefix (and `BaseOfflineCommand` has no `is_read_only` or `tool_type` at all, so [`mcp_factory.py:688`](../../src/sp_mcp_server/mcp_factory.py:688) defaults them to `"read-only"`).
4. **Low-severity `auth.py:327-330` could not be confirmed.** Lines 327-330 are the "not found or already expired" return that is reachable when `revoke_session()` returns `False` (the `if revoked:` block above returns first). See §10a.

---

## 2. R-1 — SSE stream-ownership race (DAUTH-11)

### 2.1 Evidence

* [`http_server.py:360-373`](../../src/sp_mcp_server/http_server.py:360) takes a snapshot `before_keys = set(sse_transport._read_stream_writers.keys())` before `connect_sse`, then diffs inside the `async with`. Entering `connect_sse` awaits (request validation, response task start). Any other connection that registers in that window appears in this handler's `new_keys`, so handler A registers connection B's stream under A's subject. Because `record_stream_owner` ([`http_server.py:57-97`](../../src/sp_mcp_server/http_server.py:57)) is first-writer-wins for *different* subjects, B's own registration is then refused, and A can POST into B's stream, whose tool calls execute in B's task context.
* [`record_stream_owner`](../../src/sp_mcp_server/http_server.py:73) only blocks reassignment when the subject differs, so the same subject can overwrite its own entry (and the context record is always replaced at lines 95-96).
* If `new_keys` is empty the handler continues without registering ([`http_server.py:375`](../../src/sp_mcp_server/http_server.py:375)); the POST guard still fails closed (lines 426-447), but the stream runs unowned.
* The SDK already has native ownership binding: `SseServerTransport._session_owners` is populated in `connect_sse` only when `isinstance(scope["user"], AuthenticatedUser)` (mcp 1.30.0 `server/sse.py:164-166`), and `handle_post_message` compares requestor with owner and returns 404 on mismatch (`:272-277`). [`OIDCBearerMiddleware`](../../src/sp_mcp_server/http_server.py:294) sets `scope["user"]` to a plain `dict`, so both sides are `None`, they compare equal, and the native check is never engaged.
* The session UUID is created inside `connect_sse` (`session_id = uuid4()`, `:163`) and surfaced to the client only as `?session_id=<hex>` in the `endpoint` SSE event (`:183-190`). A caller cannot obtain it without intercepting that event or overriding `connect_sse`.

### 2.2 What the docs say today and why it is insufficient

| Doc | Text | Problem |
|-----|------|---------|
| [`security-dynamic-authn.md:91`](../design/security-dynamic-authn.md:91) | "derived directly and deterministically from the underlying transport (e.g. from the endpoint URL event ...)" | Direction is right but gives no mechanism, and the code does the opposite. |
| [`security-dynamic-authn.md:93`](../design/security-dynamic-authn.md:93) | "refused ... to a different caller" | Immutability is only enforced across *different* subjects. |
| [`impl-security-dynamic-authn.md:239`](../implement/impl-security-dynamic-authn.md:239) | "If `conn_id` is already registered, the registry rejects overwriting" | Not what the code does for the same subject. |
| [`security-integrations.md:103`](../design/security-integrations.md:103) | "`OIDCBearerMiddleware` populates ASGI-standard `scope["user"] = {...}` so native MCP Python SDK session ownership checks function properly" | Incorrect: the SDK check requires an `AuthenticatedUser` instance. |
| [`impl-security-dynamic-authn.md:311-315`](../implement/impl-security-dynamic-authn.md:311) | `test_sse_cross_user_post_rejected_with_403`, `test_sse_legitimate_post_accepted_with_202` marked "Spec Defined" | No concurrency test; nothing exercises the race. |

### 2.3 Recommended design change

**Design decision.** Stream ownership is established from the transport's own identifier, synchronously, *before* the client can learn the POST URL. Two complementary mechanisms, with the first mandatory:

1. **Endpoint-event capture (mandatory).** `handle_sse` wraps the ASGI `send` callable passed to `connect_sse`. The wrapper inspects outgoing `http.response.body` chunks until it sees the `endpoint` SSE event, parses `session_id` from its `data:` line, calls the registry, and only then forwards the chunk to the client. Because the client cannot POST before it receives that chunk, ownership is always registered first and no diff of private dictionaries is needed.
2. **SDK-native binding (defence in depth).** The middleware additionally stores an `AuthenticatedUser` (built from an `AccessToken` carrying `client_id`, `scopes`, `expires_at`, `subject`=`sub`, and `claims` with `iss`) in `scope["user"]`, so the SDK's own `_session_owners` check also rejects mismatched callers with 404. The `subject` attribute exists in mcp 1.30.0; the design must state a minimum SDK version and the dependency pin in `requirements*.txt` must be raised to it (the current `>=1.0.0` floor does not guarantee the feature). The existing dict contents remain available via `scope["state"]` (`mcp_subject`, `mcp_privilege`, `mcp_exp`), which is what the guard already reads.

**Registry semantics.** `StreamOwnershipRegistry` becomes **register-once**: any second registration for an existing stream id (same or different subject) is refused and logged; the handler then closes the stream. A stream that cannot be registered is never served (`handle_sse` aborts before `mcp_server.run`).

### 2.4 Replacement text

**[`security-dynamic-authn.md`](../design/security-dynamic-authn.md:90) §2.2, replace item 1 (lines 90-93) with:**

```markdown
1. **Deterministic, Race-Free Stream Ownership Registration:**
   * The stream identifier is the `session_id` that `SseServerTransport.connect_sse()` generates and advertises in the `endpoint` SSE event. `handle_sse` wraps the ASGI `send` it passes to `connect_sse()`, parses `session_id` from the first `endpoint` event, and registers the owner **before** forwarding that event to the client. Because the client cannot POST until it has received the endpoint URL, ownership is guaranteed to exist before the first POST can arrive.
   * Snapshotting or diffing private transport state (`_read_stream_writers`) is prohibited: the diff spans `await` points and under concurrent connections can attribute another connection's stream to the wrong caller.
   * If no `endpoint` event is observed, or registration fails, the handler closes the connection and never starts `mcp_server.run()` (fail closed).
   * `StreamOwnershipRegistry` is **register-once**: a second registration for an existing stream id is refused and logged as a security violation, regardless of whether the subject is the same or different. Client-controlled query parameters (`?session_id=`) are never an input to registration.
   * Defence in depth: `OIDCBearerMiddleware` also populates `scope["user"]` with an SDK `AuthenticatedUser` (client id, issuer, `sub`), which activates the SDK's own session-owner check (`SseServerTransport._session_owners`; mismatch answers 404). A plain `dict` in `scope["user"]` does **not** engage that check. This requires an MCP SDK release that provides `AuthorizationContext.subject`; the minimum version is pinned in the dependency files.
```

**[`impl-security-dynamic-authn.md`](../implement/impl-security-dynamic-authn.md:238) §4.5, replace items 1-2 (lines 238-239) with:**

```markdown
1. **Deterministic Stream ID Extraction**: `handle_sse` passes `connect_sse()` a wrapped `send`. The wrapper buffers `http.response.body` chunks until the SSE `endpoint` event is complete, extracts `session_id` from `data: <path>?session_id=<hex>`, calls `record_stream_owner()`, and only then forwards the chunk. `current_connection_id` is set from the same value. No access to `_read_stream_writers` is permitted.
2. **Ownership Registration (register-once)**: `record_stream_owner(conn_id, caller_sub, ...)` returns `False` and logs `SECURITY` if `conn_id` is already present (same or different subject). `handle_sse` treats `False`, or a missing `endpoint` event, as fatal for that connection.
```

**[`security-integrations.md`](../design/security-integrations.md:97) INT-2:** replace item 6's bullets 2-3 (lines 97-98) with a pointer to the §2.2 text above, and correct line 103 to: "`OIDCBearerMiddleware` populates `scope["state"]` (`mcp_subject`, `mcp_privilege`, `mcp_exp`) for the guard and populates `scope["user"]` with an SDK `AuthenticatedUser` so native session-owner checks engage. A plain dict does not."

**[`impl-security-dynamic-authn.md`](../implement/impl-security-dynamic-authn.md:311) §6, add rows and change status:**

| Test | Objective |
|------|-----------|
| `test_sse_concurrent_connects_register_distinct_owners` | N parallel authenticated `GET /mcp/sse` from distinct subjects (barrier-synchronised); every stream is owned by its own subject, none by another. This is the regression test for the race. |
| `test_sse_owner_registered_before_endpoint_event_delivered` | Owner exists in the registry at the moment the `endpoint` chunk reaches the client's `send`. |
| `test_record_stream_owner_rejects_same_subject_reregistration` | Second registration of one id returns `False`, even for the same subject. |
| `test_sse_missing_endpoint_event_closes_stream` | Fail-closed when no id is captured. |
| `test_sdk_native_owner_check_returns_404` | With an `AuthenticatedUser` in `scope["user"]`, a POST by a different principal gets 404 from the SDK even if the guard is bypassed. |

Move the existing four "Spec Defined" DAUTH-11 / stdio rows to ✅ only once they exist as tests. [`traceability-matrix.md:118`](../traceability/traceability-matrix.md:118) lists DAUTH-11 as "Implemented & Tested"; change to "Partially Implemented" until the race test passes.

**Note for the test design:** existing tests that reach into `transport._read_stream_writers` must be rewritten against the public behaviour (POST outcome) because the design now forbids that access.

---

## 3. R-2 — Startup privilege parser (ACC-2)

### 3.1 Evidence

Three parsers exist, with three different column assumptions:

| Location | Method | System | Policy / Storage / Operator | "INCLUDED WITH SYSTEM" |
|----------|--------|--------|------------------------------|------------------------|
| [`mcp_factory.py:441-477`](../../src/sp_mcp_server/mcp_factory.py:441) `_parse_sp_privilege` | `tokens[9]`, requires `len >= 13` | 9 | 10 / 11 / 12 | ignored |
| [`commands/system/auth.py:26`](../../src/sp_mcp_server/commands/system/auth.py:26) `_parse_privileges` | `fields[5]` | 5 | 10 / 11 / 12 | honoured |
| [`impl-security-access.md:211-245`](../implement/impl-security-access.md:211) | `fields[5]` | 5 | 10 / 11 / 12 | honoured |
| [`mcp_factory.py:368-375`](../../src/sp_mcp_server/mcp_factory.py:368) comment | documents `9:system_priv ... 23:session_security` | 9 | 10 / 11 / 12 | n/a |

Both code parsers cannot be right; `auth.py` additionally contains `system_field == "YES" or "INCLUDED WITH SYSTEM" in policy_field`, i.e. it infers system from the policy column. Fixtures only cover verbose output ([`tests/fixtures.py:99-101`](../../tests/fixtures.py:99), [`tests/test_sec_startup.py:201-211`](../../tests/test_sec_startup.py:201)); no real `-DATAONLY=YES -COMMAdelimited` capture exists in the repository. The IBM `QUERY ADMIN FORMAT=DETAILED` field list begins `Administrator Name, Last Access Date/Time, Days Since Last Access, Password Set Date/Time, Days Since Password Set, Invalid Sign-on Count, Locked?, Contact, System Privilege, Policy Privilege, Storage Privilege, Operator Privilege, Client Access Privilege, Client Owner Privilege, Command Approver, ...`. Counted from zero this places *System Privilege* at index 8, which agrees with neither parser. Real column order of the CSV rendering must be taken from a live server, not inferred.

The docs additionally reference a function that does not exist: [`security-access.md:55`](../design/security-access.md:55) and `:67` (`parse_sp_privileges()`), [`gap-analysis.md:103`](../traceability/gap-analysis.md:103). In `src/`, only `_parse_sp_privilege` (factory) and `_parse_privileges` (auth) exist.

The design also contradicts itself on semantics: the one-tier return value ("broadest tier") loses information that matters, because `policy` and `storage` are orthogonal ([`security-access.md:80`](../design/security-access.md:80)) and an admin may hold both. `_parse_sp_privilege` returns only the first match (`system`, else `policy`, else `storage`, else `operator`), so a storage+operator admin registers storage tools but not operator tools.

### 3.2 Recommended design change

1. **One parser, one module, returns a set.** Specify a single shared function (for example `parse_sp_privileges(stdout) -> frozenset[str]` in a new `privileges.py`, or in `config.py`) used by `mcp_factory._validate_session_security` / ACC-2 and by `authenticate_session`. Remove the two private copies. The set is then expanded with the satisfies table; "system implies all" is applied in exactly one place.
2. **Do not depend on column positions.** Preferred, position-independent source of truth: query the `ADMINS` table:
   `SELECT admin_name, system_priv, policy_priv, storage_priv, operator_priv FROM admins WHERE upper(admin_name)=upper('<id>')`.
   IBM documents `system_priv`, `policy_priv` and `storage_priv` columns in `ADMINS` and `SELECT` is available to any administrator. `operator_priv` was not found in the IBM pages reviewed and **must be confirmed** (`SELECT * FROM admins` or `SELECT colname FROM columns WHERE tabname='ADMINS'` on a live server) before the design commits to it. Output is a fixed-order CSV driven by the select list, so the index problem disappears. The admin id is already validated by `validate_sp_identifier` (see R-5), so the query is not an injection vector.
3. **Fallback.** If the `SELECT` form is unavailable, the parser must key on the header/labels of `FORMAT=DETAILED` output (`System Privilege:`), not indexes, and must treat anything it cannot parse as `{"any"}` and log a startup warning that the account was parsed as least-privileged (never silently `system`).
4. **"INCLUDED WITH SYSTEM"** is a *value* SP prints for policy/storage/operator when the admin holds system. The design must state the rule once: a value of `YES` or `INCLUDED WITH SYSTEM` grants that class; `system` is granted only by the System column being `YES`.
5. **Fixtures.** Add the requirement that tests include captured real output for: system admin, policy-only, storage-only, operator-only, storage+operator, `any` (no classes), and a locked admin, in both verbose and `-DATAONLY=YES -COMMAdelimited` form, with the SP server version recorded in the fixture header. A table-driven test runs every fixture through the single parser.

### 3.3 Replacement text

**[`security-access.md`](../design/security-access.md:66) ACC-2 invariant 1 (line 67), replace with:**

```markdown
1. **Single Shared, Position-Independent Parsing**: Startup privilege detection and `authenticate_session` both call one function, `parse_sp_privileges()`, which returns the **set** of privilege classes the administrator holds. It reads the `ADMINS` table (`SELECT admin_name, system_priv, policy_priv, storage_priv, operator_priv FROM admins WHERE ...`), whose column order is fixed by the select list, rather than indexing into `QUERY ADMIN` CSV output. If only `FORMAT=DETAILED` output is available, the parser keys on field labels, never on column indexes. A value of `YES` or `INCLUDED WITH SYSTEM` grants the class; `system` is granted only by the System column. Output that cannot be parsed yields `{"any"}` and a startup warning; it never yields a higher tier. No other module may implement its own privilege parsing.
```

Update the flowchart node `G` (line 55) to `G[parse_sp_privileges: SELECT FROM ADMINS → set of classes]`, and fix the table at [lines 36-42] so `policy` and `storage` are described as orthogonal (see R-7).

**[`impl-security-access.md`](../implement/impl-security-access.md:211) ACC-2:** replace the `_parse_sp_privilege` listing (lines 211-245) with the shared function's specification (signature, returns `frozenset`, label-based fallback, table-driven test) and delete the `fields[5]`/`[10..12]` block. Replace the import at line 640 (`from ... import _PRIVILEGE_SATISFIES, _parse_sp_privilege`) accordingly.

**[`architecture.md`](../architecture/architecture.md:151) §4:** change line 151 to `Factory->>Factory: parse_sp_privileges() -> {classes}` and line 72 (factory component box) likewise.

**[`impl-security-access.md:268`](../implement/impl-security-access.md:268):** the startup flow uses `credential_for("system")` to run the discovery query. State explicitly that this makes the *service account's own* privilege the one parsed, and that with per-tier credentials (R-3) discovery is run for each configured tier account.

**Verification criteria:** the parser test matrix above passes; startup against a real system-class service account registers all tools; a CI check greps `src/` for a second definition of the parser.

---

## 4. R-3 — CRED-1: per-tool credentials never applied

### 4.1 Evidence

* [`DsmAdmcWrapper.__init__(config, privilege="system")`](../../src/sp_mcp_server/cli_wrapper.py:69) stores one privilege; [`create_mcp_server`](../../src/sp_mcp_server/mcp_factory.py:608) builds exactly one wrapper, and [`inst = obj(admc_cli)`](../../src/sp_mcp_server/mcp_factory.py:668) hands it to every command. `execute` resolves `credential_for(self._privilege)` ([`cli_wrapper.py:95`](../../src/sp_mcp_server/cli_wrapper.py:95)). No call passes a per-command tier, so every tool runs as the system account.
* [`security-identity-credentials.md:64`](../design/security-identity-credentials.md:64): "`mcp_factory.py` binds each tool instance to a `DsmAdmcWrapper` configured with the tool's specific `required_privilege`." This is not implemented.
* [`config.py:54-80`](../../src/sp_mcp_server/config.py:54) `credential_for` iterates `PRIVILEGE_TIERS[req_idx:]` (upwards along `any < operator < storage < policy < system`). Results with the current code:

| Configured | Requested | Returns | Correct? |
|------------|-----------|---------|----------|
| `any` | `system` | `None` | yes |
| `system` | `any` | system (broader, but no narrower exists) | acceptable, see below |
| `policy` | `storage` | `policy` account | **no**: policy does not satisfy storage ([`_PRIVILEGE_SATISFIES`](../../src/sp_mcp_server/mcp_factory.py:432)) |
| `storage` | `policy` | `None` | yes |
| `any` + `system` | `operator` | `system` | acceptable: no `operator` account is configured, so the only satisfying account is returned |

The upward walk is built on the linear order, while the rest of the design (and `_PRIVILEGE_SATISFIES`) treats `policy`, `storage` and `operator` as orthogonal, each satisfying only itself and `any`. The linear order therefore hands a policy credential to a storage-tier tool. The docs repeat the linear model in four places: [`security-identity-credentials.md:51-62`](../design/security-identity-credentials.md:51), [`impl-security-identity-credentials.md:82-104`](../implement/impl-security-identity-credentials.md:82) (upward-walk docstring and code), [`architecture.md:30`](../architecture/architecture.md:30), and [`gap-analysis.md:103`](../traceability/gap-analysis.md:103).

### 4.2 Recommended design change

**Hierarchy model (applies to R-3 and R-7).** Define **one** satisfaction relation, stored once in `config.py`, and derive everything from it:

```
satisfies(account_tier, required_tier):
    account_tier == "system"            -> True for every required_tier
    required_tier == "any"              -> True for every account_tier
    otherwise                           -> account_tier == required_tier
```

`credential_for(required)` returns, among configured accounts whose tier satisfies `required`, the **narrowest**, using this preference order: exact tier, then `any` is never preferred over the exact tier, then `system` last. Concretely: exact tier match if configured; otherwise, for required `any`, the narrowest configured of `any, operator, storage, policy` (by that order), otherwise `system`; otherwise the legacy single credential (treated as `system` with the existing warning); otherwise `None`. A required `policy`/`storage`/`operator` tier is never satisfied by a different non-system tier.

**Per-tool binding.** The factory must stop sharing one wrapper. Two acceptable designs; the doc should pick one:

* **(A, preferred) Privilege resolved per call.** `BaseCommand` carries `required_privilege`; the CLI wrapper methods used by commands accept (or look up from the calling command) the tier, so `credential_for(cmd.required_privilege)` is evaluated on each execution. `DsmAdmcWrapper` keeps its constructor default only for infrastructure calls (startup discovery).
* **(B) Wrapper per tier.** `create_mcp_server` builds one `DsmAdmcWrapper(config, privilege=tier)` per distinct `required_privilege` among registered tools and passes the matching one to each command.

Delegated (dynamic) execution is unchanged: `current_execution_credentials` still overrides the service credential ([`cli_wrapper.py:87-90`](../../src/sp_mcp_server/cli_wrapper.py:87)); the design must say that the per-tool selection applies to service-account mode only.

**Startup interaction.** [`_validate_session_security`](../../src/sp_mcp_server/mcp_factory.py:368) iterates `credential_for(tier)` for every tier; once the narrowest-satisfying rule is in place the same account may be returned for several tiers, so the doc must state that checks are performed per *distinct account*, not per tier.

### 4.3 Replacement text

**[`security-identity-credentials.md`](../design/security-identity-credentials.md:28) "Credential Resolution (CRED-1)":**

1. Replace the flowchart nodes `D`/`E` (lines 34-35) with: `D{Narrowest configured account whose tier satisfies the requirement?}` / `E[Return it; policy never satisfies storage or operator]`.
2. Replace lines 51-62 (hierarchy and "walks upwards") with:

```markdown
Privilege classes are **not** a single ladder. `system` satisfies every tier. `policy`, `storage` and `operator` are orthogonal: each satisfies only itself and `any`. `any` satisfies only `any`.

`credential_for(tier)` returns, from the configured accounts whose class satisfies `tier`, the narrowest one: the exact tier if configured; otherwise (for `any` only) the narrowest of `any`, `operator`, `storage`, `policy`; otherwise `system`; otherwise the legacy single credential (treated as `system`, with a migration warning); otherwise `None` and the command fails closed. A `policy` credential is never returned for a `storage` or `operator` tool, and a lower tier is never returned for a higher one.
```

3. Replace line 64 with:

```markdown
Each tool execution resolves its credential from the tool's `required_privilege` (`credential_for(required_privilege)`) at call time. A single process-wide `system` wrapper must not be shared by all tools: that would defeat per-tier service accounts. Delegated (dynamic) executions use the session's own credentials instead.
```

4. Fix the startup diagram step at line 88 (`DsmAdmcWrapper(config, privilege="system")`) to describe discovery per distinct configured account.

**[`impl-security-identity-credentials.md`](../implement/impl-security-identity-credentials.md:82) CRED-1:** replace the `credential_for` listing (lines 82-104) with the satisfy-based algorithm, add a unit-test table covering every row of the matrix in §4.1 plus `{system}` for each tier and the legacy fallback, and add an explicit "Wiring" subsection describing option A or B. Update Verification Checklist (line 515+) with: "a storage-tier tool executed with all five accounts configured runs as the storage account (assert `-ID=`)".

**[`architecture.md:30`](../architecture/architecture.md:30):** replace "searches upwards from the requested tier to `system`" with "selects the narrowest configured account whose privilege class satisfies the requested tier".

**[`gap-analysis.md:103`](../traceability/gap-analysis.md:103):** same correction; also fix the claim about `parse_sp_privileges` (R-2).

**[`traceability-matrix.md:40`](../traceability/traceability-matrix.md:40):** CRED-1 status to "Partially Implemented" until per-tool binding exists; add test `test_credential_for_*` matrix.

---

## 5. R-4 — Substring-based `is_read_only`

### 5.1 Evidence

* [`base.py:89-92`](../../src/sp_mcp_server/commands/base.py:89): `required_privilege == "any" or name.startswith("query") or "info" in name`.
* [`security-access.md:84-86`](../design/security-access.md:84) and [`impl-security-access.md:79-88`](../implement/impl-security-access.md:79) already specify the right thing (`is_read_only` defaults to `False`; read-only classes opt in). **The design is correct and the code and other docs diverge from it.**
* Contradicting documents: [`architecture.md:274-278`](../architecture/architecture.md:274) shows an example using attributes that do not exist (`name = ...`, `read_only = True`, `result.stdout`), and [`architecture.md:324-325`](../architecture/architecture.md:324) names a `read_only` flag.
* A static scan of 228 tool classes found 92 classified read-only; the non-`query*` ones are `withdraw_pending_command` (mutating, see above), `authenticate_session` and `logout_session`.
* [`BaseOfflineCommand`](../../src/sp_mcp_server/commands/base.py:179) and [`BaseServermonCommand`](../../src/sp_mcp_server/commands/base.py:232) define neither `is_read_only` nor `tool_type`; the mode filter ([`mcp_factory.py:688`](../../src/sp_mcp_server/mcp_factory.py:688)) falls back to `"read-only"` via `getattr`. That default is fail-open.

### 5.2 Recommended design change

1. **Keep the existing contract; make it complete.** The design must state that `is_read_only` is declared by each concrete class, defaults to `False`, and that the default applies to *all three* base classes. `tool_type` is derived solely from `is_read_only`, and the factory must not use a `getattr(..., "read-only")` fallback: a command lacking the attribute is treated as mutating (excluded in read-only mode).
2. **Privilege is not safety.** Add the sentence "`required_privilege == "any"` does not imply read-only; `withdraw_pending_command`, `logout_session` and `authenticate_session` are `any` and are not all read-only."
3. **Classification rule for contributors.** A tool is read-only only if every code path issues `QUERY`/`SELECT`/`SHOW`/`HELP`-class commands (see `_LOGGABLE_VERBS` at [`cli_wrapper.py:48`](../../src/sp_mcp_server/cli_wrapper.py:48)). `authenticate_session`/`logout_session` touch only server-local session state; the design must state whether read-only mode exposes them (it needs `authenticate_session` for dynamic auth) and record that as an explicit, documented exception, not a side effect of a heuristic.
4. **Enforcement outside the class.** Add a CI check: a test that instantiates every registered tool class and fails if (a) `is_read_only` is `True` and the class issues any non-query verb in its `execute` source, or (b) `is_read_only` is overridden on a class whose name does not start with `query` without a listed exception. Mapping of the 228 classes can be generated once and committed as an explicit allow-list.
5. **Mutating-tool examples to correct.** `withdraw_pending_command` → `is_read_only = False`; `query_offline_db_space` and `query_offline_log` → explicitly `True` (they are `system`-privilege but non-mutating).

### 5.3 Replacement text

**[`security-access.md`](../design/security-access.md:84) lines 84-86, append:**

```markdown
* The default applies to `BaseCommand`, `BaseOfflineCommand` and `BaseServermonCommand` alike. The tool-mode filter treats any class without an explicit `is_read_only = True` as mutating; there is no `read-only` fallback for missing attributes.
* `required_privilege == "any"` does not imply read-only (e.g. `withdraw_pending_command`). Privilege answers "who may run it"; `is_read_only` answers "does it change state".
* Each read-only declaration is covered by a CI classification test (see impl-security-access ACC-3) that rejects a read-only class whose `execute()` can emit a state-changing SP verb.
```

Fix the class diagram at lines 90-93 to show `+is_read_only() bool` rather than only `tool_type()`.

**[`impl-security-access.md`](../implement/impl-security-access.md:398) ACC-3:** add "`is_read_only` annotation" to the per-group mapping and a verification-checklist entry (line 625+): `assert not any(cls.is_read_only for cls in MUTATING_CLASSES)`.

**[`architecture.md`](../architecture/architecture.md:271) §7.4:** replace the example class with the real shape:

```python
class ExampleCommand(BaseCommand):
    @property
    def name(self) -> str: return "command_name"
    @property
    def description(self) -> str: return "Command description"
    @property
    def required_privilege(self) -> str: return "storage"   # system | policy | storage | operator | any
    @property
    def is_read_only(self) -> bool: return False            # True only for strictly read-only tools
    @property
    def args_schema(self) -> dict: ...
    def execute(self, arguments: dict) -> str:
        return self._execute_simple_query("QUERY ...")
```

and replace the `read_only=True/False` wording in §8 (lines 324-325) with `is_read_only`.

---

## 6. R-5 — Input validation (SEC-INJECT) — partially resolved

### 6.1 Evidence

* [`base.py:17-41`](../../src/sp_mcp_server/commands/base.py:17): `validate_sp_identifier` (regex `^[A-Za-z0-9_.\-]{1,64}$`) and `sanitize_sp_description`.
* Applied only in `clients/node.py` and `system/script.py`; the codebase has 231 `def execute(` definitions, the great majority interpolating arguments into command strings (for example `cmd += f" WAIT={arguments['wait']}"`, `MOVE DATA {arguments['volume_name']}`).
* **No design doc mentions SEC-INJECT.** Neither the design nor the implementation documents define the policy; only the analysis files and the code comment refer to it. Architecture principle 6 ([`architecture.md:50`](../architecture/architecture.md:50)) says "Command escaping in CLI wrappers provides defence against injection", which the code does not do (`shlex.split` is tokenisation, not validation).
* The identifier rule is too strict in one respect and too loose in another. IBM object-name rules allow `+` and `&` in names, and impose different maximum lengths per object type: 64 characters for administrators and nodes, but 30 for device classes, drives, libraries, management classes, policy domains, profiles, schedules, scripts, backup sets and storage pools. A single 64-character limit accepts names SP will reject, and rejects legitimate names containing `+`/`&`.
* The MCP SDK 1.x `call_tool` decorator validated arguments against the tool's `inputSchema` (`validate_input=True` by default in mcp 1.30.0 `server/lowlevel/server.py`) using `jsonschema`; mcp 2.x does not, so the factory calls `jsonschema.validate` itself before dispatch. `pattern`, `maxLength` and `enum` are therefore enforced before `execute()` runs. `format` is *not* enforced by default `jsonschema`, so a custom `"format": "sp-identifier"` would be silently ignored.

### 6.2 Recommended design change

Add a new section **SEC-INJECT: Command Argument Validation** to the design set (suggested home: a new subsection in [`security-policy.md`](../design/security-policy.md:29) next to POL-2 *Password Pre-Validation*, since that is the existing "validate before send" control, or a new `security-input-validation.md`; add the matching `impl-` section and a traceability row).

Required content:

1. **Threat.** Argument values are concatenated into a single `dsmadmc` command string and then re-tokenised, so whitespace, `;`, quotes, `=` or option-like tokens in a value can add parameters (`WAIT=YES`, `FORCE=YES`) or change the target object (CWE-88/CWE-78 class).
2. **Defence layers (all required):**
   * **Schema layer** (cheap, applies to every tool): every string argument that becomes an SP object name declares `pattern` and `maxLength` in `args_schema`, using constants defined once in `base.py` (for example `SP_NAME_PATTERN`, `SP_NAME_MAX = {...}`); every closed set (`WAIT`, `TYPE`, `FORCE`, `DOMAIN`-style keywords, numeric ranges) declares `enum` or `minimum`/`maximum`. Do not use custom `format` names unless the server installs a format checker.
   * **Execution layer** (authoritative): before an argument is placed into a command string, it passes `validate_sp_identifier(value, field, kind)` where `kind` selects the length limit; free-text goes through `sanitize_sp_description`. Validation lives in a single helper such as `BaseCommand._build_command(template, **args)` rather than in each `execute()`, so a new command cannot forget it.
   * **Wrapper layer** (backstop): `DsmAdmcWrapper` rejects commands containing control characters or newline, and rejects argument values that begin with `-` for positional object names.
3. **Name rule table** (owned by this doc): permitted character class (`A-Za-z0-9`, `_ . - + &` plus the SP-documented set verified per object type) and maximum lengths per object kind (administrators and nodes 64; device classes, drives, libraries, management classes, policy domains, profiles, schedules, scripts, backup sets and storage pools 30), with an instruction to confirm each against the target SP version's `DEFINE` command documentation.
4. **Coverage rule.** A test iterates every registered tool class and, for each parameter that is interpolated into a command, asserts the schema declares `pattern`/`enum`; a second test feeds an injection payload (`"a WAIT=YES"`, `"x;DELETE ..."`, `"\n"`, leading `-`) and asserts rejection without a subprocess call. The "231 execute definitions" audit becomes a checklist generated from this test.
5. **Error contract.** Validation failures return a structured `VALIDATION_ERROR` result, are logged without the offending value, and never reach the audit-correlation path.

**Architecture edit.** Replace [`architecture.md:50`](../architecture/architecture.md:50) with: "**Type Safety & Input Validation**: JSON Schema (`pattern`, `maxLength`, `enum`) is enforced by the MCP SDK before dispatch; object names and free text are validated again at command-build time (SEC-INJECT). The CLI wrapper's tokenisation is not an escaping mechanism."

**Traceability.** Add **SEC-INJECT** to [`traceability-matrix.md`](../traceability/traceability-matrix.md:20) (new subsection) as "Partially Implemented: node, script".

---

## 7. R-6 — Password exposed via `-PA=` (partially resolved)
> **Superseded (CRED-2 redesign).** The delivery-spike options O1–O4 below are replaced by per-call `-CREDENTIALSFILE` delivery (no `-ID` / `-PA=` in argv). The design now lives in [`security-identity-credentials.md`](../design/security-identity-credentials.md#credential-delivery-to-dsmadmc-cred-2); it is implemented, and O-4b–O-4e are confirmed against a real `dsmadmc` (see the design document). The text below is the original analysis, kept for history.



### 7.1 Evidence

* [`cli_wrapper.py:123-127`](../../src/sp_mcp_server/cli_wrapper.py:123) (`execute`) and [`:245-246`](../../src/sp_mcp_server/cli_wrapper.py:245) (`execute_silent`) insert `-PA=<password>` when `SP_MCP_USE_PASSWORD_STASH` is not `1`. `execute()` routes delegated credentials through `execute_silent` (line 90), so **dynamic-mode user passwords are on the command line too**.
* `execute_silent` macro mode (lines 223-239) is selected by `SP_MCP_DELIVERY_MODE=macro` and only applies when stash is off and a password exists; in that branch no password is added anywhere (see §1 correction 2). `_run_subprocess` supports `input_str` ([`cli_wrapper.py:24-34`](../../src/sp_mcp_server/cli_wrapper.py:24)) but no caller uses it.
* `SP_MCP_DELIVERY_MODE` appears in **no design or guide document**.
* The following documents state that delegated credentials are delivered by stdin or 0600 macro files, avoiding `-PA=`: [`security-dynamic-authn.md:214`](../design/security-dynamic-authn.md:214), [`impl-security-dynamic-authn.md:260`](../implement/impl-security-dynamic-authn.md:260), [`security-identity-credentials.md:116-119`](../design/security-identity-credentials.md:116), [`architecture.md:39`](../architecture/architecture.md:39). The same impl doc's test row at [line 289](../implement/impl-security-dynamic-authn.md:289) asserts that `-ID=` **and** `-PA=` appear in the subprocess call, contradicting its own section 5 item 3. [`impl-security-integrations.md:745-758`](../implement/impl-security-integrations.md:745) shows the same `-PA=` pattern.
* **What IBM documents.** For `dsmadmc`, credentials come from `-ID` / `-PASSWORD` options or an interactive prompt; the stash (`PASSWORDACCESS GENERATE`) is the documented non-interactive option. `MACRO` is documented as a *command* run within a session (batch or interactive); its use as a `-MACRO=` startup option, and **feeding the password over stdin to a non-interactive `dsmadmc`, are not documented in the pages reviewed.** The design must not assert either as established fact.

### 7.2 Recommended design change

Make the docs truthful first, then specify a verified approach.

**Truthful statement (immediate doc fix).** Replace every claim that delegated credentials never reach the command line with: "Service accounts: with `SP_MCP_USE_PASSWORD_STASH=1` the password is never passed. Without it, and for all delegated (dynamic) sessions in the current implementation, the password is passed as `-PA=` and is readable by other local users via `/proc/<pid>/cmdline` for the lifetime of the call." Add that `SP_MCP_DELIVERY_MODE` exists, its values (`cli`, `macro`), its current behaviour, and that it is **not** a mitigation until validated.

**Target design (requires a spike with defined exit criteria).** Delegated users cannot use the stash. Evaluate, in this order, on a live SP server of the supported version:

| Option | Mechanism | Must be proven |
|--------|-----------|----------------|
| O1 | Persistent interactive `dsmadmc` per session (pty), password supplied once at the prompt, commands fed on stdin | Prompt text is stable; session survives idle TTL; exit/timeout semantics; per-session process cost |
| O2 | Per-call `dsmadmc` with password supplied at the interactive prompt (pty) | `-ID` alone triggers the password prompt under a pty; no echo to captured output |
| O3 | `-MACRO=` startup option with `-ID`/`-PASSWORD` provided in a 0600 file | Is `-MACRO=` a supported startup option; is a credential accepted from it |
| O4 | Keep `-PA=` and mitigate (`hidepid=2` mount for `/proc`, dedicated host, short-lived accounts) | Documented as accepted residual risk |

Acceptance criteria for any option: password absent from `/proc/<pid>/cmdline` and from `ps`; no temp file survives a crash (or is `0600`, in a `0700` directory, removed in `finally`); works for `execute` and `execute_silent`; honours the call timeout; stdin-feeding code tested with a fake `dsmadmc`. Until one option passes, the design records O4 as the operative control and the statement above as the contract.

**Required follow-ups.** `-PA=` in non-stash mode should be logged at WARNING once per process (it is `debug` today, [`cli_wrapper.py:128`](../../src/sp_mcp_server/cli_wrapper.py:128)); startup under `--transport http` with stash off should be a documented warning or an explicit opt-in flag.

### 7.3 Replacement text

**[`security-dynamic-authn.md:214`](../design/security-dynamic-authn.md:214) §4.3 item 3**, replace with:

```markdown
3. **Execution Credential Safety (CRED-2)**: Delegated credentials cannot use the `dsm.sys` stash. The current implementation passes them as `-PA=` on the `dsmadmc` command line, where they are visible via `/proc/<pid>/cmdline` for the duration of each call. Moving delegated credentials off the command line is a tracked requirement, to be satisfied by the mechanism selected in the CRED-2 delivery spike (interactive/pty session, or another approach proven against a live server). Until then, deployments MUST apply host-level mitigation (restricted `/proc` visibility, dedicated host) and treat this as an accepted residual risk. `SP_MCP_DELIVERY_MODE=macro` is experimental and does not by itself remove the password from the command line.
```

Apply the same wording to [`impl-security-dynamic-authn.md:260`](../implement/impl-security-dynamic-authn.md:260), [`security-identity-credentials.md:116-119`](../design/security-identity-credentials.md:116) (heading "Delegated Dynamic Authentication Subprocess Protection"), and [`architecture.md:39`](../architecture/architecture.md:39) (delete the final sentence and replace with the residual-risk note). Add `SP_MCP_DELIVERY_MODE` to the Environment Variable Reference ([`security-identity-credentials.md:175-191`](../design/security-identity-credentials.md:175)). Correct [`user-guide.md:190`](../guides/user-guide.md:190) ("never passed") so it applies only when stash is on and no delegated session is active.

Do **not** adopt "feed the password via stdin to `dsmadmc`" in any normative text until the spike confirms it.

**Test table row** ([`impl-security-dynamic-authn.md:289`](../implement/impl-security-dynamic-authn.md:289)): keep, but add a future row `test_delegated_password_absent_from_argv` marked "Blocked on CRED-2 delivery spike".

---

## 8. R-7 — Privilege hierarchy duplication, rank mismatch, dead fail-closed branch (finding 11)

### 8.1 Evidence

* `PRIVILEGE_TIERS` defined twice: [`config.py:21`](../../src/sp_mcp_server/config.py:21) and [`commands/base.py:13`](../../src/sp_mcp_server/commands/base.py:13). `mcp_factory` imports it from `base` and also from `config` as `CONFIG_TIERS`. [`impl-security-access.md:197`](../implement/impl-security-access.md:197) imports it from `base`.
* Three representations of the hierarchy: linear tuple (above), `_PRIVILEGE_SATISFIES` ([`mcp_factory.py:432-438`](../../src/sp_mcp_server/mcp_factory.py:432), orthogonal) and `_privilege_rank` ([`http_server.py:167-169`](../../src/sp_mcp_server/http_server.py:167), linear, used to select the highest scope from a token). With a token carrying both `mcp:policy` and `mcp:storage`, the rank function picks one of them and the other is dropped, whereas the design says they are independent.
* [`security-access.md:80`](../design/security-access.md:80) claims "Privilege satisfaction rules ... are strictly aligned"; this is only true for the call-time gate, not for the credential selector or the rank function. The header diagram at lines 30-32 shows a ladder while the table at 36-42 shows orthogonality.
* Dead fail-closed branch: see §1 correction 1.
* Two further edge cases the docs do not mention: with no OIDC context `effective_privilege` stays `None` and the gate is skipped on stdio (intended); an unknown OIDC scope maps to `any` (documented in the test table at [`impl-security-dynamic-authn.md:293`](../implement/impl-security-dynamic-authn.md:293)); a tier named `all` is used as a dynamic-mode placeholder and is not in `PRIVILEGE_TIERS`.

### 8.2 Recommended design change

1. **Single definition (design contract).** State that `config.py` is the sole owner of: `PRIVILEGE_TIERS` (tuple of valid names, order is *documentation only*), `PRIVILEGE_SATISFIES` (the satisfies map, public, no leading underscore), and `privilege_satisfies(account, required)`. `commands/base.py`, `mcp_factory.py` and `http_server.py` import from there. `_privilege_rank` is removed; where "highest scope wins" is needed, the design specifies **the set of granted tiers** (a token yields a set, evaluated with `privilege_satisfies` over the set) instead of a single maximum.
2. **Resolve the diagram.** Replace the ladder in [`security-access.md:30-32`](../design/security-access.md:30) with:

```
system  ⊃  { policy, storage, operator }  ⊃  any      (policy, storage, operator are mutually independent)
```

3. **Explicit transport.** `handle_call_tool()` must receive the transport from the factory rather than infer it from `config`. State: `create_mcp_server(..., transport="stdio"|"http")` (or an explicit `ServerConfig.transport` populated by the entry point), and the OA-8 fail-closed rule applies whenever `transport == "http"`. Entry points other than `main.py` (all `main_*.py`) default to `"stdio"` and therefore must be documented as stdio-only.
4. **Test.** `test_http_transport_without_privilege_context_is_denied` using a real `http` transport value; `test_token_with_policy_and_storage_scopes_satisfies_both`.

### 8.3 Replacement text

**[`security-access.md`](../design/security-access.md:80) line 80**, replace with:

```markdown
   - **Single Source of Truth**: The privilege vocabulary, the satisfaction relation and `privilege_satisfies()` are defined once, in `config.py`, and imported by the command layer, the factory and the HTTP server. `system` satisfies every tier; `policy`, `storage` and `operator` are mutually independent and each satisfies only itself and `any`. No component may keep a private ordering or rank of privilege tiers. A token carrying several scopes grants the *set* of corresponding tiers.
   - **Explicit Transport**: The factory is told the active transport by the entry point. The fail-closed rule above is evaluated against that value, not inferred from configuration.
```

**[`impl-security-access.md`](../implement/impl-security-access.md:197) ACC-1/ACC-2:** change `from .commands.base import PRIVILEGE_TIERS` to the `config` import and remove the "narrowest → broadest" comment block in `base.py` (lines 37-42) in favour of a link to `config.py`; drop the "Privilege satisfaction table" definition from `mcp_factory` in favour of the shared one.

**[`security-integrations.md`](../design/security-integrations.md:116) "Token scope → privilege mapping":** add that multiple scopes yield a set.

---

## 9. R-8 — Import-time side effects (finding 14)

### 9.1 Evidence

* [`mcp_factory.py:278`](../../src/sp_mcp_server/mcp_factory.py:278) `logger = setup_logging()` runs at import. `setup_logging` ([`:203-275`](../../src/sp_mcp_server/mcp_factory.py:203)) creates the log directory (`/var/log/ibm-sp-mcp-server`, otherwise the per-uid tmp fallback), chmods files, replaces root-logger handlers and emits warnings. `main.py` imports `mcp_factory` at line 11, before `secure_startup()` runs in [`main_sync()`](../../src/sp_mcp_server/main.py:175), so the filesystem is touched before the `.env`-permission gate and on any import (tests, tooling, `--help`).
* The returned logger is simply `logging.getLogger("ibm-sp-mcp-server")` ([`:244`](../../src/sp_mcp_server/mcp_factory.py:244)); `main.py` already obtains it that way ([`main.py:21`](../../src/sp_mcp_server/main.py:21)). Lazy initialisation is therefore compatible with every existing `logger.*` call (lines 306-930).
* Tests call `factory.setup_logging()` explicitly ([`tests/test_sec_log_hardening.py:72`](../../tests/test_sec_log_hardening.py:72) onward) and one test asserts idempotence (`:104`).
* Traceability indexes `mcp_factory.setup_logging` for NR-5 and LH-1…LH-6 ([`traceability-matrix.md:97`](../traceability/traceability-matrix.md:97), [`:126`](../traceability/traceability-matrix.md:126); [`audit-report.md:219`](../traceability/audit-report.md:219), [`:234`](../traceability/audit-report.md:234)).
* [`architecture.md` §4](../architecture/architecture.md:115) (startup sequence) and §11 (lines 439-451) never say when logging is initialised.

### 9.2 Recommended design change

State the lifecycle in the architecture doc:

* **Import is side-effect free.** Importing any module must not create directories, files, handlers, or read the environment for secrets. Module-level `logger = logging.getLogger("ibm-sp-mcp-server")` is allowed.
* **Initialisation point.** `setup_logging()` is called exactly once by each entry point, inside its `main_sync()` (or equivalent), **after** `secure_startup()` and before `create_mcp_server()`. It stays idempotent (already specified by the tests) and keeps its current location and name so the traceability links remain valid; only the call site changes.
* **Entry-point coverage.** All `main*.py` entry points ([`impl-security-identity-credentials.md` RG-2, line 562+](../implement/impl-security-identity-credentials.md:562) already enumerates them) call it, enforced by a test analogous to `test_all_main_entry_points_use_secure_startup` ([`impl-security-dynamic-authn.md:294`](../implement/impl-security-dynamic-authn.md:294)).
* **Before initialisation.** Records emitted before `setup_logging()` go to the root logger's default handler (stderr, WARNING+) only; the doc should say so.

### 9.3 Replacement text

**[`architecture.md`](../architecture/architecture.md:128) §4 sequence diagram**, insert after `Config->>Config: load_dotenv()` (line 135):

```
    Main->>Factory: setup_logging()
    note over Factory: Log directory/handlers created here, not at import
```

**[`architecture.md`](../architecture/architecture.md:441) §11 "Log Configuration"**, add a row: `| Initialisation | Explicit `setup_logging()` call from each entry point, after `secure_startup()`; importing modules has no filesystem side effects |`.

**[`impl-security-non-repudiation.md:67`](../implement/impl-security-non-repudiation.md:67):** add "Called from entry points, not at import".

**Verification criteria:** `import sp_mcp_server.mcp_factory` in an environment with an unwritable `/var/log` and `SP_MCP_LOG_DIR` unset leaves no files or directories behind; the 23 log-hardening tests pass unchanged; the entry-point coverage test passes.

---

## 10. R-9 — Low-severity items

### 10a. `auth.py:327-330` "duplicate unreachable return" — re-verify, probably no design change

[`auth.py:306-330`](../../src/sp_mcp_server/commands/system/auth.py:306): `if revoked:` returns at line 322; the return at lines 327-330 is the not-found path, reachable whenever `revoke_session()` returns `False` (for example a lease expired between lookup and revoke). It is not a duplicate. **Recommendation:** close the finding as "not reproduced" unless a different duplicate is identified; the only design obligation is that [`security-dynamic-authn.md` §4.3 item 6](../design/security-dynamic-authn.md:217) documents both outcomes (`success: true` with credentials cleared, `success: false` "not found or already expired"). That item currently covers only the success path.

### 10b. Fixed 30-second timeouts

**Evidence.** [`DEFAULT_CLI_TIMEOUT = 30`](../../src/sp_mcp_server/cli_wrapper.py:18); `BaseCommand.timeout_seconds` returns 30 ([`base.py:85-87`](../../src/sp_mcp_server/commands/base.py:85)) and is passed by `_execute_simple_query` (`:114`) and `_execute_silent_query` (`:130`). No command class overrides it. `DsmServWrapper` ([`cli_wrapper.py:316`](../../src/sp_mcp_server/cli_wrapper.py:316)) and `ServermonWrapper` (`:461`) hardcode `timeout=30` and cannot be affected by a per-command setting. Commands that call `self.cli.execute(...)` directly bypass the property. The identity and access impl docs reproduce the hard-coded `timeout=30` ([`impl-security-identity-credentials.md:277`](../implement/impl-security-identity-credentials.md:277), [`impl-security-access.md:568,580`](../implement/impl-security-access.md:568), [`impl-security-integrations.md:758`](../implement/impl-security-integrations.md:758)). No design document discusses timeouts for commands.

**Important qualification.** On timeout the call returns code 124 ([`cli_wrapper.py:43`](../../src/sp_mcp_server/cli_wrapper.py:43)) but the server-side operation keeps running. For `BACKUP DB`, IBM documents `WAIT=NO` as the default, i.e. the server runs the process in the background and `dsmadmc` returns quickly, so a 30 s timeout matters only when `WAIT=YES` is passed (today only `volume.py` exposes a `wait` argument). The design should therefore not claim that BACKUP DB "aborts prematurely" in general.

**Recommended design change** (add to [`architecture.md` §7.4/§7.5](../architecture/architecture.md:293) and §12):

1. **Timeout contract.** "Every command class declares its timeout through `timeout_seconds`; the default is 30 s for queries. Commands whose *foreground* execution can legitimately exceed that (those accepting `WAIT=YES`, and long synchronous operations such as `MOVE DATA`, `MIGRATE STGPOOL`, `RECLAIM STGPOOL`, `BACKUP DB WAIT=YES`) declare a larger value, or are required to run with `WAIT=NO` and return a process id." Candidates to audit are in `operations/data_movement.py`, `operations/catalog.py`, `operations/disaster_recovery.py` and `storage/volume.py`.
2. **Single path.** All command execution goes through `_execute_simple_query`/`_execute_silent_query` or an equivalent that takes `timeout_seconds`; direct `self.cli.execute(...)` calls without timeout are flagged by a test.
3. **Offline wrappers.** `BaseOfflineCommand._execute_utility` and `BaseServermonCommand._execute_servermon` accept a timeout and pass it to `DsmServWrapper.execute` / `ServermonWrapper.execute`, replacing the constant.
4. **Operator-facing behaviour on timeout.** Result text states that the SP server may still be running the operation and points to `QUERY PROCESS`/`QUERY SESSION`.
5. **Cap.** An environment variable (for example `SP_MCP_MAX_TIMEOUT`) bounds any command's declared timeout so a coding error cannot create an unbounded call.

### 10c. `pytest addopts` hard-requires `--alluredir`

**Evidence.** [`pyproject.toml:112`](../../pyproject.toml:112): `addopts = "-v --alluredir=allure-results --clean-alluredir"`. `allure-pytest` is in the dev/test extras ([`pyproject.toml:78,83`](../../pyproject.toml:78), `requirements-test.txt:7`, `requirements-dev.txt:7`), so `pytest` fails with "unrecognized arguments" if it is not installed. No design document covers test tooling.

**Recommended design change** (architecture §13 "Testing Strategy", [line 479](../architecture/architecture.md:479)): state that the baseline test invocation (`pytest`) requires only `pytest` and `pytest-asyncio`; Allure reporting is an opt-in layer enabled explicitly (`pytest --alluredir=allure-results --clean-alluredir`, or a documented `make`/CI wrapper). The change to `addopts` is: keep `-v`, remove the two Allure flags from `addopts`, and add them to the CI command.

---

## 11. Implementation order and dependencies

| Step | Item | Depends on | Why this order |
|------|------|------------|----------------|
| 1 | R-1 SSE race | none (SDK floor decision) | Cross-user command injection; independent of everything else |
| 2 | R-7 single hierarchy + explicit transport | none | R-3, R-2 and R-4 reuse the single satisfies relation |
| 3 | R-2 shared privilege parser | live-server fixture capture; R-7 | Fixes startup tool registration; needs real output |
| 4 | R-3 `credential_for` + per-tool binding | R-7 | Enforces least privilege |
| 5 | R-4 `is_read_only` completion | none | Small, high value; makes `--mode read-only` trustworthy |
| 6 | R-6 password delivery truthfulness (doc) + spike | none for doc; live server for spike | Doc correction can ship immediately |
| 7 | R-5 SEC-INJECT design and rollout | R-4 (shared command-build helper) | Largest code surface (231 `execute`s) |
| 8 | R-8 lazy logging, R-9 timeouts, pytest `addopts` | none | Maintainability |

## 12. Documentation edit checklist

| File | Edits |
|------|-------|
| [`docs/architecture/architecture.md`](../architecture/architecture.md) | line 30 (credential resolution), line 39 (delegated credential delivery), line 50 (validation), line 72 + 151 (parser name), §4 diagram (logging init), §7.4 example class, §7.5 timeout contract, §8 `is_read_only`, §11 init row, §12 timeouts, §13 Allure |
| [`docs/design/security-dynamic-authn.md`](../design/security-dynamic-authn.md) | §2.2 item 1; §4.3 item 3; §4.3 item 6 outcomes |
| [`docs/design/security-integrations.md`](../design/security-integrations.md) | INT-2 items 6-7 (lines 97-98, 103); scope-set note |
| [`docs/design/security-identity-credentials.md`](../design/security-identity-credentials.md) | Credential Resolution (flowchart, lines 51-64); startup diagram line 88; Password Stash Mode (lines 116-119); env table (add `SP_MCP_DELIVERY_MODE`) |
| [`docs/design/security-access.md`](../design/security-access.md) | hierarchy diagram (30-32) and table; ACC-2 flow node G + invariant 1; line 80 harmonisation; lines 84-93 `is_read_only` |
| [`docs/design/security-policy.md`](../design/security-policy.md) | SEC-INJECT section (applied here; no separate `security-input-validation.md`) |
| [`docs/implement/impl-security-policy.md`](../implement/impl-security-policy.md) | SEC-INJECT implementation section and test table |
| [`docs/implement/impl-security-dynamic-authn.md`](../implement/impl-security-dynamic-authn.md) | §4.5; §5 item 3; §6 test rows (DAUTH-11 race tests, delivery spike row) |
| [`docs/implement/impl-security-identity-credentials.md`](../implement/impl-security-identity-credentials.md) | CRED-1 `credential_for` listing + wiring + test matrix; CRED-2 truthfulness; checklist |
| [`docs/implement/impl-security-access.md`](../implement/impl-security-access.md) | ACC-1 imports; ACC-2 parser (211-245) and line 640 import; ACC-3 `is_read_only` annotations; checklist |
| [`docs/implement/impl-security-integrations.md`](../implement/impl-security-integrations.md) | lines 745-758 reflect actual `execute_silent`; INT-2 DAUTH-11 pointer |
| [`docs/implement/impl-security-non-repudiation.md`](../implement/impl-security-non-repudiation.md) | `setup_logging` call site (line 67) |
| [`docs/traceability/audit-report.md`](../traceability/audit-report.md) | post-verification addendum (historical "Verified" statements superseded) |
| [`docs/traceability/traceability-matrix.md`](../traceability/traceability-matrix.md) | CRED-1 (line 40), CRED-2 (line 41), ACC-2 (line 55), DAUTH-11 (line 118): status to "Partially Implemented" until verified; add SEC-INJECT row |
| [`docs/traceability/gap-analysis.md`](../traceability/gap-analysis.md) | lines 52, 97, 103 |
| [`docs/guides/user-guide.md`](../guides/user-guide.md) | line 190 stash/`-PA=` statement |

*Status: all files above were edited in the follow-up documentation pass. `troubleshoot.md` and `configure-guide.md` were re-checked and only describe the service-account stash, so no change was needed.*

## 13. Open items requiring a live Storage Protect server or external confirmation

1. Real `QUERY ADMIN` CSV column order (R-2); presence of `operator_priv` in `ADMINS` (R-2).
2. Whether `dsmadmc` accepts `-MACRO=` at startup and what credential source it uses (R-6).
3. Whether a pty-driven interactive `dsmadmc` is acceptable for delegated sessions (R-6).
4. Per-object-type name length and character rules for the SP version in use (R-5).
5. Minimum MCP SDK release that provides `AuthorizationContext.subject` and `_session_owners` (R-1); installed `mcp 1.30.0` was inspected, earlier releases were not.
