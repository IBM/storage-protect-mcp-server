# Security Design: Identity & Credentials Management

* **Domain**: Identity & Credentials Management
* **Status**: Partially implemented — credential resolution and silent execution exist; entry-point coverage remains open. **CRED-2 is redesigned and closed**: all `dsmadmc` credential delivery moves to `-CREDENTIALSFILE` (no `-ID` / `-PA=` on the command line); implemented and unit-tested using IBM's documented two-line credentials-file layout, and the behaviour of a real `dsmadmc` (O-4b–O-4e) has been **confirmed** (see [CRED-2](#credential-delivery-to-dsmadmc-cred-2) and [Confirmed `dsmadmc` behaviour](#confirmed-dsmadmc-behaviour-o-4be))
* **Implementation spec**: [`docs/implement/impl-security-identity-credentials.md`](../implement/impl-security-identity-credentials.md)
* **Gaps closed**: I1, I2, I3, I4, I5, RG-2, RG-3 (from [`docs/analysis/security-design-analysis.md`](../analysis/security-design-analysis.md))

---

## Overview

The implementation adds five tiered service-account credentials, password-stash support, keyring-first resolution, and startup permission enforcement. The atomic `secure_startup()` helper is not yet used by every legacy entry point, and dynamic authentication currently verifies user credentials without using them for subsequent command execution. Refer to audit findings AUD-02, AUD-05, and AUD-07 before treating this domain as complete.

| Change | ID | Gaps closed |
|--------|-----|-------------|
| Per-privilege-class `ModuleCredential` map in `ServerConfig` | CRED-1 | I1, I5 |
| No secret on the `dsmadmc` command line: `-CREDENTIALSFILE` for every non-MFA account (service and delegated); `PASSWORDACCESS GENERATE` stash retained as an alternative for service accounts; `-ID` / `-PA=` removed | CRED-2 | I2 |
| `.env` file permission check at startup | CRED-3 | I3 |
| MFA exemption policy documented with compensating controls | CRED-4 | I4 |
| SP server provisioning script for five tiered accounts | CRED-5 | I1, I5 |
| `secure_startup()` atomic helper enforces CRED-3 across all entry points | CRED-3 / RG-2 | RG-2 |
| `_execute_silent_query()` in `BaseCommand`; password-bearing commands use it | RG-3 | RG-3 |

---

## Architecture

### Credential Resolution (CRED-1)

```mermaid
flowchart TD
    A[Tool invocation requires tier] --> B{Exact tier configured?}
    B -- yes --> C[Return exact ModuleCredential]
    B -- no --> D{Narrowest configured account\nwhose class satisfies the requirement?}
    D -- yes --> E[Return it; only system or any-satisfaction applies\npolicy never satisfies storage or operator]
    D -- no --> F{Legacy admin_id\nconfigured?}
    F -- yes --> G[Return legacy cred\nwarns: migrate]
    F -- no --> H[Return None\ncommand fails closed safely]
```

IBM Storage Protect defines five privilege classes. The MCP server maps each to a dedicated service account:

| SP Privilege Class | Service Account | MCP Server Module |
|--------------------|----------------|-------------------|
| System | `mcp-svc-system` | System administration |
| Policy | `mcp-svc-policy` | Policy management |
| Storage | `mcp-svc-storage` | Storage pool management |
| Operator | `mcp-svc-operator` | Operations |
| Any-admin (read-only) | `mcp-svc-readonly` | All query tools |

Privilege classes are **not** a single ladder. `system` satisfies every tier. `policy`, `storage` and `operator` are orthogonal: each satisfies only itself and `any`. `any` satisfies only `any`. The satisfaction relation is defined once in `config.py` (see [`security-access.md`](security-access.md)).

`credential_for(tier)` returns, from the configured accounts whose class satisfies `tier`, the narrowest one: the exact tier if configured; otherwise (for `any` only) the narrowest of `operator`, `storage`, `policy`; otherwise `system`; otherwise the legacy single credential (treated as `system`, with a migration warning); otherwise `None` and the command fails closed. A `policy` credential is never returned for a `storage` or `operator` tool, and a lower tier is never returned for a higher one.

This ensures that a single `SP_ADMIN_ID_SYSTEM` configuration satisfies all tools, while a full 5-tier configuration adheres strictly to least-privilege principles.

**Per-tool binding (service-account mode).** Each tool execution resolves its credential from the tool's `required_privilege` (`credential_for(required_privilege)`) at call time, or through a wrapper bound to that tier. A single process-wide `system` wrapper shared by all tools must not be used: it would defeat per-tier service accounts. Delegated (dynamic) executions use the session's own credentials instead. Startup checks (NET-1, ACC-2) run once per **distinct service account**, not once per tier. See [`impl-security-identity-credentials.md`](../implement/impl-security-identity-credentials.md) CRED-1 for the wiring options.

### Startup Sequence with Credential and Permission Checks (CRED-1, CRED-3)

```mermaid
sequenceDiagram
    participant OS as OS / Shell
    participant Main as main.py
    participant Config as config.py
    participant Factory as mcp_factory.py
    participant SP as IBM SP Server

    OS->>Main: python -m sp_mcp_server
    Main->>Config: check_env_file_permissions(".env")
    alt .env is group- or world-readable
        Config-->>Main: PermissionError
        Main-->>OS: sys.exit(1)
    end
    Main->>Main: load_dotenv()
    Main->>Factory: create_mcp_server(tool_classes)
    Factory->>Config: load_config()
    Config->>Config: _load_env_permission_check(".env")
    Config->>Config: build credentials map from env vars
    Config-->>Factory: ServerConfig
    Factory->>Factory: DsmAdmcWrapper(config) for startup discovery,<br/>run once per distinct configured service account
    Factory->>SP: QUERY ADMIN mcp-svc-* FORMAT=DETAILED
    alt SESSIONSECURITY != STRICT
        Factory-->>OS: sys.exit(1)
    end
    Factory-->>Main: MCP server ready
```

### Credential Delivery to `dsmadmc` (CRED-2)

**Principle: no password is ever placed in the `dsmadmc` argument vector.** Anything in argv is readable by every local user through `/proc/<pid>/cmdline` or `ps`. The previous design tolerated this for delegated (dynamic-mode) passwords and for service accounts without a stash, and tracked it as residual risk G-9. That tolerance is withdrawn: `-PA=` delivery is **replaced**, not mitigated. In `credentialsfile` mode the administrator ID is also kept out of argv, so a local user cannot even learn which account is in use.

IBM documents `-CREDENTIALSFILE` as the preferred secure alternative to `-ID` and `-PASSWORD` ([Issuing commands from the administrative client, 8.2.2](https://www.ibm.com/docs/en/storage-protect/8.2.2?topic=line-issuing-commands-from-administrative-client)):

```
dsmadmc -credentialsfile=secretpwdfile -dataonly=yes
```

With the option present, `dsmadmc` is not prompted for a user ID or password. IBM states one restriction: **`-CREDENTIALSFILE` cannot be used with administrator IDs configured for multifactor authentication (MFA).**

#### Delivery modes

| Mode | Applies to | Mechanism | Status |
|------|-----------|-----------|--------|
| `credentialsfile` (**default**) | Service accounts (stash off) and **all delegated sessions** | `-CREDENTIALSFILE=<path>` to a per-call, owner-only file written by the MCP server | Implemented; behaviour confirmed on a real `dsmadmc` (O-4b–O-4e) |
| `stash` | Service accounts | `PASSWORDACCESS GENERATE` encrypted stash; `SP_MCP_USE_PASSWORD_STASH=1` | Shipped; retained as an operator choice |
| `argv` (`-ID=` / `-PA=`) | — | — | **Removed.** No flag re-enables it |

`credentialsfile` works for service accounts because CRED-4 already sets them `MFAREQUIRED=NO`; the MFA restriction therefore only affects *human* administrators who authenticate dynamically (see "MFA administrators" below).

#### Per-call credentials file

```mermaid
sequenceDiagram
    participant Tool as Command / authenticate_session
    participant W as DsmAdmcWrapper
    participant FS as Private credentials dir (0700)
    participant D as dsmadmc
    participant SP as IBM SP Server

    Tool->>W: execute(cmd) with credential from ContextVar or ServerConfig
    W->>FS: create file (O_CREAT|O_EXCL, mode 0600), write ID and password
    W->>D: dsmadmc -CREDENTIALSFILE=path -NOConfirm -DATAONLY=YES -COMMAdelimited cmd
    Note over D: argv holds only the file path. No ID, no password
    D->>FS: read credentials
    D->>SP: authenticated TLS session
    SP-->>D: result
    D-->>W: stdout, stderr, returncode
    W->>FS: overwrite, then unlink (always, in finally)
    W-->>Tool: result
```

Rules:

1. **Private directory.** Files are created inside a directory made with `mkdtemp` (mode `0700`) under `SP_MCP_CRED_DIR`. The default is `$XDG_RUNTIME_DIR/sp-mcp`, then `/dev/shm/sp-mcp-<uid>`, so credentials land on memory-backed storage where available. The directory is not shared with any other user.
2. **File creation.** `os.open(path, O_WRONLY|O_CREAT|O_EXCL, 0o600)` with an unguessable per-call name; the mode is set at creation, never `chmod`-ed afterwards. A symlink or pre-existing file at the path aborts the call.
3. **Lifetime.** The file exists only for the duration of one `dsmadmc` call. `dsmadmc` only reads it (O-4c): it never rewrites the file or changes its permissions or ownership, so no locking is needed. It is removed in a `finally` block on success, failure and timeout (the best-effort overwrite before `unlink` is defence in depth, not a requirement). At process start a sweep removes secret files left by a crash that are older than `SP_MCP_MAX_TIMEOUT + 60 s` (so a sibling server sharing the directory is not disturbed).
4. **Never logged.** Neither the file contents nor the ID are logged; the path is not secret and may appear in debug output.
5. **Single seam and IBM layout.** File content is produced by one function (`_credentials_file_content`, used by `write_credentials_file`). IBM documents the file as plain text with exactly two lines: the administrator ID on line 1 and the password on line 2, each starting in column 1, with no blank spaces or other characters (example: `monitoradmin` then `topsecretpwd`). The format has no quoting or escaping, so an ID or password that is empty, contains a control character (CR/LF included) or has leading/trailing blanks is refused and the call fails closed rather than writing a file that means something different.
6. **Unchanged arguments.** `-SE=<server stanza>`, `-NOConfirm`, `-DATAONLY=YES` and `-COMMAdelimited` are not secrets and stay on the command line. `-CREDENTIALSFILE` combines with `-SE=` and with a `PASSWORDACCESS GENERATE` stanza in `dsm.sys` (O-4b). `-DATAONLY=YES` is **load-bearing**: it is what keeps the macro command lines out of stdout (O-4e), so it must not be made optional.

#### Secret-bearing commands

Some commands carry a secret **inside the command text** (`REGISTER ADMIN <name> <password>`, `UPDATE ADMIN`, `REGISTER NODE`, `UPDATE NODE`, `DEFINE CONNECTION … ACCESSKEY=`, `DEFINE SERVER … PASSWORD=`). `execute_silent()` keeps these out of the logs, but they are still tokens in argv. These commands are delivered through the documented `MACRO` **command**:

```
dsmadmc -credentialsfile=<file> -NOConfirm -DATAONLY=YES -COMMAdelimited macro <macro-file>
```

The macro file follows the same rules as the credentials file (private directory, `O_EXCL`, `0600`, removed in `finally`). With `-DATAONLY=YES` the macro run does **not** echo the command lines (`ANS8000I`) or the return-code summary (`ANS8001I` / `ANS8002I`) to stdout, so a secret inside the macro text is not reflected in the output; server `ANR…` messages are still printed and a failing command's return code becomes the `dsmadmc` exit status (O-4e). The wrapper therefore reads success or failure from the exit status and never parses stdout to decide it. `MACRO` is a command that runs inside the batch session (IBM: "you can only issue a macro from the administrative client in batch or interactive mode"). It is **not** a start-up option: the previous `-MACRO=<path>` form is not documented and is removed along with `SP_MCP_DELIVERY_MODE`.

**Quoted values with blanks.** The wrapper tokenises with `shlex`, which removes quotation marks, and IBM documents that double quotes are unreliable for batch-mode arguments. A command with any argument containing blanks (for example `DESCRIPTION="a b"`) therefore also runs through the macro file, where double quotes are valid. `SELECT` is excluded because its quoted argument is only a grouping device. The same macro-unsafe value rule applies.

Macro files interpret `%1`-style substitution variables, `/* … */` comments and a trailing `-` as line continuation. A secret that contains any of these would be altered silently, so the wrapper **rejects** such values for macro delivery rather than escaping them (fail closed; see open item O-13).

#### MFA administrators

`-CREDENTIALSFILE` cannot be used with MFA administrators, and appending a TOTP to a password needs `-PASSWORD`, which this design forbids. Therefore:

* Service accounts are `MFAREQUIRED=NO` (CRED-4). No impact.
* A human administrator whose ID requires MFA **cannot be delegated** through `authenticate_session`. The call fails closed with the same generic authentication failure as a wrong password (no account-enumeration signal). The documented path for such users is to authenticate as a dedicated non-MFA delegate account, or to use the service tiers selected by their OIDC scope.
* No fallback to `-PASSWORD`, a pty prompt or stdin is provided. IBM does not document either as a supported way to supply credentials to batch `dsmadmc`.

#### What is removed

| Item | Reason |
|------|--------|
| `-ID=<id>` and `-PA=<password>` construction in `_build_argv()` | Replaced by `-CREDENTIALSFILE` |
| `_warn_argv_password()` | Nothing left to warn about |
| `enforce_argv_password_policy()` and `SP_MCP_ALLOW_ARGV_PASSWORD` | The opt-in existed only to accept the argv exposure |
| `SP_MCP_DELIVERY_MODE` (`cli` / `macro`) and `_warn_macro_mode()` | Replaced by the credentials file plus the documented `MACRO` command |
| Host-level mitigation as an "accepted residual risk" (`hidepid=2`, dedicated host) | Demoted to optional defence in depth |

#### Residual risk after this change

* The password exists in plain text in the credentials file (IBM format: ID, newline, password) in a `0600` file inside an owner-only directory for the length of one call. It is readable by the owning OS user and `root`, not by other local users. This matches IBM's guidance to keep the file in a directory only the owner can access, with owner-only permissions.
* A same-UID compromise of the MCP process already holds the password in memory, so it gains nothing new from the file.
* `hidepid=2` and a dedicated host remain good practice but no longer carry the control.

#### Password stash mode (retained for service accounts)

With `SP_MCP_USE_PASSWORD_STASH=1`, no password argument is passed for service accounts; only `-ID=` (not a secret) is. IBM SP reads the password from the encrypted stash (stored under `~/.tsm/`) that was populated when `PASSWORDACCESS GENERATE` was active in `dsm.sys`. The stash cannot hold per-user delegated credentials, so delegated sessions always use `credentialsfile`. `credentialsfile` is the default because it needs no `dsm.sys` stash population step and works identically for every account.

```mermaid
sequenceDiagram
    participant MCP as MCP Server
    participant dsmadmc
    participant Stash as Encrypted Stash\n(~/.tsm/)
    participant SP as IBM SP Server

    MCP->>dsmadmc: dsmadmc -NOConfirm -DATAONLY=YES -ID=mcp-svc-system -COMMAdelimited QUERY STATUS
    Note over dsmadmc: No password argument\n(password never in cmdline)
    dsmadmc->>Stash: read encrypted password for mcp-svc-system
    Stash-->>dsmadmc: decrypted password
    dsmadmc->>SP: authenticated TLS session
    SP-->>dsmadmc: result
    dsmadmc-->>MCP: stdout / returncode
```

#### Delegated (dynamic-mode) credentials

Ephemeral administrative credentials held in a `SessionLease` and exposed through `current_execution_credentials` are written to a per-call credentials file exactly as service-account credentials are (see "Per-call credentials file"). `execute()` and `execute_silent()` share one `_build_argv()` so both paths behave identically. IBM-documented behaviour relied upon: `-CREDENTIALSFILE` replaces `-ID` / `-PASSWORD`; it is not valid for MFA administrators.

#### Confirmed `dsmadmc` behaviour (O-4b–O-4e)

The four items that were open after the redesign are **confirmed** (operator-supplied findings against a real `dsmadmc`, 2026-12-03). O-4a (file layout) was already resolved by IBM's documentation: two lines, ID then password, column 1, no extra characters.

| # | Question | Confirmed behaviour | Effect on the design and code |
|---|----------|---------------------|-------------------------------|
| O-4b | Does `-CREDENTIALSFILE` combine with `-SE=` and with `PASSWORDACCESS GENERATE` in `dsm.sys`? | **Yes.** | One `dsm.sys` stanza serves both modes: service accounts use the stash (`-ID=` only) while delegated sessions use a per-call file. The wrapper still chooses exactly one channel per call (stash → `-ID=`, otherwise file); that is a simplification, not a constraint. `-SE=` is always added when `SP_SERVER_NAME` is set |
| O-4c | Does `dsmadmc` read or rewrite the file (permission or ownership changes)? | **Read only.** It does not rewrite the file or alter its permissions or ownership. | The create-write-delete pattern works without modification and without file locking. The mode is set once at creation (`0600`) and never adjusted; the overwrite-then-unlink in `finally` stays as defence in depth |
| O-4d | Behaviour when the file is unreadable or malformed (exit code and message) | **Standard `dsmadmc` batch behaviour and authentication error codes apply** when credentials cannot be read or are rejected by the server. No specific exit code or message is promised. | Every non-zero exit is a failed call, is returned to the caller, and is **never retried** with `-PA=` or any other channel. The wrapper must not depend on a particular code or message text |
| O-4e | Output of `macro <file>` in batch mode with `-DATAONLY=YES -COMMAdelimited` (echo of command lines, return code on a failing line) | With `-DATAONLY=YES`, `dsmadmc … "macro <file>"` **suppresses** the `ANS8000I` command-echo lines and the `ANS8001I` / `ANS8002I` return-code summary lines from stdout, **prints** `ANR…` server error/status messages, and **propagates the failing command's return code** to the `dsmadmc` OS process exit status | A secret in the macro text is not echoed into stdout. Success or failure of a secret-bearing command is taken from the exit status, so no stdout parsing is needed. The command text is still never logged |

Residual points that remain deliberate (not open questions):

* **MFA administrators** cannot use `-CREDENTIALSFILE` (IBM) and therefore cannot be delegated; unchanged.
* **Macro-unsafe values** (`%<digit>`, `/*`, `*/`, trailing `-`) are still rejected for secret-bearing commands, because the macro processor would alter them.
* **No stdout/stderr text is relied on** for control flow in the credential path.

Regression tests pin these facts at the wrapper boundary: `tests/test_cli_credentials.py::TestDsmadmcConfirmedBehaviour` (13 tests). A fake `dsmadmc` cannot re-prove the facts themselves; if a future Storage Protect release changes them, re-run the manual check below.

**Optional re-verification (operator, any release change).** On a host with a real `dsmadmc`: run a `QUERY STATUS` through `-CREDENTIALSFILE` with `-SE=` and a `PASSWORDACCESS GENERATE` stanza; confirm the file's mode and mtime are unchanged afterwards; run once with a wrong password and once with a malformed file and confirm a non-zero exit; run `macro <file>` with `-DATAONLY=YES` containing one failing command and confirm no `ANS8000I` echo and a non-zero exit.


### `secure_startup()` — Atomic Startup Guard (CRED-3 / RG-2)

`config.py` exports `secure_startup(env_path)` which combines `check_env_file_permissions()` and `load_dotenv()` in a single call. 

To eliminate import-time side effects, `secure_startup()` must be invoked explicitly inside the synchronous application entry points (e.g. `main_sync()`), rather than being executed at top-level module import.

```mermaid
flowchart LR
    A[main_sync entry point] --> B[secure_startup]
    B --> C[check_env_file_permissions]
    C --> D{insecure .env?}
    D -- yes --> E[sys.exit 1]
    D -- no --> F[load_dotenv]
    F --> G[continue to create_mcp_server]
```

**CRED-3 Verification Controls:**
1. **Permission Check**: Verifies that `.env` is not readable or writable by group or others (`0600` required).
2. **UID Ownership**: On POSIX systems, asserts that the file owner matches the process UID (`st_uid == os.getuid()`).
3. **Symlink Rejection**: Evaluates file status using `os.lstat()` to reject planted symbolic links.
4. **Dependency Assurance**: Emits a warning if `python-dotenv` is absent, preventing silent failures.

### Password-Bearing Command Silent Execution (RG-3)

`BaseCommand` gains `_execute_silent_query()` which calls `cli.execute_silent()` instead of `cli.execute()`. Commands that embed a password in the SP command string must use this helper:

| Command class | SP command | Method used |
|--------------|------------|-------------|
| `DefineAdmin` | `REGISTER ADMIN <name> <pwd>` | `_execute_silent_query` |
| `UpdateUser` (with password) | `UPDATE ADMIN <name> <pwd>` | `_execute_silent_query` |
| `RegisterNode` | `REGISTER NODE <name> <pwd> DOMAIN=` | `_execute_silent_query` |
| `UpdateNode` (with password) | `UPDATE NODE <name> <pwd>` | `_execute_silent_query` |
| All other commands | — | `_execute_simple_query` |

`UpdateUser` and `UpdateNode` fall back to `_execute_simple_query` when no password is in the call — contact-only or domain-only updates do not need silent execution.

### .env Permission Enforcement (CRED-3)

```mermaid
flowchart LR
    A[startup] --> B[check_env_file_permissions]
    B --> C{.env exists?}
    C -- no --> D[skip, continue]
    C -- yes --> E{mode & group/other\nread or write bits?}
    E -- no bits set --> F[OK, continue]
    E -- any bit set --> G[PermissionError\nsys.exit 1]
```

The check is performed **twice**:
1. In `main.py` **before** `load_dotenv()` — so the file is never read when permissions are wrong.
2. Inside `load_config()` — as a defence-in-depth guard for entry points that call `load_config()` directly.

---

## Environment Variable Reference

| Variable | Privilege tier | Purpose |
|----------|---------------|---------|
| `SP_ADMIN_ID_SYSTEM` | system | System-privilege service account ID |
| `SP_ADMIN_PASSWORD_SYSTEM` | system | Password (or omit when stash active) |
| `SP_ADMIN_ID_POLICY` | policy | Policy-privilege service account ID |
| `SP_ADMIN_PASSWORD_POLICY` | policy | Password |
| `SP_ADMIN_ID_STORAGE` | storage | Storage-privilege service account ID |
| `SP_ADMIN_PASSWORD_STORAGE` | storage | Password |
| `SP_ADMIN_ID_OPERATOR` | operator | Operator-privilege service account ID |
| `SP_ADMIN_PASSWORD_OPERATOR` | operator | Password |
| `SP_ADMIN_ID_READONLY` | any | Read-only service account ID |
| `SP_ADMIN_PASSWORD_READONLY` | any | Password |
| `SP_ADMIN_ID` | legacy | Deprecated; emits CRED-1 warning |
| `SP_ADMIN_PASSWORD` | legacy | Deprecated |
| `SP_MCP_USE_PASSWORD_STASH` | — | `1` = use the `dsm.sys` stash for service accounts (no credentials file for them); delegated sessions cannot use it and always use `-CREDENTIALSFILE`. Default `0` = `-CREDENTIALSFILE` for every account |
| `SP_MCP_CRED_DIR` | — | Directory for per-call credential and macro files. Default `$XDG_RUNTIME_DIR/sp-mcp`, else `/dev/shm/sp-mcp-<uid>`. Created `0700`; startup fails if it is group/world accessible or not owned by the runner |
| ~~`SP_MCP_DELIVERY_MODE`~~ | — | **Removed.** `-MACRO=` start-up delivery is undocumented; secret-bearing commands use the documented `MACRO` command (see CRED-2) |
| ~~`SP_MCP_ALLOW_ARGV_PASSWORD`~~ | — | **Removed.** There is no argv-password mode to opt in to |

---

## MFA Exemption Policy (CRED-4)

IBM SP's `MFAREQUIRED=YES` requires a TOTP passcode on every interactive login. `dsmadmc` running non-interactively cannot satisfy a TOTP challenge. Service accounts are therefore explicitly set `MFAREQUIRED=NO`.

This exemption is also what makes `-CREDENTIALSFILE` usable for service accounts: IBM documents that the option cannot be used with MFA-configured administrators. This is a **deliberate and documented** trade-off. Compensating controls are:

| Compensating control | Reference |
|---------------------|-----------|
| `SESSIONSECURITY=STRICT` (TLS 1.2+) enforced at startup | [`docs/design/security-network.md`](security-network.md) |
| `-CREDENTIALSFILE` (or encrypted stash) — password never on CLI | CRED-2 above |
| 30-day password expiration on service accounts | CRED-5 below |
| Account lockout after 5 failed attempts | `impl-security-policy.md § POL-3` |
| LDAP-backed service account passwords (optional) | `impl-security-integrations.md § INT-1` |

Human administrators must retain `MFAREQUIRED=YES`:

```
UPDATE ADMIN <human-admin-name> MFAREQUIRED=YES
```

Consequence of the CRED-2 redesign: such an administrator cannot be delegated through `authenticate_session` (no `-CREDENTIALSFILE`, and TOTP-appended passwords require `-PASSWORD`, which is not used). They are served by the service tier that their OIDC scope maps to. Do not remove MFA from a human account to work around this.

---

## Service Account Provisioning (CRED-5)

The script [`scripts/provision-sp-service-accounts.sh`](../../scripts/provision-sp-service-accounts.sh) creates all five accounts on the SP server. It is idempotent — accounts that already exist receive `UPDATE ADMIN` rather than `REGISTER ADMIN`.

```mermaid
sequenceDiagram
    participant Ops as Operator (one-time)
    participant Script as provision-sp-service-accounts.sh
    participant SP as IBM SP Server

    Ops->>Script: export SP_ADMIN_ID, MCP_PWD_*, then run bash provision-sp-service-accounts.sh
    loop for each tier (readonly, operator, storage, policy, system)
        Script->>SP: REGISTER ADMIN mcp-svc-<tier> <pwd>
        Script->>SP: GRANT AUTHORITY mcp-svc-<tier> CLASSES=<class>
        Script->>SP: UPDATE ADMIN mcp-svc-<tier> SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO
    end
    Script->>SP: QUERY ADMIN mcp-svc-* FORMAT=DETAILED
    SP-->>Script: verification output
    Script-->>Ops: Done. Run the credentials-file self-test (stash population is optional).
```

After provisioning, the credentials-file self-test is run once. Populating the stash is optional (it replaces the credentials file for service accounts) and is done once per account per SP server:

```bash
export DSM_CONFIG=/opt/sp-mcp-server/config/dsm.sys
# Populate stash interactively (one-time per account). Type the password at the
# prompt; never put it on the command line, where other local users could read it:
dsmadmc -id=mcp-svc-readonly -se=SP_SERVER_1
# Then verify the stash works without a password argument:
dsmadmc -id=mcp-svc-readonly "QUERY STATUS"
# Once all accounts are stashed, enable stash mode:
echo "SP_MCP_USE_PASSWORD_STASH=1" >> /opt/sp-mcp-server/.env
```

---

## Files Changed

| File | Change |
|------|--------|
| [`src/sp_mcp_server/config.py`](../../src/sp_mcp_server/config.py) | CRED-1: `ModuleCredential`, per-module `credentials` map, `credential_for()`; CRED-3: `_load_env_permission_check()`, `check_env_file_permissions()`; **RG-2**: `secure_startup()` |
| [`src/sp_mcp_server/cli_wrapper.py`](../../src/sp_mcp_server/cli_wrapper.py) | CRED-1: `DsmAdmcWrapper` accepts `privilege` param; **CRED-2:** `_build_argv()` emits `-CREDENTIALSFILE=<path>` instead of `-ID=` / `-PA=`; new `write_credentials_file()`, `_secret_file()`, `_cred_dir()` and `startup_credential_check()`; secret-bearing commands run through the documented `MACRO` command; `_warn_argv_password()`, `_warn_macro_mode()` and `SP_MCP_DELIVERY_MODE` removed; `execute()`/`execute_silent()` accept a per-command `timeout` (offline/servermon wrappers still fixed at 30 s); ACC-4: `su` → `sudo -u -- ` in `DsmServWrapper` and `ServermonWrapper` |
| [`src/sp_mcp_server/main.py`](../../src/sp_mcp_server/main.py) | **CRED-2:** `enforce_argv_password_policy()` and `SP_MCP_ALLOW_ARGV_PASSWORD` replaced by `enforce_credential_delivery()`: validates `SP_MCP_CRED_DIR`, sweeps stale secret files and exits non-zero if the directory is not private. The first real credential use is the existing NET-1 `QUERY ADMIN` at startup, which acts as the live self-test |
| [`src/sp_mcp_server/commands/base.py`](../../src/sp_mcp_server/commands/base.py) | **RG-3**: `_execute_silent_query()` helper |
| [`src/sp_mcp_server/commands/system/admin.py`](../../src/sp_mcp_server/commands/system/admin.py) | **RG-3**: `DefineAdmin` and `UpdateUser` use `_execute_silent_query` |
| [`src/sp_mcp_server/commands/clients/node.py`](../../src/sp_mcp_server/commands/clients/node.py) | **RG-3**: `RegisterNode` and `UpdateNode` use `_execute_silent_query` |
| `src/sp_mcp_server/main.py` + supported domain entry points | **RG-2**: use `secure_startup()`; legacy entry points remain to be normalized |
| [`src/sp_mcp_server/mcp_factory.py`](../../src/sp_mcp_server/mcp_factory.py) | NET-1 check updated to iterate all configured accounts via `credential_for()`; target: discovery per distinct configured account (`distinct_service_account_ids`), `transport` parameter on `create_mcp_server`, `setup_logging()` moved out of import (R-8) |
| `scripts/provision-sp-service-accounts.sh` (referenced, not present in audited tree) | CRED-5: deployment artifact required or documentation link must be corrected |
| [`tests/test_sec_startup.py`](../../tests/test_sec_startup.py) | **RG-6**: automated security regression tests |
| [`tests/test_cli_wrapper.py`](../../tests/test_cli_wrapper.py) | Updated `su` → `sudo` assertions |
| [`tests/test_core_components.py`](../../tests/test_core_components.py) | Updated `su` → `sudo` assertions |

---

## Deployment Checklist

```
[ ] Run scripts/provision-sp-service-accounts.sh on each SP server
[ ] Verify QUERY ADMIN mcp-svc-* shows SESSIONSECURITY=Strict for all accounts
[ ] Confirm the SP service accounts are MFAREQUIRED=NO (required for -CREDENTIALSFILE)
[ ] Provide a private SP_MCP_CRED_DIR (0700, owned by mcp-runner; tmpfs preferred) or accept the default
[ ] Start the server against a live Storage Protect server; the NET-1 startup query exercises `-CREDENTIALSFILE` end to end (O-4b–O-4e are confirmed; re-run the optional re-verification after a Storage Protect release change)
[ ] Optional: populate the dsm.sys stash per service account (type the password at the prompt) and set SP_MCP_USE_PASSWORD_STASH=1
[ ] Remove SP_ADMIN_PASSWORD_* from .env only if the stash is active (credentialsfile mode still reads them)
[ ] Confirm SP_MCP_ALLOW_ARGV_PASSWORD and SP_MCP_DELIVERY_MODE are not set (removed)
[ ] Set .env permissions: chmod 600 /opt/sp-mcp-server/.env
[ ] Set .env ownership: chown mcp-runner:mcp-runner /opt/sp-mcp-server/.env
[ ] Add sudoers entries for mcp-runner → dsmserv and servermon (if used)
[ ] Set SP_MCP_ENV=production in .env on all production hosts (RG-1)
[ ] Confirm SP_MCP_SKIP_SECURITY_CHECKS is NOT set in production .env (RG-1)
[ ] Verify no main_*.py directly calls load_dotenv() without secure_startup() (RG-2)
```
