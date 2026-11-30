import subprocess
import shutil
import os
import glob
import shlex
import contextvars
from typing import List, Tuple, Dict, Any, Optional
import logging

from .config import ServerConfig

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
        return stdout, stderr or f"Command execution timed out after {timeout} seconds", 124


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


class DsmAdmcWrapper:
    """Wrapper around dsmadmc for online IBM SP administration commands."""

    # Default privilege tier used when the wrapper is not given a specific one.
    DEFAULT_PRIVILEGE = "system"

    def __init__(self, config: ServerConfig, privilege: str = DEFAULT_PRIVILEGE):
        self.config = config
        self._privilege = privilege
        self.executable = shutil.which("dsmadmc") or "dsmadmc"

    def execute(self, command: str, timeout: Optional[int] = None) -> Tuple[str, str, int]:
        """
        Execute a dsmadmc command.

        CRED-1: Selects the narrowest available credential that satisfies
                self._privilege.
        CRED-2: Omits -PA= from the subprocess arguments when
                SP_MCP_USE_PASSWORD_STASH=1, so the password never appears
                in /proc/<pid>/cmdline.  The password is then supplied by
                the encrypted PASSWORDACCESS=GENERATE stash in dsm.sys.

        Returns (stdout, stderr, return_code).
        """
        delegated = current_execution_credentials.get()
        effective_timeout = timeout if timeout is not None else DEFAULT_CLI_TIMEOUT
        if delegated:
            return self.execute_silent(command, admin_id=delegated[0], password=delegated[1], timeout=effective_timeout)

        if not self.config.validate():
            return "", "Configuration incomplete. Missing required credentials.", 1

        cred = self.config.credential_for(self._privilege)
        if cred is None:
            return (
                "",
                f"No credential available for privilege tier '{self._privilege}'. "
                "Configure SP_ADMIN_ID_SYSTEM (or another tier) in the environment.",
                1,
            )

        # ── CRED-2: password stash mode ───────────────────────────────────────
        use_stash = os.environ.get("SP_MCP_USE_PASSWORD_STASH", "0") == "1"

        # ── NET-3: SP server stanza name ──────────────────────────────────────
        # SP_SERVER_NAME selects the SERVERNAME stanza in dsm.sys so that
        # dsmadmc connects to the correct server and returns clean CSV output.
        sp_server_name = os.environ.get("SP_SERVER_NAME", "")

        args = [
            self.executable,
            "-NOConfirm",
            "-DATAONLY=YES",
            f"-ID={cred.admin_id}",
            "-COMMAdelimited",
        ]

        if sp_server_name:
            args.append(f"-SE={sp_server_name}")

        if not use_stash:
            # Legacy mode: pass password on the CLI.
            # WARNING: this exposes the password via /proc/<pid>/cmdline.
            # Set SP_MCP_USE_PASSWORD_STASH=1 once dsm.sys stash is populated.
            args.insert(4, f"-PA={cred.admin_password}")
            logger.debug(
                "CRED-2: Password passed via -PA= argument. "
                "Set SP_MCP_USE_PASSWORD_STASH=1 and configure "
                "PASSWORDACCESS=GENERATE in dsm.sys to eliminate this exposure."
            )

        args.extend(shlex.split(command, posix=False if os.name == "nt" else True))

        # Neither `args` (-PA=<password>) nor `command` (may embed a password)
        # is logged; only an allowlisted verb is.
        logger.info("Executing dsmadmc %s command", _loggable_verb(command))

        try:
            stdout, stderr, retcode = _run_subprocess(args, timeout=effective_timeout)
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
    ) -> Tuple[str, str, int]:
        """
        INT-3 / CRED-2: Execute a dsmadmc command without logging the command string.
        Use for commands that contain resolved secrets (e.g. DEFINE CONNECTION)
        or dynamic authentication verification queries.
        The command string and credentials are never written to any log handler.

        If explicit `admin_id` and `password` are provided (e.g. from dynamic authentication),
        they override configured service account credentials.

        Returns (stdout, stderr, return_code).
        """
        effective_timeout = timeout if timeout is not None else DEFAULT_CLI_TIMEOUT
        if not (admin_id and password):
            delegated = current_execution_credentials.get()
            if delegated:
                admin_id, password = delegated

        if admin_id and password:
            effective_id = admin_id
            effective_pwd = password
            use_stash = False
        else:
            if not self.config.validate():
                return "", "Configuration incomplete. Missing required credentials.", 1

            cred = self.config.credential_for(self._privilege)
            if cred is None:
                return (
                    "",
                    f"No credential available for privilege tier '{self._privilege}'.",
                    1,
                )
            effective_id = cred.admin_id
            effective_pwd = cred.admin_password
            use_stash = os.environ.get("SP_MCP_USE_PASSWORD_STASH", "0") == "1"

        args = [
            self.executable,
            "-NOConfirm",
            "-DATAONLY=YES",
            f"-ID={effective_id}",
            "-COMMAdelimited",
        ]
        # NET-3: same SERVERNAME stanza selection as execute(), so a command
        # does not change target server when it is routed through the silent path.
        sp_server_name = os.environ.get("SP_SERVER_NAME", "")
        if sp_server_name:
            args.append(f"-SE={sp_server_name}")
        # SP_MCP_DELIVERY_MODE: "cli" (default/backward-compatible) or "macro" (hardened mode)
        # In macro mode, temporary 0600 macro file is used to avoid command line password visibility
        delivery_mode = os.environ.get("SP_MCP_DELIVERY_MODE", "cli").lower()
        macro_path = None

        if delivery_mode == "macro" and not use_stash and effective_pwd:
            import tempfile
            import stat
            try:
                # Create secure temporary macro file (mode 0600)
                fd, macro_path = tempfile.mkstemp(prefix="sp_macro_", suffix=".mac")
                # Write command and exit
                with os.fdopen(fd, "w", encoding="utf-8") as mf:
                    mf.write(f"{command}\n")
                if hasattr(os, "chmod"):
                    os.chmod(macro_path, stat.S_IRUSR | stat.S_IWUSR)
                args.extend(["-MACRO=" + macro_path])
            except Exception as e:
                logger.warning("Could not create macro file, falling back to direct CLI: %s", e)
                args.insert(4, f"-PA={effective_pwd}")
                args.extend(shlex.split(command, posix=False if os.name == "nt" else True))
        else:
            if not use_stash and effective_pwd:
                args.insert(4, f"-PA={effective_pwd}")
            args.extend(shlex.split(command, posix=False if os.name == "nt" else True))

        # Intentionally NO logging of the command string — it may contain credentials
        logger.info(
            "Executing silent dsmadmc command (content not logged for security)"
        )
        try:
            return _run_subprocess(args, timeout=effective_timeout)
        except FileNotFoundError:
            return "", "dsmadmc executable not found in PATH.", 127
        except Exception as e:
            return "", str(e), 1
        finally:
            if macro_path and os.path.exists(macro_path):
                try:
                    os.remove(macro_path)
                except OSError:
                    pass


class DsmServWrapper:
    """Wrapper for the offline dsmserv server utility."""

    def __init__(self, config: ServerConfig):
        self.config = config
        self.executable = self.config.dsmserv_path or shutil.which("dsmserv") or "dsmserv"

    def execute(self, command: str) -> Tuple[str, str, int]:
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

            return _run_subprocess(run_args, timeout=30)
        except FileNotFoundError:
            return (
                "",
                f"dsmserv executable not found at '{self.executable}'. "
                "Please configure SP_DSMSERV_PATH.",
                127,
            )
        except Exception as e:
            return "", str(e), 1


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

            latest_subdir = max(subdirs, key=os.path.getmtime)
            logger.info("Found latest servermon subdirectory: %s", latest_subdir)

            results_dir = os.path.join(latest_subdir, "results")
            if not os.path.isdir(results_dir):
                logger.info("No results directory found in %s", latest_subdir)
                return None

            xml_files = glob.glob(os.path.join(results_dir, "*.xml"))
            if not xml_files:
                logger.info("No XML files found in %s", results_dir)
                return None

            latest_file = max(xml_files, key=os.path.getmtime)
            logger.info("Found latest servermon XML output: %s", latest_file)

            # Cap file read at 5 MB to prevent memory exhaustion
            max_bytes = 5 * 1024 * 1024
            with open(latest_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read(max_bytes)

            return f"Using existing servermon diagnostics from: {latest_file}\n\n{content}"

        except Exception as e:
            logger.warning("Error reading servermon output files: %s", e)
            return None

    def execute(self, args: List[str]) -> Tuple[str, str, int]:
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

            run_args = sudo_args if self.config.instance_user else full_cmd
            return _run_subprocess(run_args, timeout=30)
        except FileNotFoundError:
            return (
                "",
                f"servermon executable not found at '{self.executable}'. "
                "Please configure SP_SERVERMON_PATH.",
                127,
            )
        except Exception as e:
            return "", str(e), 1
