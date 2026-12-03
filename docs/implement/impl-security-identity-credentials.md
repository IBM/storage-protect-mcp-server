# Implementation: Identity & Credentials Management

* **Domain**: Identity & Credentials Management
* **Analysis reference**: [`docs/analysis/security-design-analysis.md § 2`](../analysis/security-design-analysis.md)
* **Gaps addressed**: I1, I2, I3, I4, I5, RG-2, RG-3
* **Files changed**: `src/sp_mcp_server/config.py`, `src/sp_mcp_server/cli_wrapper.py`, `src/sp_mcp_server/mcp_factory.py`, `src/sp_mcp_server/commands/base.py`, `src/sp_mcp_server/commands/system/admin.py`, `src/sp_mcp_server/commands/clients/node.py`, all `main_*.py` entry points

---

## Overview

The implementation provides five tiered service-account credentials, password-stash support, keyring-first resolution, startup permission enforcement, bounded session credentials, and delegated execution context. The supported entry points use the atomic startup helper.

The identity and credential areas are implemented to different levels:

| ID | Change | Gaps closed |
|----|--------|-------------|
| CRED-1 | Per-privilege-class `ServerConfig` with module-scoped credential env vars | I1, I5 |
| CRED-2 | No secret on the `dsmadmc` command line: `-CREDENTIALSFILE` for every non-MFA account (service and delegated); `PASSWORDACCESS GENERATE` stash kept as an optional alternative for service accounts; `-ID=` / `-PA=` delivery removed | I2 |
| CRED-3 | `.env` file permission check at startup | I3 |
| CRED-4 | MFA exemption policy — documented + enforced in `ServerConfig.validate()` | I4 |
| CRED-5 | SP server provisioning script — one account set per SP server instance | I1, I5 |
| RG-2 | `secure_startup()` atomic helper; applied to supported entry points; legacy entry-point normalization pending | Partial |
| RG-3 | `_execute_silent_query()` in `BaseCommand`; all password-bearing commands use it | RG-3 |

---

## CRED-1 — Per-Privilege-Class `ServerConfig`

### What to change

**File**: [`src/sp_mcp_server/config.py`](../../src/sp_mcp_server/config.py)

The existing `ServerConfig` holds one `admin_id` / `admin_password` pair. Replace it with a per-module credential map so each enabled server group uses the narrowest possible privilege.

### Implementation

```python
# src/sp_mcp_server/config.py
import os
import stat
import logging
from dataclasses import dataclass, field
from typing import Optional, Dict

logger = logging.getLogger(__name__)

# SINGLE SOURCE OF TRUTH for the privilege vocabulary (imported by
# commands/base.py, mcp_factory.py, http_server.py — none may redefine it).
# The tuple lists valid tier names only; its order carries NO semantics.
PRIVILEGE_TIERS = ("any", "operator", "storage", "policy", "system")

# Satisfaction relation. system satisfies every tier; policy, storage and
# operator are mutually independent; every account satisfies "any".
PRIVILEGE_SATISFIES: Dict[str, frozenset] = {
    "system":   frozenset({"system", "policy", "storage", "operator", "any"}),
    "policy":   frozenset({"policy", "any"}),
    "storage":  frozenset({"storage", "any"}),
    "operator": frozenset({"operator", "any"}),
    "any":      frozenset({"any"}),
}


def privilege_satisfies(account_tier: str, required_tier: str) -> bool:
    """True if an account holding `account_tier` may run a tool requiring `required_tier`."""
    return required_tier in PRIVILEGE_SATISFIES.get(account_tier, frozenset({"any"}))


@dataclass
class ModuleCredential:
    """Credential pair for one SP privilege tier."""
    admin_id: str
    admin_password: str
    privilege: str  # 'system' | 'policy' | 'storage' | 'operator' | 'any'


@dataclass
class ServerConfig:
    # Connection
    server_address: Optional[str]
    server_port: str

    # Per-module credentials (keyed by privilege tier)
    credentials: Dict[str, ModuleCredential] = field(default_factory=dict)

    # Legacy single-credential fallback (used when per-module vars not set)
    admin_id: Optional[str] = None
    admin_password: Optional[str] = None

    # Optional paths
    dsmserv_path: Optional[str] = None
    server_instance_dir: Optional[str] = None
    servermon_path: Optional[str] = None
    servermon_xml_dir: Optional[str] = None
    instance_user: Optional[str] = None

    def credential_for(self, privilege: str) -> Optional[ModuleCredential]:
        """
        Return the narrowest configured credential whose class SATISFIES 'privilege'.

        Selection (no linear walk — policy/storage/operator are independent):
          1. the exact tier, if configured;
          2. for privilege == 'any' only: the narrowest of any, operator, storage,
             policy that is configured;
          3. 'system', if configured;
          4. the legacy single credential (treated as 'system', migration warning);
          5. None  -> the command fails closed.
        A 'policy' credential is NEVER returned for a 'storage' or 'operator' tool,
        and a lower tier is never returned for a higher one.
        """
        if privilege not in PRIVILEGE_TIERS:
            raise ValueError(f"Unknown privilege tier: {privilege}")

        if privilege in self.credentials:
            return self.credentials[privilege]
        if privilege == "any":
            for tier in ("operator", "storage", "policy"):
                if tier in self.credentials:
                    return self.credentials[tier]
        if "system" in self.credentials:
            return self.credentials["system"]

        # Legacy fallback
        if self.admin_id and self.admin_password:
            return ModuleCredential(
                admin_id=self.admin_id,
                admin_password=self.admin_password,
                privilege="system"   # assume worst-case for legacy config
            )
        return None

    def distinct_service_account_ids(self) -> list:
        """Distinct configured service-account ids (startup checks run per ACCOUNT, not per tier)."""
        ids = {c.admin_id for c in self.credentials.values()}
        if self.admin_id and not ids:
            ids.add(self.admin_id)
        return sorted(ids)

    def validate(self) -> bool:
        """At least one credential must be configured."""
        return bool(self.credentials) or bool(self.admin_id and self.admin_password)


def _load_env_permission_check(env_path: str = ".env") -> None:
    """
    CRED-3: Fail fast if the .env file is readable by group or other, or not owned by process UID.
    Called before any secrets are loaded from it.
    """
    if not os.path.exists(env_path):
        return

    # Check symlinks (do not follow planted symlinks)
    lstat_mode = os.lstat(env_path).st_mode
    if stat.S_ISLNK(lstat_mode):
        raise PermissionError(f"SECURITY [CRED-3]: '{env_path}' must not be a symbolic link.")

    st = os.stat(env_path)
    mode = st.st_mode
    if mode & (stat.S_IRGRP | stat.S_IROTH | stat.S_IWGRP | stat.S_IWOTH):
        raise PermissionError(
            f"SECURITY [CRED-3]: '{env_path}' has insecure permissions "
            f"({oct(mode & 0o777)}). Restrict to 600: chmod 600 {env_path}"
        )

    # UID ownership verification (POSIX)
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise PermissionError(
            f"SECURITY [CRED-3]: '{env_path}' is owned by UID {st.st_uid}, but current process is UID {os.getuid()}."
        )


def load_config(env_path: str = ".env") -> ServerConfig:
    """Load configuration from environment variables."""
    _load_env_permission_check(env_path)

    address = os.environ.get("TCPSERVERADDRESS")
    port    = os.environ.get("SP_SERVER_PORT") or os.environ.get("TCPPORT") or "1500"

    # ── Per-module credentials (CRED-1) ───────────────────────────────────
    credentials: Dict[str, ModuleCredential] = {}

    _module_map = {
        "system":   ("SP_ADMIN_ID_SYSTEM",   "SP_ADMIN_PASSWORD_SYSTEM"),
        "policy":   ("SP_ADMIN_ID_POLICY",   "SP_ADMIN_PASSWORD_POLICY"),
        "storage":  ("SP_ADMIN_ID_STORAGE",  "SP_ADMIN_PASSWORD_STORAGE"),
        "operator": ("SP_ADMIN_ID_OPERATOR", "SP_ADMIN_PASSWORD_OPERATOR"),
        "any":      ("SP_ADMIN_ID_READONLY", "SP_ADMIN_PASSWORD_READONLY"),
    }
    for privilege, (id_var, pw_var) in _module_map.items():
        admin_id  = os.environ.get(id_var)
        admin_pwd = os.environ.get(pw_var)
        if admin_id and admin_pwd:
            credentials[privilege] = ModuleCredential(
                admin_id=admin_id,
                admin_password=admin_pwd,
                privilege=privilege
            )

    # ── Legacy single-credential fallback ─────────────────────────────────
    legacy_id  = os.environ.get("SP_ADMIN_ID")
    legacy_pwd = os.environ.get("SP_ADMIN_PASSWORD")
    if legacy_id and legacy_pwd and not credentials:
        logger.warning(
            "CRED-1: Using legacy single-credential SP_ADMIN_ID/SP_ADMIN_PASSWORD. "
            "Migrate to per-module credentials (SP_ADMIN_ID_SYSTEM, etc.) "
            "for least-privilege operation."
        )

    return ServerConfig(
        server_address=address,
        server_port=port,
        credentials=credentials,
        admin_id=legacy_id,
        admin_password=legacy_pwd,
        dsmserv_path=os.environ.get("SP_DSMSERV_PATH"),
        server_instance_dir=os.environ.get("SP_SERVER_INSTANCE_DIR"),
        servermon_path=os.environ.get("SP_SERVERMON_PATH"),
        servermon_xml_dir=os.environ.get("SP_SERVERMON_XML_DIR"),
        instance_user=os.environ.get("SP_INSTANCE_USER"),
    )
```

### Credential selection matrix (required unit tests)

Every row is a unit test of `credential_for()`; every configured-set uses the real `PRIVILEGE_SATISFIES`.

| Configured tiers | Requested | Expected result |
|------------------|-----------|-----------------|
| `any` | `system` | `None` |
| `system` | `any` | `system` account (only satisfying account) |
| `policy` | `storage` | `None` (policy does not satisfy storage) |
| `storage` | `policy` | `None` |
| `any` + `system` | `operator` | `system` account |
| `operator` + `system` | `any` | `operator` account (narrowest) |
| all five | each tier | the exact-tier account |
| none, legacy `SP_ADMIN_ID` set | any tier | legacy credential (warning logged) |
| none | any tier | `None` |

### Wiring: per-tool credential binding

Selecting the credential inside `credential_for()` is not sufficient if every command shares one wrapper constructed with `privilege="system"`. The design requires per-tool resolution in **service-account mode** (delegated/dynamic executions keep using the session's own credentials):

* **Option A (preferred) — resolved per call.** `BaseCommand` passes its `required_privilege` to the CLI wrapper on each execution (`self.cli.execute(cmd, privilege=self.required_privilege, timeout=...)`), and the wrapper evaluates `credential_for(privilege)` per call. The constructor default (`system`) is used only for infrastructure calls (startup discovery).
* **Option B — wrapper per tier.** `create_mcp_server()` builds one `DsmAdmcWrapper(config, privilege=tier)` per distinct `required_privilege` among registered tools and passes the matching wrapper to each command.

A single process-wide `system` wrapper shared by all tools is **not** acceptable: it defeats per-tier service accounts.

Startup validation (`_validate_session_security`, ACC-2 discovery) iterates **distinct service accounts** (`distinct_service_account_ids()`), not tiers, because narrowest-satisfying selection can return the same account for several tiers.

### Environment variable reference

| Variable | Privilege tier | Example value |
|----------|---------------|---------------|
| `SP_ADMIN_ID_SYSTEM` | System | `mcp-svc-system` |
| `SP_ADMIN_PASSWORD_SYSTEM` | System | *(from stash or keyring)* |
| `SP_ADMIN_ID_POLICY` | Policy | `mcp-svc-policy` |
| `SP_ADMIN_PASSWORD_POLICY` | Policy | *(from stash or keyring)* |
| `SP_ADMIN_ID_STORAGE` | Storage | `mcp-svc-storage` |
| `SP_ADMIN_PASSWORD_STORAGE` | Storage | *(from stash or keyring)* |
| `SP_ADMIN_ID_OPERATOR` | Operator | `mcp-svc-operator` |
| `SP_ADMIN_PASSWORD_OPERATOR` | Operator | *(from stash or keyring)* |
| `SP_ADMIN_ID_READONLY` | Any (read-only) | `mcp-svc-readonly` |
| `SP_ADMIN_PASSWORD_READONLY` | Any (read-only) | *(from stash or keyring)* |
| `SP_ADMIN_ID` | Legacy fallback | *(deprecated)* |
| `SP_ADMIN_PASSWORD` | Legacy fallback | *(deprecated)* |

### `.env` file example (minimum read-only deployment)

```dotenv
# .env — permissions must be 600
TCPSERVERADDRESS=sp-server-01.example.com
SP_SERVER_PORT=1500

SP_ADMIN_ID_READONLY=mcp-svc-readonly
SP_ADMIN_PASSWORD_READONLY=<strong-password>
```

---

## CRED-2 — No Secret on the `dsmadmc` Command Line (`-CREDENTIALSFILE`)

### What to change

**Files**: [`src/sp_mcp_server/cli_wrapper.py`](../../src/sp_mcp_server/cli_wrapper.py), [`src/sp_mcp_server/main.py`](../../src/sp_mcp_server/main.py), [`src/sp_mcp_server/config.py`](../../src/sp_mcp_server/config.py)

This section **replaces** the earlier "omit `-PA=` when the stash is on, keep `-PA=` otherwise" behaviour and the "delivery spike" (O1–O4: pty, stdin, `-MACRO=` start-up option, host hardening). IBM documents `-CREDENTIALSFILE` as the preferred secure alternative to `-ID` / `-PASSWORD` ([Issuing commands from the administrative client, 8.2.2](https://www.ibm.com/docs/en/storage-protect/8.2.2?topic=line-issuing-commands-from-administrative-client)):

```
dsmadmc -credentialsfile=secretpwdfile -dataonly=yes
```

Its documented restriction: **it cannot be used with administrator IDs configured for multifactor authentication (MFA).** Service accounts are `MFAREQUIRED=NO` (CRED-4), so they are unaffected; an MFA human administrator cannot be delegated (see "Behaviour change" below). No pty, stdin or `-MACRO=` start-up form is used: IBM does not document them as credential sources.

| Account kind | Delivery to `dsmadmc` |
|--------------|-----------------------|
| Service account, stash off (default) | `-CREDENTIALSFILE=<per-call file>` |
| Service account, `SP_MCP_USE_PASSWORD_STASH=1` | `-ID=<id>` only; password read from the `dsm.sys` stash |
| Delegated (dynamic) session | `-CREDENTIALSFILE=<per-call file>` |
| Secret inside the command text (`REGISTER ADMIN …`, `DEFINE CONNECTION …`) | credentials as above, **plus** the command in a macro file run with the documented `MACRO` command |

### Implementation

```python
# src/sp_mcp_server/cli_wrapper.py

import os, secrets, shutil, stat, tempfile
from contextlib import contextmanager

# Credentials-file layout (IBM): plain text, exactly two lines -- line 1 the administrator ID,
# line 2 the password, each starting in column 1, no blanks or other characters.
# It is produced in exactly one place: _credentials_file_content().


class _CredentialsUnavailable(RuntimeError):
    """Raised when a private credentials file cannot be created safely."""


def _cred_dir() -> str:
    """Return the private directory for per-call secret files (created 0700)."""
    base = os.environ.get("SP_MCP_CRED_DIR")
    if not base:
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        base = os.path.join(runtime, "sp-mcp") if runtime else f"/dev/shm/sp-mcp-{os.getuid()}"
    os.makedirs(base, mode=0o700, exist_ok=True)
    st = os.lstat(base)
    if (
        stat.S_ISLNK(st.st_mode)
        or st.st_uid != os.getuid()
        or (st.st_mode & 0o077)
    ):
        raise _CredentialsUnavailable("credential directory is not private to this user")
    return base


@contextmanager
def _secret_file(content: str, suffix: str):
    """Write *content* to a new 0600 file and always remove it afterwards.

    O_EXCL + mode at creation: no race window where the file is group/world readable,
    and a pre-existing path (symlink, squatter) aborts the call instead of being reused.
    """
    path = os.path.join(_cred_dir(), f"{secrets.token_hex(16)}{suffix}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        yield path
    finally:
        try:
            with open(path, "r+b") as fh:           # best-effort overwrite before unlink
                fh.write(b"\0" * max(1, os.path.getsize(path)))
        except OSError:
            pass
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def _credentials_file_content(admin_id: str, password: str) -> str:
    """Two-line IBM credentials-file body, or raise if the pair cannot be represented.

    The format has no quoting or escaping, so a value that is empty, contains a control
    character (including CR/LF) or has leading/trailing blanks would shift the lines or change
    what dsmadmc reads. Such credentials are refused rather than altered; the error never
    contains the value.
    """
    for value in (admin_id, password):
        if not value or _CONTROL_CHARS.search(value) or value != value.strip():
            raise _CredentialsUnavailable("credential cannot be written to a credentials file")
    return f"{admin_id}\n{password}\n"


def write_credentials_file(admin_id: str, password: str):
    """Context manager yielding the path of a per-call credentials file."""
    return _secret_file(_credentials_file_content(admin_id, password), ".cred")


# Macro files interpret %<digit> substitution, /* */ comments and a trailing '-' as a
# continuation. A secret containing them would be altered silently, so refuse (fail closed).
_MACRO_UNSAFE = re.compile(r"%\d|/\*|\*/|-\s*$", re.MULTILINE)


def _check_macro_safe(command: str) -> None:
    if _MACRO_UNSAFE.search(command):
        raise _CommandRejected(
            "VALIDATION_ERROR: value contains characters not supported for secure delivery."
        )
```

`_build_argv()` is the only place that assembles the `dsmadmc` vector. It never receives a password:

```python
def _build_argv(self, tokens, *, cred_path=None, admin_id=None, use_stash=False):
    args = [self.executable, "-NOConfirm", "-DATAONLY=YES", "-COMMAdelimited"]
    if use_stash:
        args.append(f"-ID={admin_id}")              # not a secret; password comes from the stash
    else:
        args.append(f"-CREDENTIALSFILE={cred_path}")  # replaces -ID= and -PA=
    if os.environ.get("SP_SERVER_NAME"):
        args.append(f"-SE={os.environ['SP_SERVER_NAME']}")
    args.extend(tokens)
    return args
```

`execute()` and `execute_silent()` resolve the credential (delegated `ContextVar` first, else `ServerConfig.credential_for(privilege)`) and share one runner. They differ only in logging and in whether the command text itself is a secret:

```python
def _run(self, command, admin_id, password, *, use_stash, secret_command, timeout):
    tokens = _check_command(command)
    with contextlib.ExitStack() as stack:
        cred_path = None if use_stash else stack.enter_context(
            write_credentials_file(admin_id, password))
        if secret_command:
            _check_macro_safe(command)
            macro = stack.enter_context(_secret_file(command + "\n", ".mac"))
            tokens = ["macro", macro]               # documented MACRO command, run in the batch session
        args = self._build_argv(tokens, cred_path=cred_path, admin_id=admin_id, use_stash=use_stash)
        return _run_subprocess(args, timeout=timeout)
```

* `execute_silent()` calls `_run(..., secret_command=True)`; `execute()` calls it with `False`.
* `authenticate_session` verification keeps using `execute_silent()`; it now reaches `dsmadmc` through `-CREDENTIALSFILE`.
* `_CredentialsUnavailable` (including an ID or password the two-line file cannot represent) returns `("", "Credential delivery unavailable.", 1)`. **There is no fallback to `-PA=`, `-PASSWORD`, stdin or a pty.**
* MFA administrators: a non-zero exit with an authentication error during `authenticate_session` is reported as the same generic failure as a wrong password.

Removed from the source (and from the tests that exercised them):

| Remove | Where |
|--------|-------|
| `-ID=` / `-PA=` construction, `args.insert(4, f"-PA=…")` | `_build_argv()` |
| `_warn_argv_password()`, `_ARGV_PW_WARNED` | `cli_wrapper.py` |
| `_warn_macro_mode()`, `_MACRO_WARNED`, `SP_MCP_DELIVERY_MODE`, `-MACRO=` argument and its `tempfile`/`chmod` block in `execute_silent()` | `cli_wrapper.py` |
| `enforce_argv_password_policy()`, `SP_MCP_ALLOW_ARGV_PASSWORD` | `main.py` |

Startup (`enforce_credential_delivery()` in `main.py`, before `create_mcp_server`) calls `startup_credential_check()`: it validates the private directory via `_cred_dir()` and deletes `*.cred` / `*.mac` files older than `SP_MCP_MAX_TIMEOUT + 60 s` left by a crash. Failure exits non-zero with a message that names `SP_MCP_CRED_DIR`, not the credential. No extra `QUERY STATUS` is issued: the existing NET-1 `QUERY ADMIN` check that follows already authenticates through the credentials file and is the live self-test.

### Behaviour change

* **MFA human administrators cannot be delegated.** IBM: `-CREDENTIALSFILE` cannot be used with MFA administrator IDs. `authenticate_session` fails closed (generic message). They continue to use the service tier their OIDC scope maps to, or a dedicated non-MFA delegate account. Document this in the user guide.
* **Credentials the file cannot represent are refused.** An ID or password that is empty, contains a control character (CR/LF included) or has leading/trailing blanks cannot be written in IBM's two-line format without changing its meaning, so the call fails closed.
* Secret-bearing commands run through `MACRO`. Output is processed with the same `-DATAONLY=YES -COMMAdelimited` options. **Confirmed (O-4e):** with `-DATAONLY=YES` the macro run suppresses the `ANS8000I` command-echo lines and the `ANS8001I` / `ANS8002I` return-code summary from stdout, still prints `ANR…` messages, and propagates a failing command's return code to the `dsmadmc` exit status. The wrapper reads success or failure from the exit status and never parses stdout; `-DATAONLY=YES` is load-bearing and is commented as such in `_build_argv()`.
* Values containing `%<digit>`, `/*`, `*/` or a trailing `-` are rejected for secret-bearing commands instead of being escaped.

### Confirmed `dsmadmc` behaviour (O-4b–O-4e)

O-4a (file layout) was resolved by IBM's documentation: a plain-text file of exactly two lines (ID on line 1, password on line 2, each in column 1, no blanks or other characters), kept in a directory only the owner can access with owner-only permissions. O-4b–O-4e are **confirmed** against a real `dsmadmc` (2026-12-03):

| # | Question | Confirmed | Implementation consequence |
|---|----------|-----------|----------------------------|
| O-4b | Combination with `-SE=` and with `PASSWORDACCESS GENERATE` | **Yes**, they combine | No code change. One `dsm.sys` stanza serves stash-backed service accounts (`-ID=` only) and file-backed delegated sessions. `_build_argv()` still emits exactly one of `-ID=` / `-CREDENTIALSFILE=` and always `-SE=` when `SP_SERVER_NAME` is set |
| O-4c | Does `dsmadmc` read the file once, rewrite it, or change its mode? | **Read only**; no rewrite, no permission or ownership change | No change and no locking. `_secret_file()` sets the mode at creation, never calls `chmod`, and keeps the overwrite-then-unlink in `finally` as defence in depth |
| O-4d | Exit code and message when the file is missing, unreadable or malformed | **Standard `dsmadmc` batch behaviour and authentication error codes** | No specific code or message is assumed. Any non-zero exit is returned as a failed call and is never retried through another credential channel; `authenticate_session` keeps reporting the same generic failure |
| O-4e | Output of `macro <file>` with `-DATAONLY=YES -COMMAdelimited` | `ANS8000I` echo and `ANS8001I` / `ANS8002I` summary suppressed; `ANR…` messages printed; failing command's return code becomes the process exit status | The macro text (which may carry a secret) is not reflected in stdout. Result is read from the exit status; stdout is passed through unparsed |

These facts live in one place in the source: the comment block above `_SECRET_FILE_SUFFIXES` in [`cli_wrapper.py`](../../src/sp_mcp_server/cli_wrapper.py). [`config/dsm.sys.template`](../../config/dsm.sys.template) notes that `PASSWORDACCESS GENERATE` and `-CREDENTIALSFILE` coexist.

### Acceptance criteria

* The password is **absent from `/proc/<pid>/cmdline` and `ps`**, and so is the admin ID in credentials-file mode.
* Files are `0600`, created with `O_EXCL` inside a `0700` directory owned by the runner, and removed in `finally` on success, failure, timeout and `KeyboardInterrupt`.
* A symlink or existing file at the target path aborts the call.
* `execute()` and `execute_silent()` build identical vectors for the same credential (modulo the `macro` tokens).
* Nothing is logged that contains the ID, password or file contents.
* The call timeout still applies, and the file is removed when it fires.

### Tests

| Test | Asserts |
|------|---------|
| `TestArgvPassword::test_delegated_password_absent_from_argv` | `xfail` removed; delegated password **and** ID absent from every argv element; both present in the credentials file |
| `test_credentials_file_has_exactly_two_lines` | File content is exactly `"<ID>\n<password>\n"` (IBM layout, no extra characters) |
| `test_unrepresentable_credentials_rejected`, `test_empty_value_not_writable` | Empty, CR/LF/control-character and leading/trailing-blank values are refused; `dsmadmc` is not started; value not logged |
| `test_service_password_absent_from_argv_without_stash` | Same for service accounts with the stash off |
| `test_credentials_file_mode_0600_and_removed` | Fake `dsmadmc` records the file's mode while it runs; file gone afterwards |
| `test_files_removed_on_failure_paths` (non-zero / exception / timeout) and `test_files_removed_on_keyboard_interrupt` | Files are removed on every exit path |
| `test_credentials_file_not_reused_or_followed` | A symlink planted at the target path aborts the call and is not written through |
| `test_cred_dir_must_be_private`, `test_cred_dir_symlink_rejected` | Group/world-accessible or symlinked `SP_MCP_CRED_DIR` raises `_CredentialsUnavailable` |
| `test_no_fallback_to_password_argument` | With a non-private credential directory the call returns `Credential delivery unavailable.`, `dsmadmc` is never started, nothing is logged |
| `test_stash_mode_passes_id_only`, `test_stash_mode_works_without_credentials_dir` | `SP_MCP_USE_PASSWORD_STASH=1`: `-ID=` only, no password, no credentials file, works without a usable credential directory |
| `test_secret_command_delivered_via_macro_command`, `test_plain_execute_does_not_use_macro` | `REGISTER ADMIN` text is absent from argv; argv ends with `macro <path>`; macro file `0600` and removed; plain `execute()` does not use `MACRO` |
| `test_macro_unsafe_value_rejected` | `%1`, `/*`, `*/`, trailing `-` rejected with `VALIDATION_ERROR`; value not echoed or logged; nothing written to disk |
| `test_startup_check_*`, `test_startup_guard_exits_nonzero_with_actionable_message` | Fail closed with a non-private directory; stale-file sweep only removes old `*.cred`/`*.mac`; message names `SP_MCP_CRED_DIR` |
| `test_argv_policy_symbols_removed` | `enforce_argv_password_policy`, `_warn_argv_password`, `_warn_macro_mode`, `SP_MCP_DELIVERY_MODE`, `SP_MCP_ALLOW_ARGV_PASSWORD`, `-MACRO=` are gone |
| `TestDsmadmcConfirmedBehaviour` (13 tests) | Pins the wrapper behaviour that depends on O-4b–O-4e: `-CREDENTIALSFILE` with `-SE=`; delegated call uses a file while the stash is on for service accounts (O-4b); mode set once at creation, no `chmod`, no locking (O-4c); every non-zero exit (1, 2, 8, 137) is a failed call, not retried, files removed (O-4d); `-DATAONLY=YES` always passed, macro failure read from the exit status, success output passed through unparsed, secret never logged on a macro failure (O-4e) |
| `TestDelegatedSubprocess::test_delegated_credentials_passed_to_subprocess` | Inverted: `-CREDENTIALSFILE=` present, `-ID=` / `-PA=` absent |
| `TestDynamicAuthHardening::test_mfa_admin_fails_authenticate_like_wrong_password` | Same response and rate-limit accounting as a wrong password |

`tests/conftest.py` adds an autouse fixture that points `SP_MCP_CRED_DIR` at a private `tmp_path` directory so no test touches the real runtime directory.

Removed tests: `test_argv_password_warning_logged_once`, `test_http_transport_refuses_argv_password_without_opt_in`, `test_http_transport_allowed_with_stash_or_opt_in`, `test_stdio_transport_not_restricted` (their subject no longer exists).

### Stash population (optional, service accounts only)

```bash
# Set DSM_CONFIG to point at the hardened dsm.sys (see NET-3)
export DSM_CONFIG=/opt/sp-mcp-server/config/dsm.sys

# Run interactively once; type the password at the prompt (never put it on the command line)
dsmadmc -id=mcp-svc-readonly -se=SP_SERVER_1
# IBM SP writes an encrypted stash entry; later calls need no password

# Verify the stash works without a password argument
dsmadmc -id=mcp-svc-readonly "QUERY STATUS"
```

### Enabling stash mode (optional)

```dotenv
# .env — only if the stash is populated for every service account
SP_MCP_USE_PASSWORD_STASH=1
```

With the stash on, `SP_ADMIN_PASSWORD_*` may be removed from `.env`. With the stash off (the default) they are still required, because the credentials file is generated from them.

---

## CRED-3 — `.env` File Permission Check at Startup

### What to change

**File**: [`src/sp_mcp_server/config.py`](../../src/sp_mcp_server/config.py) — already included in the CRED-1 implementation above as `_load_env_permission_check()`.

**File**: [`src/sp_mcp_server/main.py`](../../src/sp_mcp_server/main.py)

Wrap the `load_dotenv()` call so the permission check runs before `dotenv` reads the file:

```python
# src/sp_mcp_server/main.py

from dotenv import load_dotenv
from .config import _load_env_permission_check

# ── CRED-3: check permissions before loading secrets ──
try:
    _load_env_permission_check(".env")
except PermissionError as exc:
    import sys
    print(f"ERROR: {exc}", file=sys.stderr)
    sys.exit(1)

load_dotenv()
```

### Apply the same guard in all supported `main*.py` entry points

All supported entry points should use `secure_startup()`; retain this check in CI when adding new entry points.

Each standalone entry point (`main_clients_core.py`, `main_system_admin.py`, etc.) calls `load_dotenv()` directly. Add the same guard to each. A helper in `main.py` can be imported:

```python
# src/sp_mcp_server/main.py — export the guard
def check_env_file_permissions() -> None:
    from .config import _load_env_permission_check
    try:
        _load_env_permission_check(".env")
    except PermissionError as exc:
        import sys
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
```

```python
# src/sp_mcp_server/main_clients_core.py (and all other main_*.py)
from .main import check_env_file_permissions
check_env_file_permissions()
load_dotenv()
```

### OS enforcement (applied during deployment)

```bash
# Restrict .env to owner-read/write only
chmod 600 /opt/sp-mcp-server/.env
chown mcp-runner:mcp-runner /opt/sp-mcp-server/.env
```

---

## CRED-4 — MFA Exemption Policy

### What to document

**File**: New section in [`docs/guides/configure-guide.md`](../guides/configure-guide.md)

IBM SP's `MFAREQUIRED=YES` (`REGISTER ADMIN` / `UPDATE ADMIN`) requires a TOTP passcode on every interactive login. `dsmadmc` run non-interactively (as done by this MCP server) cannot satisfy a TOTP challenge. Service accounts must therefore be explicitly exempt.

This is a deliberate security trade-off. The compensating controls are:

| Compensating control | Where implemented |
|---------------------|-------------------|
| `SESSIONSECURITY=STRICT` (TLS 1.2+) | `impl-security-network.md § NET-1` |
| `-CREDENTIALSFILE` (or encrypted stash) / no password on CLI | `impl-security-identity-credentials.md § CRED-2` |
| 30-day password expiration | SP server provisioning (§ CRED-5 below) |
| Account lockout after 5 bad attempts | `impl-security-policy.md § POL-3` |
| LDAP-backed credentials (if available) | `impl-security-integrations.md § INT-1` |

### SP commands — MFA exemption (explicit, documented)

```
* MCP service accounts are explicitly MFAREQUIRED=NO.
* This is intentional: dsmadmc cannot satisfy TOTP interactively.
* Compensating controls are documented in impl-security-identity-credentials.md.
UPDATE ADMIN mcp-svc-system   MFAREQUIRED=NO
UPDATE ADMIN mcp-svc-storage  MFAREQUIRED=NO
UPDATE ADMIN mcp-svc-policy   MFAREQUIRED=NO
UPDATE ADMIN mcp-svc-operator MFAREQUIRED=NO
UPDATE ADMIN mcp-svc-readonly MFAREQUIRED=NO
```

### SP commands — MFA required for human admins

```
* All human administrators must use TOTP MFA.
UPDATE ADMIN <human-admin-name> MFAREQUIRED=YES
```

---

## CRED-5 — SP Server Provisioning Script

### What to add

The referenced provisioning script is not present in the audited repository tree. Add it as a deployment artifact or change all documentation links to the authoritative external runbook.

**New file**: `scripts/provision-sp-service-accounts.sh`

This script is run once on each IBM SP server to create the five tiered service accounts. It is idempotent — accounts that already exist receive `UPDATE ADMIN` instead of `REGISTER ADMIN`.

```bash
#!/usr/bin/env bash
# scripts/provision-sp-service-accounts.sh
#
# Provisions five MCP service accounts on the IBM SP server.
# CRED-2: no password is placed on any command line. The bootstrap administrator signs in with
# -CREDENTIALSFILE, and commands that carry a new account's password run from a 0600 macro file.
#
# Prerequisites:
#   - A system-privileged, non-MFA SP admin whose credentials file is named in SP_ADMIN_CREDENTIALS_FILE
#     (-CREDENTIALSFILE cannot be used with MFA administrators; the file holds the ID on line 1 and the password on line 2).
#   - IBM SP v8.1.16+ (MINPWLENGTH defaults to 15).
#
# Variables: set these before running, or export in the calling shell.
: "${SP_ADMIN_CREDENTIALS_FILE:?SP_ADMIN_CREDENTIALS_FILE must be set}"
: "${MCP_PWD_READONLY:?MCP_PWD_READONLY must be set}"
: "${MCP_PWD_OPERATOR:?MCP_PWD_OPERATOR must be set}"
: "${MCP_PWD_STORAGE:?MCP_PWD_STORAGE must be set}"
: "${MCP_PWD_POLICY:?MCP_PWD_POLICY must be set}"
: "${MCP_PWD_SYSTEM:?MCP_PWD_SYSTEM must be set}"

set -euo pipefail
umask 077                                    # every temp file below is created 0600

DSMADMC_OPTS="-NOConfirm -DATAONLY=YES -credentialsfile=${SP_ADMIN_CREDENTIALS_FILE}"
WORKDIR="$(mktemp -d)"                       # 0700
trap 'rm -rf "${WORKDIR}"' EXIT

run_sp() {                                   # commands without a secret
    dsmadmc $DSMADMC_OPTS "$@"
}

run_sp_secret() {                            # command text contains a password: send it via MACRO
    local mac="${WORKDIR}/$$.$RANDOM.mac"
    printf '%s\n' "$1" > "${mac}"
    dsmadmc $DSMADMC_OPTS "macro ${mac}"
    rm -f "${mac}"
}

echo "=== Provisioning MCP service accounts on SP server ==="

# ── Read-only (any-admin, no privilege class) ──────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-readonly ${MCP_PWD_READONLY} CONTACT='MCP readonly service account'"
run_sp "UPDATE ADMIN mcp-svc-readonly SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Operator ───────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-operator ${MCP_PWD_OPERATOR} CONTACT='MCP operator service account'"
run_sp "GRANT AUTHORITY mcp-svc-operator CLASSES=OPERATOR"
run_sp "UPDATE ADMIN mcp-svc-operator SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Storage ────────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-storage ${MCP_PWD_STORAGE} CONTACT='MCP storage service account'"
run_sp "GRANT AUTHORITY mcp-svc-storage CLASSES=STORAGE"
run_sp "UPDATE ADMIN mcp-svc-storage SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Policy ─────────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-policy ${MCP_PWD_POLICY} CONTACT='MCP policy service account'"
run_sp "GRANT AUTHORITY mcp-svc-policy CLASSES=POLICY"
run_sp "UPDATE ADMIN mcp-svc-policy SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── System ─────────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-system ${MCP_PWD_SYSTEM} CONTACT='MCP system service account'"
run_sp "GRANT AUTHORITY mcp-svc-system CLASSES=SYSTEM"
run_sp "UPDATE ADMIN mcp-svc-system SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Verify ─────────────────────────────────────────────────────────────
echo "=== Verifying accounts ==="
run_sp "QUERY ADMIN mcp-svc-* FORMAT=DETAILED" | grep -E "(Admin Name|System Priv|Storage Priv|Policy Priv|Operator Priv|Session Security|MFAR)"

echo "=== Done. Run provision-sp-service-accounts.sh on each SP server ==="
```

### Usage

```bash
export SP_ADMIN_CREDENTIALS_FILE=/secure/path/sp-bootstrap.cred   # 0600, owned by the operator; no ID/password on any command line
export MCP_PWD_READONLY=$(openssl rand -base64 20)
export MCP_PWD_OPERATOR=$(openssl rand -base64 20)
export MCP_PWD_STORAGE=$(openssl rand -base64 20)
export MCP_PWD_POLICY=$(openssl rand -base64 20)
export MCP_PWD_SYSTEM=$(openssl rand -base64 20)

# Store these generated passwords securely before running
echo "mcp-svc-readonly: $MCP_PWD_READONLY"
echo "mcp-svc-operator: $MCP_PWD_OPERATOR"
echo "mcp-svc-storage:  $MCP_PWD_STORAGE"
echo "mcp-svc-policy:   $MCP_PWD_POLICY"
echo "mcp-svc-system:   $MCP_PWD_SYSTEM"

bash scripts/provision-sp-service-accounts.sh
```

---

## Verification Checklist

```bash
# CRED-1: Per-module credential loading
SP_ADMIN_ID_READONLY=mcp-svc-readonly \
SP_ADMIN_PASSWORD_READONLY=test \
python3 -c "
from sp_mcp_server.config import load_config
c = load_config()
cred = c.credential_for('any')
assert cred.privilege == 'any', cred
# CRED-1: a lower tier is never returned for a higher one, and policy never satisfies storage
assert c.credential_for('system') is None
print('CRED-1 OK:', cred.admin_id)
"

# CRED-1 (wiring): with all five accounts configured, a storage-tier tool runs as the
# storage account -- assert the -ID= value in the captured subprocess args.

# CRED-2: neither the password nor the ID appears in the dsmadmc argument vector, and the
# per-call credentials file is 0600 while dsmadmc runs and gone afterwards.
# (Uses a fake dsmadmc, so it proves the delivery mechanics only; the behaviour of a real dsmadmc, O-4b-O-4e, is confirmed and recorded above.)
SP_MCP_CRED_DIR=$(mktemp -d) \
python3 -c "
import os, stat, unittest.mock
from sp_mcp_server.cli_wrapper import DsmAdmcWrapper
from sp_mcp_server.config import ServerConfig, ModuleCredential
cfg = ServerConfig(server_address='localhost', server_port='1500',
                   credentials={'any': ModuleCredential('test-id', 'test-pw', 'any')})
w = DsmAdmcWrapper(cfg, privilege='any')   # default privilege is 'system'; no system credential here
seen = {}
def fake_run(args, **kw):
    path = next(a.split('=', 1)[1] for a in args if a.startswith('-CREDENTIALSFILE='))
    seen['mode'] = stat.S_IMODE(os.stat(path).st_mode)
    seen['path'] = path
    seen['argv'] = ' '.join(args)
    return unittest.mock.MagicMock(returncode=0, stdout='', stderr='')
with unittest.mock.patch('subprocess.run', side_effect=fake_run):
    w.execute('QUERY STATUS')
assert 'test-pw' not in seen['argv'] and 'test-id' not in seen['argv'], seen['argv']
assert '-PA=' not in seen['argv'] and '-ID=' not in seen['argv'], seen['argv']
assert seen['mode'] == 0o600, oct(seen['mode'])
assert not os.path.exists(seen['path']), 'credentials file was not removed'
print('CRED-2 OK: no secret in argv; file 0600 and removed')
"

# CRED-3: .env permission check
echo "test=1" > /tmp/test.env && chmod 644 /tmp/test.env
python3 -c "
from sp_mcp_server.config import _load_env_permission_check
try:
    _load_env_permission_check('/tmp/test.env')
    print('FAIL: should have raised')
except PermissionError as e:
    print('CRED-3 OK:', e)
"
rm /tmp/test.env
```

---

## RG-2 — `secure_startup()`: Atomic Entry-Point Guard (CRED-3 extension)

**Current status:** Implemented for the supported entry points. Keep the entry-point inventory test in CI.

### Problem

CRED-3 requires every `main_*.py` entry point to call `check_env_file_permissions()` before `load_dotenv()`. Inspection found that 14 newer module-specific entry points called only `load_dotenv()` — the permission check was silently omitted.

### What changed

**File**: [`src/sp_mcp_server/config.py`](../../src/sp_mcp_server/config.py)

A new `secure_startup()` helper combines both operations atomically:

```python
def secure_startup(env_path: str = ".env") -> None:
    """CRED-3 / RG-2: Atomic permission check + dotenv load."""
    check_env_file_permissions(env_path)
    try:
        from dotenv import load_dotenv
        load_dotenv(env_path)
    except ImportError:
        pass
```

**All 15 `main_*.py` entry points** now use `secure_startup()` instead of separate `check_env_file_permissions()` + `load_dotenv()` calls:

```python
# Before (RG-2 gap):
from dotenv import load_dotenv
load_dotenv()

# After (RG-2 fixed):
from .config import secure_startup
secure_startup()
```

### Entry points updated

All 15 entry points now call `secure_startup()`:
`main.py`, `main_ops.py`, `main_ops_maintenance.py`, `main_ops_protection.py`, `main_ops_rules.py`, `main_clients_core.py`, `main_clients_config.py`, `main_policies_lifecycle.py`, `main_policies_management.py`, `main_storage_device.py`, `main_storage_hardware.py`, `main_storage_pools.py`, `main_system_admin.py`, `main_system_config.py`, `main_volumes.py`

### For new entry points

Any future `main_*.py` must use the same pattern. `secure_startup()` is the single canonical hook — do not split the permission check from `load_dotenv()`.

### Automated test coverage

[`tests/test_sec_startup.py::TestSecureStartup`](../../tests/test_sec_startup.py) and `TestEnvFilePermissions`

---

## RG-3 — `_execute_silent_query()`: Silent Execution for Password-Bearing Commands

### Problem

`execute_silent()` was added to `DsmAdmcWrapper` for `DefineConnection` / `UpdateConnection` (INT-3). However, `REGISTER ADMIN`, `UPDATE ADMIN <pwd>`, `REGISTER NODE`, and `UPDATE NODE <pwd>` commands all build a command string with the plaintext password and then call `_execute_simple_query()` → `execute()` → `logger.info(command)`. Node and admin passwords appeared in `mcp-server.log`.

### What changed

**File**: [`src/sp_mcp_server/commands/base.py`](../../src/sp_mcp_server/commands/base.py)

New helper on `BaseCommand`:

```python
def _execute_silent_query(self, query_cmd: str) -> str:
    """RG-3: Execute a command without logging the command string.
    Use for commands whose string contains a plaintext password."""
    stdout, stderr, code = self.cli.execute_silent(query_cmd)
    if code != 0:
        return self._format_command_error("Error executing command:", stdout, stderr)
    return stdout
```

**Files**: [`commands/system/admin.py`](../../src/sp_mcp_server/commands/system/admin.py), [`commands/clients/node.py`](../../src/sp_mcp_server/commands/clients/node.py)

| Command | Before | After |
|---------|--------|-------|
| `DefineAdmin.execute()` — `REGISTER ADMIN <name> <pwd>` | `_execute_simple_query` | `_execute_silent_query` |
| `UpdateUser.execute()` — `UPDATE ADMIN <name> <pwd>` (with password) | `_execute_simple_query` | `_execute_silent_query` |
| `UpdateUser.execute()` — contact-only update | `_execute_simple_query` | `_execute_simple_query` (unchanged) |
| `RegisterNode.execute()` — `REGISTER NODE <name> <pwd> DOMAIN=` | `_execute_simple_query` | `_execute_silent_query` |
| `UpdateNode.execute()` — `UPDATE NODE <name> <pwd>` (with password) | `_execute_simple_query` | `_execute_silent_query` |
| `UpdateNode.execute()` — domain/contact-only update | `_execute_simple_query` | `_execute_simple_query` (unchanged) |

### SP commands requiring silent execution (complete list)

Any SP command that embeds a credential as a positional or named argument must use `_execute_silent_query()`:

- `REGISTER ADMIN <name> <password>`
- `UPDATE ADMIN <name> <password>`
- `REGISTER NODE <name> <password> DOMAIN=<domain>`
- `UPDATE NODE <name> <password>`
- `DEFINE SERVER <name> ... PASSWORD=<password>` (if implemented)

### Automated test coverage

[`tests/test_sec_password_commands.py::TestPasswordCommandsSilentExecution`](../../tests/test_sec_password_commands.py)

