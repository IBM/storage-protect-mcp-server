"""
Wrapper-level tests for code-recommendations C-4 (per-tool credential binding),
C-6 layer 3 (wrapper backstop), C-7 / CRED-2 (no secret on the dsmadmc command line,
including the confirmed real-dsmadmc behaviour O-4b..O-4e), C-10b (timeouts) and
C-12 (wrapper/base de-duplication).
"""
import ast
import asyncio
import logging
import os
import pathlib

from mcp.types import ListToolsRequest
from tests.fixtures import list_tools_handler
import pytest

from sp_mcp_server import cli_wrapper
from sp_mcp_server.cli_wrapper import (
    DsmAdmcWrapper,
    DsmServWrapper,
    ServermonWrapper,
    current_execution_credentials,
)
from sp_mcp_server.config import ModuleCredential, ServerConfig

SRC = pathlib.Path(cli_wrapper.__file__).parent

STORAGE_PW = "storage-pw-0001"
POLICY_PW = "policy-pw-0002"
SYSTEM_PW = "system-pw-0003"
OPERATOR_PW = "operator-pw-0004"
LEGACY_PW = "legacy-pw-0005"


def _cfg(*tiers, legacy=False):
    creds = {
        "system": ModuleCredential("SYS_ADM", SYSTEM_PW, "system"),
        "policy": ModuleCredential("POL_ADM", POLICY_PW, "policy"),
        "storage": ModuleCredential("STG_ADM", STORAGE_PW, "storage"),
        "operator": ModuleCredential("OPR_ADM", OPERATOR_PW, "operator"),
    }
    return ServerConfig(
        server_address="sp.example",
        server_port="1500",
        credentials={t: creds[t] for t in tiers},
        admin_id="LEGACY_ADM" if legacy else None,
        admin_password=LEGACY_PW if legacy else None,
    )


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("SP_MCP_USE_PASSWORD_STASH", "SP_SERVER_NAME", "SP_MCP_MAX_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)
    tok = current_execution_credentials.set(None)
    yield
    current_execution_credentials.reset(tok)


def _file_arg(argv, prefix):
    return next((a[len(prefix):] for a in argv if a.startswith(prefix)), None)


@pytest.fixture
def run(monkeypatch):
    """Capture the argv/timeout passed to the subprocess layer.

    The credentials and macro files exist only while dsmadmc runs, so their mode and
    contents are recorded inside the fake (CRED-2).
    """
    calls = []

    def fake(args, timeout=cli_wrapper.DEFAULT_CLI_TIMEOUT, input_str=None):
        call = {"args": list(args), "timeout": timeout}
        cred = _file_arg(args, "-CREDENTIALSFILE=")
        if cred:
            call["cred_path"] = cred
            call["cred_mode"] = os.stat(cred).st_mode & 0o777
            with open(cred) as fh:
                call["cred_content"] = fh.read()
        if "macro" in args:
            macro = args[args.index("macro") + 1]
            call["macro_path"] = macro
            call["macro_mode"] = os.stat(macro).st_mode & 0o777
            with open(macro) as fh:
                call["macro_content"] = fh.read()
        calls.append(call)
        return "OK", "", 0

    monkeypatch.setattr(cli_wrapper, "_run_subprocess", fake)
    return calls


def _id_of(call):
    """Administrator ID that reached dsmadmc: from -ID= (stash) or credentials-file line 1."""
    argv = call["args"]
    stash_id = _file_arg(argv, "-ID=")
    if stash_id is not None:
        return stash_id
    return call["cred_content"].split("\n")[0]


def _pw_of(call):
    """Password that reached dsmadmc: credentials-file line 2."""
    return call["cred_content"].split("\n")[1]


# ── C-4(a): credential_for ────────────────────────────────────────────────────

class TestCredentialFor:
    def test_credential_for_exact_tier(self):
        cfg = _cfg("system", "storage", "policy")
        assert cfg.credential_for("storage").admin_id == "STG_ADM"
        assert cfg.credential_for("policy").admin_id == "POL_ADM"

    def test_policy_credential_not_returned_for_storage(self):
        cfg = _cfg("policy")
        assert cfg.credential_for("storage") is None

    def test_any_prefers_narrowest(self):
        cfg = _cfg("system", "policy", "storage")
        assert cfg.credential_for("any").admin_id == "STG_ADM"
        assert _cfg("system", "policy").credential_for("any").admin_id == "POL_ADM"

    def test_system_satisfies_all(self):
        cfg = _cfg("system")
        for tier in ("any", "operator", "storage", "policy", "system"):
            assert cfg.credential_for(tier).admin_id == "SYS_ADM"

    def test_legacy_credential_fallback(self):
        cfg = _cfg(legacy=True)
        cred = cfg.credential_for("storage")
        assert cred.admin_id == "LEGACY_ADM" and cred.privilege == "system"

    def test_no_credentials_returns_none(self):
        assert _cfg().credential_for("any") is None

    def test_unknown_tier_raises(self):
        with pytest.raises(ValueError):
            _cfg("system").credential_for("root")

    def test_distinct_service_account_ids_deduplicated(self):
        cfg = _cfg("system", "storage")
        cfg.credentials["policy"] = ModuleCredential("SYS_ADM", SYSTEM_PW, "policy")
        assert cfg.distinct_service_account_ids() == ["STG_ADM", "SYS_ADM"]  # PRIVILEGE_TIERS order


# ── C-4(b): per-call privilege ────────────────────────────────────────────────

class TestPerCallPrivilege:
    def test_storage_tool_uses_storage_account_credentials(self, run):
        wrapper = DsmAdmcWrapper(_cfg("system", "storage"))
        wrapper.execute("QUERY STGPOOL", privilege="storage")
        assert _id_of(run[0]) == "STG_ADM"
        assert _pw_of(run[0]) == STORAGE_PW
        assert STORAGE_PW not in " ".join(run[0]["args"])

    def test_default_privilege_is_wrapper_tier(self, run):
        DsmAdmcWrapper(_cfg("system", "storage")).execute("QUERY STATUS")
        assert _id_of(run[0]) == "SYS_ADM"

    def test_constructor_privilege_kept(self, run):
        DsmAdmcWrapper(_cfg("system", "storage"), privilege="storage").execute("QUERY STATUS")
        assert _id_of(run[0]) == "STG_ADM"

    def test_execute_silent_honours_privilege(self, run):
        DsmAdmcWrapper(_cfg("system", "policy")).execute_silent("QUERY NODE", privilege="policy")
        assert _id_of(run[0]) == "POL_ADM"

    def test_missing_tier_credential_fails_closed(self, run):
        out, err, code = DsmAdmcWrapper(_cfg("policy")).execute("QUERY STGPOOL", privilege="storage")
        assert code == 1 and "storage" in err and run == []

    def test_delegated_credentials_override_service_account(self, run):
        tok = current_execution_credentials.set(("ALICE", "alice-pw-9999"))
        try:
            DsmAdmcWrapper(_cfg("system", "storage")).execute("QUERY STGPOOL", privilege="storage")
        finally:
            current_execution_credentials.reset(tok)
        assert _id_of(run[0]) == "ALICE"
        assert STORAGE_PW not in " ".join(run[0]["args"])
        assert STORAGE_PW not in run[0]["cred_content"]

    def test_base_command_passes_required_privilege(self):
        from sp_mcp_server.commands.storage.volume import QueryMediaVolume
        from tests.fixtures import FakeAdmcCli

        cli = FakeAdmcCli()
        cmd = QueryMediaVolume(cli)
        cmd.execute({})
        assert cli.kwargs[0]["privilege"] == cmd.required_privilege
        assert cli.kwargs[0]["timeout"] == cmd.timeout_seconds

    def test_pw_min_length_query_uses_any(self):
        from sp_mcp_server.commands.clients.node import RegisterNode
        from tests.fixtures import FakeAdmcCli

        cli = FakeAdmcCli(stdout="MINPWLENGTH,15")
        RegisterNode(cli)._get_pw_min_length()
        assert cli.kwargs[0]["privilege"] == "any"

    def test_no_typeerror_fallback_left_in_base(self):
        tree = ast.parse((SRC / "commands" / "base.py").read_text())
        handlers = [
            h for n in ast.walk(tree) if isinstance(n, ast.Try) for h in n.handlers
            if isinstance(h.type, ast.Name) and h.type.id == "TypeError"
        ]
        assert handlers == []


# ── G-1 / C-4(c): Discovery loop credential awareness and registration filtering ──

class TestDiscoveryCredentialAwareness:
    def test_discovery_uses_each_accounts_own_credential(self):
        from sp_mcp_server.mcp_factory import create_mcp_server
        from sp_mcp_server.commands.clients.node import RegisterNode
        from sp_mcp_server.commands.storage.volume import DefineVolume

        cfg = _cfg("policy", "storage")
        calls = []

        class RecordingCli:
            config = cfg

            def execute(self, cmd, privilege="system", timeout=30):
                calls.append((cmd, privilege))
                if "QUERY STATUS" in cmd:
                    return "Invalid Sign-on Attempt Limit: 5\n", "", 0
                if "QUERY ADMIN" in cmd or "SELECT" in cmd:
                    return (
                        "Session Security: Strict\nTransport Method: TLS 1.3\n"
                        "System Privilege: No\nPolicy Privilege: Yes\nStorage Privilege: Yes\n",
                        "",
                        0,
                    )
                return "", "", 0

        cli = RecordingCli()
        create_mcp_server("test", [RegisterNode, DefineVolume], admc_cli=cli, config=cfg)

        # Discovery / session security calls must pass each account's own tier as privilege
        query_admin_privs = {priv for cmd, priv in calls if "POL_ADM" in cmd}
        assert "policy" in query_admin_privs
        query_admin_stg_privs = {priv for cmd, priv in calls if "STG_ADM" in cmd}
        assert "storage" in query_admin_stg_privs

    def test_discovery_works_without_system_credential(self):
        from sp_mcp_server.mcp_factory import create_mcp_server
        from sp_mcp_server.commands.clients.node import RegisterNode, QueryClient
        from sp_mcp_server.commands.storage.volume import DefineVolume

        # Config only has policy credential — no system credential at all
        cfg = _cfg("policy")

        class PolicyOnlyCli:
            config = cfg

            def execute(self, cmd, privilege="system", timeout=30):
                # If anything erroneously calls execute without privilege or with system, reject it
                if privilege not in ("policy", "any"):
                    return "", f"No credential available for privilege tier '{privilege}'", 1
                if "QUERY STATUS" in cmd:
                    return "Invalid Sign-on Attempt Limit: 5\n", "", 0
                if "QUERY ADMIN" in cmd or "SELECT" in cmd:
                    return (
                        "Session Security: Strict\nTransport Method: TLS 1.3\n"
                        "System Privilege: No\nPolicy Privilege: Yes\nStorage Privilege: No\n",
                        "",
                        0,
                    )
                return "OK", "", 0

        cli = PolicyOnlyCli()
        server = create_mcp_server("test", [RegisterNode, QueryClient, DefineVolume], admc_cli=cli, config=cfg)
        result = asyncio.run(list_tools_handler(server)(ListToolsRequest(method="tools/list")))
        tools = {t.name for t in result.tools}

        # RegisterNode (policy) and QueryClient (any) must be registered; DefineVolume (storage) must not
        assert "register_node" in tools
        assert "query_client" in tools
        assert "define_volume" not in tools

    def test_tool_skipped_when_no_credential_satisfies_tier(self, caplog):
        from sp_mcp_server.mcp_factory import create_mcp_server
        from sp_mcp_server.commands.clients.node import RegisterNode
        from sp_mcp_server.commands.storage.volume import DefineVolume

        # Config only has policy credential
        cfg = _cfg("policy")

        class AccountWithExtraPrivsCli:
            config = cfg

            def execute(self, cmd, privilege="system", timeout=30):
                if "QUERY STATUS" in cmd:
                    return "Invalid Sign-on Attempt Limit: 5\n", "", 0
                # SP server reports that POL_ADM holds both policy and storage authority
                if "QUERY ADMIN" in cmd or "SELECT" in cmd:
                    return (
                        "Session Security: Strict\nTransport Method: TLS 1.3\n"
                        "System Privilege: No\nPolicy Privilege: Yes\nStorage Privilege: Yes\n",
                        "",
                        0,
                    )
                return "OK", "", 0

        cli = AccountWithExtraPrivsCli()
        with caplog.at_level(logging.INFO):
            server = create_mcp_server("test", [RegisterNode, DefineVolume], admc_cli=cli, config=cfg)

        result = asyncio.run(list_tools_handler(server)(ListToolsRequest(method="tools/list")))
        tools = {t.name for t in result.tools}

        # Even though POL_ADM holds storage privilege on the SP server, no storage credential is configured
        assert "register_node" in tools
        assert "define_volume" not in tools
        assert any("no configured credential satisfies" in r.message for r in caplog.records)


# ── C-12: wrapper / base de-duplication ───────────────────────────────────────

class TestDeduplication:
    def test_execute_and_execute_silent_build_identical_argv_for_same_credentials(self, run, monkeypatch):
        """Identical vectors modulo the per-call file paths and the macro tokens."""
        monkeypatch.setenv("SP_SERVER_NAME", "SRV1")
        wrapper = DsmAdmcWrapper(_cfg("system"))
        wrapper.execute("QUERY NODE N1")
        wrapper.execute_silent("QUERY NODE N1")

        def shape(call):
            argv = [a for a in call["args"] if not a.startswith("-CREDENTIALSFILE=")]
            return argv[: argv.index("-SE=SRV1") + 1]

        assert shape(run[0]) == shape(run[1])
        assert run[0]["args"][-3:] == ["QUERY", "NODE", "N1"]
        assert run[1]["args"][-2] == "macro"

    def test_stash_mode_omits_password_in_both_paths(self, run, monkeypatch):
        monkeypatch.setenv("SP_MCP_USE_PASSWORD_STASH", "1")
        wrapper = DsmAdmcWrapper(_cfg("system"))
        wrapper.execute("QUERY NODE N1")
        wrapper.execute_silent("QUERY NODE N1")
        for call in run:
            assert not any(a.startswith(("-PA=", "-PASSWORD", "-CREDENTIALSFILE=")) for a in call["args"])
            assert SYSTEM_PW not in " ".join(call["args"])

    def test_format_command_error_single_definition(self):
        tree = ast.parse((SRC / "commands" / "base.py").read_text())
        defs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_format_command_error"]
        assert len(defs) == 1

    def test_all_base_families_share_format_command_error(self):
        from sp_mcp_server.commands.base import BaseCommand, BaseOfflineCommand, BaseServermonCommand

        impls = {c._format_command_error for c in (BaseCommand, BaseOfflineCommand, BaseServermonCommand)}
        assert len(impls) == 1
        assert "Output: o" in BaseCommand._format_command_error(None, "Err:", "o", "e")

    def test_base_has_no_mid_file_imports(self):
        tree = ast.parse((SRC / "commands" / "base.py").read_text())
        imports = (ast.Import, ast.ImportFrom)
        first_other = next(i for i, n in enumerate(tree.body) if not isinstance(n, imports))
        late = [n for n in tree.body[first_other:] if isinstance(n, imports)]
        assert late == []

    def test_servermon_execute_has_single_run_args_selection(self):
        src = (SRC / "cli_wrapper.py").read_text()
        assert "run_args = sudo_args if self.config.instance_user else full_cmd" not in src


# ── C-6 layer 3: wrapper backstop ─────────────────────────────────────────────

class TestWrapperBackstop:
    @pytest.mark.parametrize("command", [
        "QUERY NODE x\nDELETE NODE y",
        "QUERY NODE x\rDELETE NODE y",
        "QUERY NODE x\x00",
        "REMOVE NODE -x",
        "QUERY NODE -ALL",
    ])
    @pytest.mark.parametrize("method", ["execute", "execute_silent"])
    def test_rejected_without_subprocess(self, run, command, method):
        out, err, code = getattr(DsmAdmcWrapper(_cfg("system")), method)(command)
        assert code == 1 and err.startswith("VALIDATION_ERROR") and run == []
        assert "DELETE" not in err and "-x" not in err
        assert os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []  # nothing written for a rejected command

    @pytest.mark.parametrize("command", ["REGISTER NODE n it's DOMAIN=d", 'REGISTER NODE n pa"ss DOMAIN=d'])
    def test_shlex_failure_returns_error_tuple(self, run, command):
        wrapper = DsmAdmcWrapper(_cfg("system"))
        for method in (wrapper.execute, wrapper.execute_silent):
            out, err, code = method(command)
            assert code == 1 and "unbalanced quotes" in err
        assert run == []

    def test_legitimate_commands_pass(self, run):
        DsmAdmcWrapper(_cfg("system")).execute('DEFINE SCRIPT S1 "QUERY STATUS" DESCRIPTION="a b"')
        # Quoted values with blanks keep their quotation marks only inside a macro file.
        assert run[0]["macro_content"].strip() == 'DEFINE SCRIPT S1 "QUERY STATUS" DESCRIPTION="a b"'

    def test_quoted_value_with_blanks_goes_through_macro_not_argv(self, run):
        DsmAdmcWrapper(_cfg("system")).execute('DEFINE SCRATCHPADENTRY MCP_AUDIT t c LINE=1 DATA="x y"')
        call = run[0]
        assert call["args"][-2] == "macro" and "DATA=x y" not in call["args"]
        assert call["macro_content"].strip().endswith('LINE=1 DATA="x y"')
        assert call["macro_mode"] == 0o600 and not os.path.exists(call["macro_path"])
        assert os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []

    @pytest.mark.parametrize("command", [
        "QUERY NODE N1",
        'DEFINE SCRIPT S1 DESCRIPTION="single"',
        "SELECT admin_name FROM admins WHERE \"upper(admin_name)=upper('X')\"",
        "SELECT a FROM t WHERE \"b = 'x y'\"",
    ])
    def test_values_without_blanks_and_select_stay_on_argv(self, run, command):
        DsmAdmcWrapper(_cfg("system")).execute(command)
        assert "macro" not in run[0]["args"] and "macro_path" not in run[0]

    def test_macro_unsafe_quoted_value_rejected(self, run):
        out, err, code = DsmAdmcWrapper(_cfg("system")).execute('DEFINE SCRIPT S1 DESCRIPTION="a %1 b"')
        assert code == 1 and err.startswith("VALIDATION_ERROR") and run == []

    def test_leading_dash_after_verb_only_blocks_positional(self, run):
        # a '-' later in the command (option-like values such as DOMAIN=x-y) is untouched
        DsmAdmcWrapper(_cfg("system")).execute("REGISTER NODE n1 pw DOMAIN=my-domain")
        assert "DOMAIN=my-domain" in run[0]["args"]


# ── C-7 / CRED-2: no secret on the dsmadmc command line ───────────────────────

DELEGATED_PW = "alice-pw-9999"


def _delegated():
    return current_execution_credentials.set(("ALICE", DELEGATED_PW))


def _argv_text(call):
    return " ".join(call["args"])


class TestArgvPassword:
    def test_delegated_password_absent_from_argv(self, run):
        tok = _delegated()
        try:
            DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        finally:
            current_execution_credentials.reset(tok)
        assert DELEGATED_PW not in _argv_text(run[0])
        assert "ALICE" not in _argv_text(run[0])  # ID is kept off argv too
        assert not any(a.startswith(("-ID=", "-PA=", "-PASSWORD")) for a in run[0]["args"])
        assert _pw_of(run[0]) == DELEGATED_PW and _id_of(run[0]) == "ALICE"

    def test_service_password_absent_from_argv_without_stash(self, run):
        DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        assert SYSTEM_PW not in _argv_text(run[0]) and "SYS_ADM" not in _argv_text(run[0])
        assert not any(a.startswith(("-ID=", "-PA=", "-PASSWORD")) for a in run[0]["args"])

    def test_credentials_file_mode_0600_and_removed(self, run):
        DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        assert run[0]["cred_mode"] == 0o600
        assert not os.path.exists(run[0]["cred_path"])
        assert os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []

    @pytest.mark.parametrize("outcome", ["nonzero", "exception", "timeout"])
    def test_files_removed_on_failure_paths(self, monkeypatch, outcome):
        seen = {}

        def fake(args, timeout=30, input_str=None):
            seen["cred"] = _file_arg(args, "-CREDENTIALSFILE=")
            assert os.path.exists(seen["cred"])
            if outcome == "exception":
                raise RuntimeError("boom")
            return ("", "x", 124 if outcome == "timeout" else 1)

        monkeypatch.setattr(cli_wrapper, "_run_subprocess", fake)
        DsmAdmcWrapper(_cfg("system")).execute_silent("QUERY STATUS")
        assert not os.path.exists(seen["cred"])
        assert os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []

    def test_files_removed_on_keyboard_interrupt(self, monkeypatch):
        seen = {}

        def fake(args, timeout=30, input_str=None):
            seen["cred"] = _file_arg(args, "-CREDENTIALSFILE=")
            raise KeyboardInterrupt

        monkeypatch.setattr(cli_wrapper, "_run_subprocess", fake)
        with pytest.raises(KeyboardInterrupt):
            DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        assert not os.path.exists(seen["cred"])

    def test_credentials_file_not_reused_or_followed(self, monkeypatch, run):
        monkeypatch.setattr(cli_wrapper.secrets, "token_hex", lambda n: "fixed")
        planted = pathlib.Path(os.environ["SP_MCP_CRED_DIR"]) / "fixed.cred"
        target = pathlib.Path(os.environ["SP_MCP_CRED_DIR"]) / "elsewhere"
        target.write_text("keep")
        planted.symlink_to(target)
        out, err, code = DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        assert code == 1 and err == "Credential delivery unavailable." and run == []
        assert target.read_text() == "keep"  # the symlink target was not written through

    @pytest.mark.parametrize("mode", [0o755, 0o770, 0o707])
    def test_cred_dir_must_be_private(self, mode):
        os.chmod(os.environ["SP_MCP_CRED_DIR"], mode)
        with pytest.raises(cli_wrapper._CredentialsUnavailable):
            cli_wrapper._cred_dir()

    def test_cred_dir_symlink_rejected(self, tmp_path, monkeypatch):
        real = tmp_path / "real"
        real.mkdir(mode=0o700)
        link = tmp_path / "link"
        link.symlink_to(real)
        monkeypatch.setenv("SP_MCP_CRED_DIR", str(link))
        with pytest.raises(cli_wrapper._CredentialsUnavailable):
            cli_wrapper._cred_dir()

    def test_credentials_file_has_exactly_two_lines(self, run):
        """IBM format: line 1 = ID, line 2 = password, column 1, no extra characters."""
        tok = _delegated()
        try:
            DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        finally:
            current_execution_credentials.reset(tok)
        assert run[0]["cred_content"] == f"ALICE\n{DELEGATED_PW}\n"

    @pytest.mark.parametrize(
        "admin_id, password",
        [
            ("ALICE", "pw\nINJECT"), ("AL\rICE", "pw"),
            ("ALICE", "pw\x00x"), ("ALICE", " leading"), ("ALICE", "trailing "),
            (" ALICE", "pw"),
        ],
    )
    def test_unrepresentable_credentials_rejected(self, run, caplog, admin_id, password):
        tok = current_execution_credentials.set((admin_id, password))
        try:
            with caplog.at_level(logging.DEBUG):
                out, err, code = DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        finally:
            current_execution_credentials.reset(tok)
        assert (out, err, code) == ("", "Credential delivery unavailable.", 1)
        assert run == [] and os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []
        for value in (admin_id, password):
            if len(value) > 3:
                assert value not in caplog.text

    @pytest.mark.parametrize("admin_id, password", [("ALICE", ""), ("", "pw")])
    def test_empty_value_not_writable(self, admin_id, password):
        with pytest.raises(cli_wrapper._CredentialsUnavailable):
            cli_wrapper._credentials_file_content(admin_id, password)

    def test_no_fallback_to_password_argument(self, monkeypatch, run, caplog):
        os.chmod(os.environ["SP_MCP_CRED_DIR"], 0o755)  # directory no longer private
        tok = _delegated()
        try:
            with caplog.at_level(logging.DEBUG):
                out, err, code = DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        finally:
            current_execution_credentials.reset(tok)
        assert (out, err, code) == ("", "Credential delivery unavailable.", 1)
        assert run == []  # dsmadmc is never started, so no -PA= / -PASSWORD can exist
        assert DELEGATED_PW not in caplog.text

    def test_stash_mode_passes_id_only(self, run, monkeypatch):
        monkeypatch.setenv("SP_MCP_USE_PASSWORD_STASH", "1")
        DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        args = run[0]["args"]
        assert "-ID=SYS_ADM" in args
        assert "cred_path" not in run[0] and SYSTEM_PW not in _argv_text(run[0])
        assert os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []

    def test_stash_mode_works_without_credentials_dir(self, run, monkeypatch):
        monkeypatch.setenv("SP_MCP_USE_PASSWORD_STASH", "1")
        os.chmod(os.environ["SP_MCP_CRED_DIR"], 0o755)
        out, err, code = DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        assert code == 0 and "-ID=SYS_ADM" in run[0]["args"]

    def test_secret_command_delivered_via_macro_command(self, run):
        DsmAdmcWrapper(_cfg("system")).execute_silent("REGISTER ADMIN BOB sup3rS3cretPw")
        call = run[0]
        assert "sup3rS3cretPw" not in _argv_text(call) and "REGISTER" not in call["args"]
        assert call["args"][-2] == "macro" and call["args"][-1] == call["macro_path"]
        assert call["macro_content"].strip() == "REGISTER ADMIN BOB sup3rS3cretPw"
        assert call["macro_mode"] == 0o600
        assert not os.path.exists(call["macro_path"])
        assert os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []

    def test_plain_execute_does_not_use_macro(self, run):
        DsmAdmcWrapper(_cfg("system")).execute("QUERY NODE N1")
        assert "macro" not in run[0]["args"] and "macro_path" not in run[0]

    @pytest.mark.parametrize("secret", ["pw%1x", "pw/*x", "x*/pw", "Passw0rd-"])
    def test_macro_unsafe_value_rejected(self, run, secret, caplog):
        with caplog.at_level(logging.DEBUG):
            out, err, code = DsmAdmcWrapper(_cfg("system")).execute_silent(
                f"UPDATE NODE N1 {secret}"
            )
        assert code == 1 and err.startswith("VALIDATION_ERROR")
        assert secret not in err and secret not in caplog.text
        assert run == [] and os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []

    def test_startup_check_fails_closed_with_non_private_dir(self):
        os.chmod(os.environ["SP_MCP_CRED_DIR"], 0o755)
        with pytest.raises(cli_wrapper._CredentialsUnavailable):
            cli_wrapper.startup_credential_check()

    def test_startup_check_removes_only_stale_secret_files(self):
        base = pathlib.Path(os.environ["SP_MCP_CRED_DIR"])
        stale, fresh, other = base / "a.cred", base / "b.mac", base / "keep.txt"
        for f in (stale, fresh, other):
            f.write_text("x")
        old = 1_000_000_000
        os.utime(stale, (old, old))
        os.utime(other, (old, old))
        cli_wrapper.startup_credential_check()
        assert not stale.exists() and fresh.exists() and other.exists()

    def test_startup_guard_exits_nonzero_with_actionable_message(self, monkeypatch, caplog):
        from sp_mcp_server.main import enforce_credential_delivery

        os.chmod(os.environ["SP_MCP_CRED_DIR"], 0o755)
        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc:
                enforce_credential_delivery()
        assert exc.value.code == 1
        assert "SP_MCP_CRED_DIR" in caplog.text

    def test_argv_policy_symbols_removed(self):
        import sp_mcp_server.main as main_mod

        wrapper_src = (SRC / "cli_wrapper.py").read_text()
        main_src = (SRC / "main.py").read_text()
        for symbol in (
            "_warn_argv_password", "_warn_macro_mode", "_ARGV_PW_WARNED", "_MACRO_WARNED",
            "SP_MCP_DELIVERY_MODE", "SP_MCP_ALLOW_ARGV_PASSWORD", "enforce_argv_password_policy",
            "-MACRO=", "-PA=", "-PASSWORD=",
        ):
            if symbol in ("-PA=", "-PASSWORD="):
                # allowed only inside explanatory comments/docstrings, never as a built value
                assert f'f"{symbol}' not in wrapper_src and f"'{symbol}" not in wrapper_src
                continue
            assert symbol not in wrapper_src and symbol not in main_src, symbol
        assert not hasattr(main_mod, "enforce_argv_password_policy")


class TestDsmadmcConfirmedBehaviour:
    """CRED-2 / G-9: O-4b-O-4e were confirmed against a real dsmadmc.

    A fake dsmadmc cannot re-prove those facts; these tests pin the wrapper behaviour that
    depends on them so a later change cannot silently invalidate them.
    """

    # O-4b: -CREDENTIALSFILE combines with -SE= and PASSWORDACCESS GENERATE
    def test_credentials_file_combines_with_server_stanza(self, run, monkeypatch):
        monkeypatch.setenv("SP_SERVER_NAME", "SRV1")
        tok = _delegated()
        try:
            DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        finally:
            current_execution_credentials.reset(tok)
        args = run[0]["args"]
        assert "-SE=SRV1" in args
        assert any(a.startswith("-CREDENTIALSFILE=") for a in args)
        assert not any(a.startswith(("-ID=", "-PA=", "-PASSWORD")) for a in args)

    def test_delegated_session_uses_file_even_when_stash_enabled(self, run, monkeypatch):
        """With the stash on for service accounts, a delegated call still uses a file."""
        monkeypatch.setenv("SP_MCP_USE_PASSWORD_STASH", "1")
        monkeypatch.setenv("SP_SERVER_NAME", "SRV1")
        wrapper = DsmAdmcWrapper(_cfg("system"))
        tok = _delegated()
        try:
            wrapper.execute("QUERY STATUS")
        finally:
            current_execution_credentials.reset(tok)
        wrapper.execute("QUERY STATUS")  # service account: stash, ID only
        delegated, service = run
        assert any(a.startswith("-CREDENTIALSFILE=") for a in delegated["args"])
        assert "-ID=ALICE" not in delegated["args"]
        assert "-ID=SYS_ADM" in service["args"]
        assert not any(a.startswith("-CREDENTIALSFILE=") for a in service["args"])

    # O-4c: dsmadmc only reads the file; no locking, no permission changes
    def test_credentials_file_is_written_once_and_never_chmodded(self, run, monkeypatch):
        chmods = []
        monkeypatch.setattr(cli_wrapper.os, "chmod", lambda *a, **k: chmods.append(a))
        DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        assert chmods == []  # mode is set at creation (0600), never adjusted afterwards
        assert run[0]["cred_mode"] == 0o600

    def test_credentials_file_has_no_lock_or_second_handle(self):
        src = (SRC / "cli_wrapper.py").read_text()
        assert "fcntl" not in src and "flock" not in src and "lockf" not in src

    # O-4d: any non-zero exit is a failed call; no specific code or message is assumed
    @pytest.mark.parametrize("code", [1, 2, 8, 137])
    def test_any_nonzero_exit_is_a_failed_call_and_not_retried(self, monkeypatch, code):
        calls = []

        def fake(args, timeout=30, input_str=None):
            calls.append(list(args))
            return "", "ANS1017E Session rejected: authentication failure", code

        monkeypatch.setattr(cli_wrapper, "_run_subprocess", fake)
        tok = _delegated()
        try:
            out, err, rc = DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        finally:
            current_execution_credentials.reset(tok)
        assert rc == code and "authentication failure" in err
        assert len(calls) == 1  # never retried, with -PA= or any other channel
        assert not any(a.startswith(("-PA=", "-PASSWORD", "-ID=")) for a in calls[0])
        assert os.listdir(os.environ["SP_MCP_CRED_DIR"]) == []

    # O-4e: -DATAONLY=YES keeps macro echo/summary lines out of stdout; the exit status
    # carries the result of the failing command
    @pytest.mark.parametrize("macro", [False, True])
    def test_dataonly_always_passed(self, run, macro):
        wrapper = DsmAdmcWrapper(_cfg("system"))
        (wrapper.execute_silent if macro else wrapper.execute)("QUERY NODE N1")
        assert "-DATAONLY=YES" in run[0]["args"] and "-COMMAdelimited" in run[0]["args"]

    def test_macro_failure_is_read_from_exit_status_not_stdout(self, monkeypatch):
        """A failing macro line returns ANR text on stdout and a non-zero exit status."""

        def fake(args, timeout=30, input_str=None):
            return "ANR2034E No match found for this query.", "", 11

        monkeypatch.setattr(cli_wrapper, "_run_subprocess", fake)
        out, err, rc = DsmAdmcWrapper(_cfg("system")).execute_silent("UPDATE NODE N1 pw123456789")
        assert rc == 11 and out.startswith("ANR2034E")

    def test_macro_success_output_is_passed_through_unparsed(self, monkeypatch):
        """Without echo lines, success output is just the command's data rows."""

        def fake(args, timeout=30, input_str=None):
            return "N1,WinNT,STANDARD\n", "", 0

        monkeypatch.setattr(cli_wrapper, "_run_subprocess", fake)
        out, err, rc = DsmAdmcWrapper(_cfg("system")).execute_silent("QUERY NODE N1")
        assert (out, rc) == ("N1,WinNT,STANDARD\n", 0)

    def test_secret_never_logged_on_macro_failure(self, monkeypatch, caplog):
        secret = "sup3rS3cretPw"

        def fake(args, timeout=30, input_str=None):
            return "ANR2034E No match found.", "", 11

        monkeypatch.setattr(cli_wrapper, "_run_subprocess", fake)
        with caplog.at_level(logging.DEBUG):
            DsmAdmcWrapper(_cfg("system")).execute_silent(f"REGISTER ADMIN BOB {secret}")
        assert secret not in caplog.text


# ── C-10b: timeouts ───────────────────────────────────────────────────────────

class TestTimeouts:
    def test_timeout_is_passed_through(self, run):
        DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS", timeout=77)
        assert run[0]["timeout"] == 77

    def test_default_timeout_applied(self, run):
        DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS")
        assert run[0]["timeout"] == cli_wrapper.DEFAULT_CLI_TIMEOUT

    def test_cap_is_enforced(self, run, monkeypatch):
        monkeypatch.setenv("SP_MCP_MAX_TIMEOUT", "120")
        DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS", timeout=99999)
        assert run[0]["timeout"] == 120

    @pytest.mark.parametrize("raw", ["abc", "-5", "0", ""])
    def test_invalid_cap_falls_back_to_default(self, raw, monkeypatch):
        from sp_mcp_server.config import DEFAULT_MAX_TIMEOUT, get_max_timeout

        monkeypatch.setenv("SP_MCP_MAX_TIMEOUT", raw)
        assert get_max_timeout() == DEFAULT_MAX_TIMEOUT

    def test_timeout_message_mentions_query_process(self, monkeypatch):
        import subprocess

        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd="x", timeout=1)

        monkeypatch.setattr("subprocess.run", boom)
        out, err, code = DsmAdmcWrapper(_cfg("system")).execute("QUERY STATUS", timeout=1)
        assert code == 124 and "QUERY PROCESS" in err and "QUERY SESSION" in err
        assert "may still be running" in err

    def test_offline_and_servermon_wrappers_thread_timeout(self, monkeypatch):
        seen = []
        monkeypatch.setattr(cli_wrapper, "_run_subprocess", lambda a, timeout=30, input_str=None: seen.append(timeout) or ("", "", 0))
        cfg = _cfg("system")
        cfg.dsmserv_path = "/opt/dsmserv"
        cfg.servermon_path = "/opt/servermon"
        DsmServWrapper(cfg).execute("DISPLAY DBSPACE", timeout=45)
        mon = ServermonWrapper(cfg)
        monkeypatch.setattr(mon, "_check_servermon_running", lambda: False)
        mon.execute(["-standard"], timeout=55)
        DsmServWrapper(cfg).execute("DISPLAY LOG")
        assert seen == [45, 55, cli_wrapper.DEFAULT_CLI_TIMEOUT]

    def test_define_volume_wait_yes_uses_longer_timeout(self):
        from sp_mcp_server.commands.storage.volume import DEFINE_VOLUME_WAIT_TIMEOUT, DefineVolume
        from tests.fixtures import FakeAdmcCli

        cli = FakeAdmcCli()
        cmd = DefineVolume(cli)
        cmd.execute({"pool_name": "P1", "volume_name": "/v/a.dsm", "wait": "YES"})
        cmd.execute({"pool_name": "P1", "volume_name": "/v/b.dsm", "wait": "NO"})
        cmd.execute({"pool_name": "P1", "volume_name": "/v/c.dsm"})
        assert cli.kwargs[0]["timeout"] == DEFINE_VOLUME_WAIT_TIMEOUT
        assert cli.kwargs[1]["timeout"] == cli.kwargs[2]["timeout"] == cmd.timeout_seconds

    def test_data_movement_classes_have_no_blanket_override(self):
        from sp_mcp_server.commands.base import BaseCommand
        from tests.command_inventory import all_command_classes

        overriding = [
            c.__name__ for c in all_command_classes()
            if issubclass(c, BaseCommand) and "timeout_seconds" in c.__dict__
        ]
        assert overriding == []


# ── Servermon cached output (C-14) ────────────────────────────────────────────

class TestDirectCliCallsPassTimeout:
    """G-7: every ``self.cli.execute`` / ``execute_silent`` call under commands/ is explicit about its timeout."""

    def test_direct_cli_execute_calls_pass_timeout(self):
        offenders = []
        for path in sorted((SRC / "commands").rglob("*.py")):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("execute", "execute_silent")
                    and isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr == "cli"
                ):
                    continue
                if "timeout" not in {kw.arg for kw in node.keywords}:
                    offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
        assert not offenders, f"cli calls without timeout=: {offenders}"


class TestServermonCache:
    def _tree(self, tmp_path):
        xml_dir = tmp_path / "xml"
        results = xml_dir / ".20260306T1159-SERVER1" / "results"
        results.mkdir(parents=True)
        return xml_dir, results

    def _wrapper(self, xml_dir):
        cfg = _cfg("system")
        cfg.servermon_xml_dir = str(xml_dir)
        cfg.servermon_path = "/opt/servermon"
        return ServermonWrapper(cfg)

    def test_cached_output_includes_args_not_applied_note(self, tmp_path):
        xml_dir, results = self._tree(tmp_path)
        (results / "a.xml").write_text("<xml/>")
        out = self._wrapper(xml_dir)._get_latest_servermon_output()
        first, second = out.splitlines()[:2]
        assert first.startswith("Using existing servermon diagnostics from:")
        assert second == cli_wrapper.SERVERMON_ARGS_NOT_APPLIED_NOTE
        assert "<xml/>" in out

    def test_cached_output_ignores_symlink_outside_xml_dir(self, tmp_path):
        xml_dir, results = self._tree(tmp_path)
        outside = tmp_path / "secret.xml"
        outside.write_text("TOP-SECRET")
        (results / "evil.xml").symlink_to(outside)
        assert self._wrapper(xml_dir)._get_latest_servermon_output() is None

    def test_cached_output_prefers_in_tree_file_over_symlink(self, tmp_path):
        xml_dir, results = self._tree(tmp_path)
        (results / "good.xml").write_text("GOOD")
        outside = tmp_path / "secret.xml"
        outside.write_text("TOP-SECRET")
        (results / "evil.xml").symlink_to(outside)
        out = self._wrapper(xml_dir)._get_latest_servermon_output()
        assert "GOOD" in out and "TOP-SECRET" not in out

    def test_cached_output_ignores_symlinked_subdir_outside_xml_dir(self, tmp_path):
        xml_dir = tmp_path / "xml"
        xml_dir.mkdir()
        elsewhere = tmp_path / "elsewhere" / "results"
        elsewhere.mkdir(parents=True)
        (elsewhere / "x.xml").write_text("LEAK")
        (xml_dir / ".20260306T1159-LINK").symlink_to(elsewhere.parent)
        assert self._wrapper(xml_dir)._get_latest_servermon_output() is None

    def test_servermon_uses_exact_process_match(self, monkeypatch):
        seen = {}

        class R:
            returncode = 1
            stdout = ""

        monkeypatch.setattr("subprocess.run", lambda argv, **k: seen.setdefault("argv", argv) and R())
        ServermonWrapper(_cfg("system"))._check_servermon_running()
        assert seen["argv"] == ["pgrep", "-x", "servermon"]

    def test_servermon_cached_output_is_capped(self, tmp_path):
        xml_dir, results = self._tree(tmp_path)
        (results / "big.xml").write_text("x" * (6 * 1024 * 1024))
        out = self._wrapper(xml_dir)._get_latest_servermon_output()
        header = out.split("\n\n", 1)[0]
        assert len(out) <= 5 * 1024 * 1024 + len(header) + 2
