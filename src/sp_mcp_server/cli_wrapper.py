import subprocess
import shutil
import os
import glob
import re
import secrets
import shlex
import stat
import time
import contextlib
import contextvars
from typing import Iterator, List, Tuple, Dict, Any, Optional
import logging

from .config import ServerConfig, get_max_timeout

logger = logging.getLogger(__name__)

current_execution_credentials: contextvars.ContextVar[Optional[Tuple[str, str]]] = contextvars.ContextVar(
    "current_execution_credentials", default=None
)

DEFAULT_CLI_TIMEOUT = 30


def _run_subprocess(
    args: List[str],
    timeout: int = DEFAULT_CLI_TIMEOUT,
    input_str: Optional[str] = None,
) -> Tuple[str, str, int]:
    """Execute a subprocess safely with timeout and return (stdout, stderr, code)."""
    kwargs = {
        "capture_output": True,
        "text": True,
        "check": False,
        "timeout": timeout,
    }
    if input_str is not None:
        kwargs["input"] = input_str

    try:
        process = subprocess.run(args, **kwargs)
        return process.stdout, process.stderr, process.returncode
    except subprocess.TimeoutExpired as e:
        stdout = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        stderr = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
        logger.error("Command timed out after %d seconds", timeout)
        # The subprocess timeout kills only the local client; the Storage Protect
        # server may still be processing the command.
        message = (
            f"Command execution timed out after {timeout} seconds. "
            "The server-side operation may still be running; check it with "
            "QUERY PROCESS and QUERY SESSION before retrying."
        )
        return stdout, f"{stderr}\n{message}".strip() if stderr else message, 124


# Command verbs that may be logged. The command string itself is never logged
# because it can embed passwords (e.g. UPDATE NODE <name> <password>).
_LOGGABLE_VERBS = (
    "QUERY", "SELECT", "SHOW", "DEFINE", "UPDATE", "DELETE", "REGISTER",
    "REMOVE", "RENAME", "LOCK", "UNLOCK", "SET", "BACKUP", "RESTORE",
    "AUDIT", "CANCEL", "MOVE", "MIGRATE", "RECLAIM", "EXPIRE", "PREPARE",
    "ENABLE", "DISABLE", "GRANT", "REVOKE", "HELP", "HALT", "DISPLAY",
)


def _loggable_verb(command: str) -> str:
    """Return the allowlisted leading verb of *command*, or 'OTHER'."""
    first = command.split(None, 1)[0].upper() if command.strip() else ""
    # Return the constant from the allowlist, never a slice of the input.
    return next((verb for verb in _LOGGABLE_VERBS if verb == first), "OTHER")


def _effective_timeout(timeout: Optional[int]) -> int:
    """Apply the default and the SP_MCP_MAX_TIMEOUT cap (C-10b)."""
    requested = timeout if timeout is not None else DEFAULT_CLI_TIMEOUT
    return max(1, min(requested, get_max_timeout()))


class _CommandRejected(ValueError):
    """Raised when a command string fails the wrapper-level safety checks."""


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# ── CRED-2: no secret on the dsmadmc command line ────────────────────────────
# Credentials reach dsmadmc through a per-call -CREDENTIALSFILE (or, for service
# accounts, the PASSWORDACCESS GENERATE stash). Commands whose text embeds a secret,
# and commands with a quoted value containing blanks (batch mode cannot carry double
# quotes), run through the documented MACRO command from a second per-call file.
#
# Credentials-file layout (IBM dsmadmc reference, -CREDENTIALSFILE): a plain text file of
# exactly two lines, the administrator ID then the password, each beginning in column 1,
# with no blank spaces or other extra characters. It is written in one place only
# (_credentials_file_content). When it cannot be written safely the call fails closed (no
# fallback to -PA=, -PASSWORD, stdin or a pty).
#
# Behaviour of a real dsmadmc, confirmed on a live server (O-4b..O-4e) and relied upon here:
#   * O-4b  -CREDENTIALSFILE combines with -SE= and with a PASSWORDACCESS GENERATE stanza in
#           dsm.sys, so one dsm.sys serves stash-backed service accounts and file-backed
#           delegated sessions; no per-call exclusion logic is needed beyond `use_stash`.
#   * O-4c  dsmadmc only reads the file: it is never rewritten and its mode/owner are not
#           changed, so no locking is needed. The overwrite-then-unlink in _secret_file()
#           remains as defence in depth, not as a correctness requirement.
#   * O-4d  An unreadable, malformed or rejected file yields standard dsmadmc batch
#           behaviour: a non-zero exit with the usual authentication messages. No specific
#           exit code or message is assumed; every non-zero exit is a failed call and is
#           never retried with another credential channel.
#   * O-4e  With -DATAONLY=YES (always passed, see _build_argv) `macro <file>` does not echo
#           the ANS8000I command lines or the ANS8001I/ANS8002I return-code summary to
#           stdout, so a secret in the macro text is not reflected in the output. ANR...
#           messages are still printed and a failing command's return code becomes the
#           dsmadmc exit status. Success or failure is therefore read from the exit status;
#           stdout is never parsed to decide it.
_SECRET_FILE_SUFFIXES = (".cred", ".mac")


class _CredentialsUnavailable(RuntimeError):
    """Raised when a private credentials/macro file cannot be created safely."""


def _cred_dir() -> str:
    """Return the private directory for per-call secret files (created 0700)."""
    if not hasattr(os, "getuid"):
        raise _CredentialsUnavailable("credential delivery requires a POSIX host")
    base = os.environ.get("SP_MCP_CRED_DIR")
    if not base:
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        base = (
            os.path.join(runtime, "sp-mcp") if runtime else f"/dev/shm/sp-mcp-{os.getuid()}"
        )
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        st = os.lstat(base)
    except OSError:
        raise _CredentialsUnavailable("credential directory cannot be created") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise _CredentialsUnavailable("credential directory is not a plain directory")
    if st.st_uid != os.getuid() or (st.st_mode & 0o077):
        raise _CredentialsUnavailable("credential directory is not private to this user")
    return base


@contextlib.contextmanager
def _secret_file(content: str, suffix: str) -> Iterator[str]:
    """Write *content* to a new 0600 file and always remove it afterwards.

    O_EXCL with the mode set at creation leaves no window in which the file is group
    or world readable, and a pre-existing path (symlink, squatter) aborts the call
    instead of being reused.
    """
    path = os.path.join(_cred_dir(), f"{secrets.token_hex(16)}{suffix}")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        raise _CredentialsUnavailable("secret file cannot be created") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        yield path
    finally:
        try:
            size = os.path.getsize(path)
            with open(path, "r+b") as fh:  # best-effort overwrite before unlink
                fh.write(b"\0" * max(1, size))
        except OSError:
            pass
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def _credentials_file_content(admin_id: str, password: str) -> str:
    """Return the two-line credentials-file body, or raise if it cannot represent the pair.

    The format has no quoting or escaping, so a value that is empty, contains a control
    character (including CR/LF) or has leading/trailing blanks would shift the lines or
    change what dsmadmc reads. Such credentials are refused rather than altered. The error
    never contains the value.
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


def startup_credential_check() -> None:
    """CRED-2 startup guard. Raises _CredentialsUnavailable when delivery cannot work.

    Validates the private directory and removes secret files left behind by a crash
    (only files older than the longest permitted call, so a sibling server process
    sharing the directory is not disturbed).
    """
    base = _cred_dir()
    cutoff = time.time() - (get_max_timeout() + 60)
    for name in os.listdir(base):
        if not name.endswith(_SECRET_FILE_SUFFIXES):
            continue
        path = os.path.join(base, name)
        try:
            if os.lstat(path).st_mtime < cutoff:
                os.remove(path)
        except OSError:
            pass


def _needs_macro_for_quoting(tokens: List[str]) -> bool:
    """True when a value with blanks must keep its quotation marks to reach the server.

    The command is tokenised with shlex, which removes the quotes, and the tokens are
    passed to dsmadmc as separate batch-mode arguments. IBM documents that batch mode
    cannot reliably carry double-quoted text ("Do not use double quotation marks for
    commands in batch mode"), so a value such as DESCRIPTION="a b" would arrive as
    ``DESCRIPTION=a b``. A macro file keeps the quotes (macro syntax uses double
    quotation marks), so such commands run through it.

    SELECT is excluded: its quoted argument is only a grouping device for the SQL text,
    which the server reads correctly once the quotes are gone.
    """
    if not tokens or tokens[0].upper() == "SELECT":
        return False
    return any(re.search(r"\s", token) for token in tokens[1:])


def _check_command(command: str) -> List[str]:
    """Wrapper backstop (SEC-INJECT layer 3): validate and tokenise *command*.

    Rejects control characters, unparseable quoting, and a leading '-' on either
    of the two tokens that follow the verb (it could be read as a client option).
    The rejection message never contains the command text.
    """
    if _CONTROL_CHARS.search(command):
        raise _CommandRejected("VALIDATION_ERROR: command contains control characters.")
    try:
        tokens = shlex.split(command, posix=False if os.name == "nt" else True)
    except ValueError:
        raise _CommandRejected(
            "VALIDATION_ERROR: command could not be parsed (unbalanced quotes)."
        ) from None
    if any(token.startswith("-") for token in tokens[1:3]):
        raise _CommandRejected(
            "VALIDATION_ERROR: a command argument must not start with '-'."
        )
    return tokens


class DsmAdmcWrapper:
    """Wrapper around dsmadmc for online IBM SP administration commands."""

    # Default privilege tier used when the wrapper is not given a specific one.
    DEFAULT_PRIVILEGE = "system"

    def __init__(self, config: ServerConfig, privilege: str = DEFAULT_PRIVILEGE):
        self.config = config
        self._privilege = privilege
        self.executable = shutil.which("dsmadmc") or "dsmadmc"

    def _service_credential(
        self, privilege: Optional[str]
    ) -> Tuple[Optional[Any], Optional[Tuple[str, str, int]]]:
        """Resolve the service credential for *privilege* (CRED-1 / C-4).

        Returns (credential, None) or (None, error_tuple).
        """
        if not self.config.validate():
            return None, ("", "Configuration incomplete. Missing required credentials.", 1)
        tier = privilege or self._privilege
        cred = self.config.credential_for(tier)
        if cred is None:
            return None, (
                "",
                f"No credential available for privilege tier '{tier}'. "
                "Configure SP_ADMIN_ID_SYSTEM (or another tier) in the environment.",
                1,
            )
        return cred, None

    def _build_argv(
        self,
        tokens: List[str],
        *,
        cred_path: Optional[str] = None,
        admin_id: Optional[str] = None,
        use_stash: bool = False,
    ) -> List[str]:
        """Build the dsmadmc argv shared by execute() and execute_silent().

        CRED-2: this method never receives a password. With the stash the (non-secret)
        ID is passed and dsmadmc reads the password from the stash; otherwise only the
        path of the per-call credentials file is passed, so neither ID nor password
        appears in /proc/<pid>/cmdline.
        NET-3: SP_SERVER_NAME selects the SERVERNAME stanza.
        """
        # -DATAONLY=YES is load-bearing for CRED-2 (O-4e): it keeps the macro command lines
        # (which may carry a secret) out of stdout. Do not make it optional.
        args = [self.executable, "-NOConfirm", "-DATAONLY=YES", "-COMMAdelimited"]
        if use_stash:
            args.append(f"-ID={admin_id}")
        else:
            args.append(f"-CREDENTIALSFILE={cred_path}")
        sp_server_name = os.environ.get("SP_SERVER_NAME", "")
        if sp_server_name:
            args.append(f"-SE={sp_server_name}")
        args.extend(tokens)
        return args

    def _run(
        self,
        command: str,
        admin_id: str,
        password: str,
        *,
        use_stash: bool,
        secret_command: bool,
        timeout: int,
    ) -> Tuple[str, str, int]:
        """Validate *command*, stage the secret files, run dsmadmc, remove the files.

        Raises _CommandRejected, _CredentialsUnavailable or FileNotFoundError; callers
        translate them. The files are removed on success, failure, timeout and
        KeyboardInterrupt.
        """
        tokens = _check_command(command)
        via_macro = secret_command or _needs_macro_for_quoting(tokens)
        if via_macro:
            _check_macro_safe(command)  # before anything is written to disk
        with contextlib.ExitStack() as stack:
            cred_path = None
            if not use_stash:
                cred_path = stack.enter_context(write_credentials_file(admin_id, password))
            if via_macro:
                macro = stack.enter_context(_secret_file(command + "\n", ".mac"))
                tokens = ["macro", macro]  # documented MACRO command, run in the batch session
            args = self._build_argv(
                tokens, cred_path=cred_path, admin_id=admin_id, use_stash=use_stash
            )
            return _run_subprocess(args, timeout=timeout)

    def execute(
        self,
        command: str,
        timeout: Optional[int] = None,
        privilege: Optional[str] = None,
    ) -> Tuple[str, str, int]:
        """
        Execute a dsmadmc command.

        CRED-1: Selects the credential for *privilege* (default: the wrapper's
                own tier) via ServerConfig.credential_for.
        CRED-2: No secret is placed on the command line. With
                SP_MCP_USE_PASSWORD_STASH=1 the password comes from the
                PASSWORDACCESS=GENERATE stash in dsm.sys; otherwise from a
                per-call -CREDENTIALSFILE that is removed afterwards.

        Returns (stdout, stderr, return_code).
        """
        effective_timeout = _effective_timeout(timeout)
        delegated = current_execution_credentials.get()
        if delegated:
            return self.execute_silent(
                command,
                admin_id=delegated[0],
                password=delegated[1],
                timeout=effective_timeout,
                privilege=privilege,
            )

        cred, error = self._service_credential(privilege)
        if error:
            return error

        use_stash = os.environ.get("SP_MCP_USE_PASSWORD_STASH", "0") == "1"

        # `command` may embed a password, so only an allowlisted verb is logged.
        logger.info("Executing dsmadmc %s command", _loggable_verb(command))

        try:
            stdout, stderr, retcode = self._run(
                command,
                cred.admin_id,
                cred.admin_password,
                use_stash=use_stash,
                secret_command=False,
                timeout=effective_timeout,
            )
            if retcode == 124:
                return stdout, stderr, retcode

            if retcode == 0:
                logger.info(
                    "Command executed successfully. Output length: %d chars",
                    len(stdout),
                )
                logger.debug("Command output: %s...", stdout[:500])
            else:
                logger.error(
                    "Command failed with return code %d", retcode
                )
                logger.error("Error output: %s", stderr)
                if stdout:
                    logger.debug("Stdout: %s", stdout)

            return stdout, stderr, retcode

        except _CommandRejected as e:
            return "", str(e), 1
        except _CredentialsUnavailable:
            logger.error("CRED-2: credential delivery unavailable (see SP_MCP_CRED_DIR)")
            return "", "Credential delivery unavailable.", 1
        except FileNotFoundError:
            logger.error("dsmadmc executable not found in PATH")
            return "", "dsmadmc executable not found. Please ensure it is in your PATH.", 127
        except Exception as e:
            logger.exception("Unexpected error executing command: %s", e)
            return "", str(e), 1

    def execute_silent(
        self,
        command: str,
        admin_id: Optional[str] = None,
        password: Optional[str] = None,
        timeout: Optional[int] = None,
        privilege: Optional[str] = None,
    ) -> Tuple[str, str, int]:
        """
        INT-3 / CRED-2: Execute a dsmadmc command without logging the command string.
        Use for commands that contain resolved secrets (e.g. DEFINE CONNECTION)
        or dynamic authentication verification queries.
        The command string and credentials are never written to any log handler,
        and the command text is delivered through a per-call 0600 macro file
        (documented MACRO command) so it is absent from the command line too.

        If explicit `admin_id` and `password` are provided (e.g. from dynamic authentication),
        they override configured service account credentials.

        Returns (stdout, stderr, return_code).
        """
        effective_timeout = _effective_timeout(timeout)
        if not (admin_id and password):
            delegated = current_execution_credentials.get()
            if delegated:
                if not all(delegated):
                    # A delegated session whose credential was cleared (revoked or expired
                    # mid-call) must never fall back to the service account.
                    return "", "Delegated session credentials are no longer available.", 1
                admin_id, password = delegated

        if admin_id and password:
            use_stash = False
        else:
            cred, error = self._service_credential(privilege)
            if error:
                return error
            admin_id = cred.admin_id
            password = cred.admin_password
            use_stash = os.environ.get("SP_MCP_USE_PASSWORD_STASH", "0") == "1"

        # Intentionally NO logging of the command string — it may contain credentials
        logger.info(
            "Executing silent dsmadmc command (content not logged for security)"
        )
        try:
            return self._run(
                command,
                admin_id,
                password,
                use_stash=use_stash,
                secret_command=True,
                timeout=effective_timeout,
            )
        except _CommandRejected as e:
            return "", str(e), 1
        except _CredentialsUnavailable:
            logger.error("CRED-2: credential delivery unavailable (see SP_MCP_CRED_DIR)")
            return "", "Credential delivery unavailable.", 1
        except FileNotFoundError:
            return "", "dsmadmc executable not found in PATH.", 127
        except Exception as e:
            return "", str(e), 1


class DsmServWrapper:
    """Wrapper for the offline dsmserv server utility."""

    def __init__(self, config: ServerConfig):
        self.config = config
        self.executable = self.config.dsmserv_path or shutil.which("dsmserv") or "dsmserv"

    def execute(self, command: str, timeout: Optional[int] = None) -> Tuple[str, str, int]:
        """
        Execute a dsmserv command as the SP instance user.

        ACC-4: Uses 'sudo -u <user> --' instead of 'su - <user> -c <cmd>'
               to avoid shell-escaping pitfalls and align with the sudoers
               allowlist model.

        Returns (stdout, stderr, return_code).
        """
        args = [self.executable]

        if self.config.server_instance_dir:
            args.extend(["-i", self.config.server_instance_dir])

        cmd_parts = shlex.split(command, posix=False if os.name == "nt" else True)
        args.extend(cmd_parts)

        # Like DsmAdmcWrapper.execute(): `args` may embed a secret, so only the
        # allowlisted verb is logged, never the argument list.
        verb = _loggable_verb(command)

        try:
            if self.config.instance_user:
                # ACC-4: sudo -u <user> -- <binary> [args...]
                # Requires a sudoers entry such as:
                #   mcp-runner ALL=(tsmsvr01) NOPASSWD: /usr/bin/dsmserv
                sudo_args = ["sudo", "-u", self.config.instance_user, "--"] + args
                logger.info(
                    "Executing offline %s command as %s (sudo)",
                    verb,
                    self.config.instance_user,
                )
                run_args = sudo_args
            else:
                logger.warning(
                    "SP_INSTANCE_USER not configured. "
                    "Running dsmserv as current user may fail."
                )
                logger.info("Executing offline %s command", verb)
                run_args = args

            return _run_subprocess(run_args, timeout=_effective_timeout(timeout))
        except FileNotFoundError:
            return (
                "",
                f"dsmserv executable not found at '{self.executable}'. "
                "Please configure SP_DSMSERV_PATH.",
                127,
            )
        except Exception as e:
            return "", str(e), 1


SERVERMON_ARGS_NOT_APPLIED_NOTE = (
    "Note: servermon is already running; requested arguments were not applied."
)


def _is_within(path: str, root: str) -> bool:
    """True when the real *path* lies inside the real directory *root*."""
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


class ServermonWrapper:
    """Wrapper for the servermon diagnostic utility."""

    def __init__(self, config: ServerConfig):
        self.config = config
        self.executable = (
            self.config.servermon_path or shutil.which("servermon") or "servermon"
        )

    def _check_servermon_running(self) -> bool:
        """Return True when another servermon process is already running."""
        try:
            result = subprocess.run(
                ["pgrep", "-x", "servermon"],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                pids = result.stdout.strip().split("\n")
                logger.info(
                    "Found %d servermon process(es) running: %s",
                    len(pids),
                    ", ".join(pids),
                )
                return True
            return False
        except Exception as e:
            logger.warning("Error checking for servermon processes: %s", e)
            return False

    def _get_latest_servermon_output(self) -> Optional[str]:
        """
        Return the most recent servermon XML output, or None if not found.
        Servermon creates timestamped subdirectories (e.g., .20260306T1159-SERVER1)
        with XML files inside a results/ subdirectory.
        """
        if not self.config.servermon_xml_dir or not os.path.isdir(
            self.config.servermon_xml_dir
        ):
            logger.info("Servermon XML directory not configured or doesn't exist")
            return None

        try:
            subdir_pattern = os.path.join(self.config.servermon_xml_dir, ".*-*")
            subdirs = [
                d for d in glob.glob(subdir_pattern) if os.path.isdir(d)
            ]
            if not subdirs:
                logger.info(
                    "No timestamped subdirectories found in %s",
                    self.config.servermon_xml_dir,
                )
                return None

            xml_root = os.path.realpath(self.config.servermon_xml_dir)
            subdirs = [d for d in subdirs if _is_within(os.path.realpath(d), xml_root)]
            if not subdirs:
                logger.info("No timestamped subdirectories inside %s", xml_root)
                return None

            latest_subdir = max(subdirs, key=os.path.getmtime)
            logger.info("Found latest servermon subdirectory: %s", latest_subdir)

            results_dir = os.path.join(latest_subdir, "results")
            if not os.path.isdir(results_dir):
                logger.info("No results directory found in %s", latest_subdir)
                return None

            # C-14: skip anything that resolves (symlink) to a path outside the XML directory.
            xml_files = [
                f for f in glob.glob(os.path.join(results_dir, "*.xml"))
                if _is_within(os.path.realpath(f), xml_root)
            ]
            if not xml_files:
                logger.info("No XML files found in %s", results_dir)
                return None

            latest_file = max(xml_files, key=os.path.getmtime)
            logger.info("Found latest servermon XML output: %s", latest_file)

            # Cap file read at 5 MB to prevent memory exhaustion
            max_bytes = 5 * 1024 * 1024
            with open(latest_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read(max_bytes)

            return (
                f"Using existing servermon diagnostics from: {latest_file}\n"
                f"{SERVERMON_ARGS_NOT_APPLIED_NOTE}\n\n{content}"
            )

        except Exception as e:
            logger.warning("Error reading servermon output files: %s", e)
            return None

    def execute(self, args: List[str], timeout: Optional[int] = None) -> Tuple[str, str, int]:
        """
        Execute a servermon command as the SP instance user.

        ACC-4: Uses 'sudo -u <user> --' instead of 'su - <user> -c <cmd>'.
        If another servermon is running, attempts to return the latest cached output.

        Returns (stdout, stderr, return_code).
        """
        if self._check_servermon_running():
            logger.info(
                "Another servermon instance is running. "
                "Attempting to use existing diagnostics..."
            )
            existing_output = self._get_latest_servermon_output()
            if existing_output:
                logger.info("Successfully retrieved existing servermon diagnostics")
                return existing_output, "", 0
            logger.warning("No existing servermon output found")
            return (
                "",
                "Another servermon instance is currently running and no recent "
                "diagnostics are available. Please wait for the running instance "
                "to complete or check the servermon XML directory.",
                1,
            )

        full_cmd = [self.executable] + args

        try:
            if self.config.instance_user:
                # ACC-4: sudo -u <user> -- <binary> [args...]
                # Requires a sudoers entry such as:
                #   mcp-runner ALL=(tsmsvr01) NOPASSWD: /usr/bin/servermon
                sudo_args = ["sudo", "-u", self.config.instance_user, "--"] + full_cmd
                # Argument values are never logged (same rationale as dsmadmc/dsmserv).
                logger.info(
                    "Executing servermon command as %s (sudo) with %d argument(s)",
                    self.config.instance_user,
                    len(args),
                )
                run_args = sudo_args
            else:
                logger.warning(
                    "SP_INSTANCE_USER not configured. "
                    "Running servermon as current user may fail."
                )
                logger.info("Executing servermon command with %d argument(s)", len(args))
                run_args = full_cmd

            return _run_subprocess(run_args, timeout=_effective_timeout(timeout))
        except FileNotFoundError:
            return (
                "",
                f"servermon executable not found at '{self.executable}'. "
                "Please configure SP_SERVERMON_PATH.",
                127,
            )
        except Exception as e:
            return "", str(e), 1
