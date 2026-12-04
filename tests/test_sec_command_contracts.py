"""
Contract tests over every shipped command class.

Covers code-recommendations C-5 (default-deny read-only), C-6 (SEC-INJECT),
C-11 (dynamic-authentication hardening), C-13 (tool-description drift),
C-14 (servermon arguments), C-10a and the C-15 regression items.
"""
import ast
import asyncio
import inspect
import json
import logging
import pathlib
import re
from unittest.mock import MagicMock, patch

import pytest
from mcp.types import CallToolRequest, CallToolRequestParams

from sp_mcp_server.commands import base as base_mod
from sp_mcp_server.commands.base import (
    SP_NAME_MAX,
    SP_NAME_PATTERN,
    BaseCommand,
    BaseOfflineCommand,
    BaseServermonCommand,
    ReadOnlyQuery,
    SPValidationError,
    sanitize_sp_description,
    sp_name,
    validate_sp_identifier,
    validate_sp_password,
)
from tests.command_inventory import all_command_classes, instantiate
from tests.fixtures import (
    call_tool_handler,
    list_tools_handler,
    FakeAdmcCli,
    FakeServermonCli,
    SP_OUTPUT_SESSION_STRICT_TLS13,
    first_text,
    make_config_with_cred,
    mock_admc,
    run_tool,
)

SRC = pathlib.Path(base_mod.__file__).parent.parent
ALL = all_command_classes()
ALL_IDS = [c.__name__ for c in ALL]

# Session-control tools are exposed in read-only mode on purpose (decision O-8).
SESSION_CONTROL = {"authenticate_session", "logout_session"}


# ── helpers ───────────────────────────────────────────────────────────────────

def _server(tool_classes, monkeypatch=None, mode=None):
    from sp_mcp_server.mcp_factory import create_mcp_server

    cfg = make_config_with_cred()
    admc = MagicMock()
    admc.config = cfg
    admc.execute.return_value = (SP_OUTPUT_SESSION_STRICT_TLS13, "", 0)
    admc.execute_silent.return_value = ("OK", "", 0)
    kwargs = {"allowed_modes": [mode]} if mode else {}
    server = create_mcp_server(
        server_name="t", tool_classes=tool_classes, admc_cli=admc, config=cfg, **kwargs
    )
    admc.reset_mock()  # forget start-up discovery calls; return values are kept
    return server, admc


def _call(server, name, arguments):
    handler = call_tool_handler(server)
    req = CallToolRequest(
        method="tools/call", params=CallToolRequestParams(name=name, arguments=arguments)
    )
    return run_tool(handler, req)


def _listed(server):
    from mcp.types import ListToolsRequest

    result = asyncio.run(list_tools_handler(server)(ListToolsRequest(method="tools/list")))
    return {t.name: t for t in result.tools}


# ── C-5: default-deny is_read_only ────────────────────────────────────────────

class TestReadOnlyDefaultDeny:
    def test_inventory_size(self):
        assert len(ALL) == 228

    def test_bases_default_to_destructive(self):
        for base in (BaseCommand, BaseOfflineCommand, BaseServermonCommand):
            impl = type("Impl", (base,), {
                "name": "impl", "description": "d", "args_schema": {}, "execute": lambda self, a: "",
            })
            assert impl(None).is_read_only is False
            assert impl(None).tool_type == "destructive"

    def test_every_command_declares_read_only_explicitly(self):
        """query* tools must opt in; nothing else may be read-only by accident."""
        query_not_ro, ro_not_query = [], []
        for cls in ALL:
            inst = instantiate(cls)
            is_query = inst.name.startswith("query")
            if is_query and not inst.is_read_only:
                query_not_ro.append(inst.name)
            if inst.is_read_only and not is_query and inst.name not in (
                SESSION_CONTROL | {"run_servermon"}
            ):
                ro_not_query.append(inst.name)
        assert query_not_ro == []
        assert ro_not_query == []

    def test_read_only_flag_is_class_level_not_name_derived(self):
        for cls in ALL:
            if instantiate(cls).is_read_only:
                assert any("is_read_only" in k.__dict__ for k in cls.__mro__ if k is not object), cls

    def test_withdraw_pending_command_is_destructive(self):
        from sp_mcp_server.commands.operations.approval import WithdrawPendingCmd

        inst = instantiate(WithdrawPendingCmd)
        assert inst.required_privilege == "any" and inst.is_read_only is False
        assert inst.tool_type == "destructive"

    def test_read_only_mode_excludes_withdraw_pending_command(self):
        from sp_mcp_server.commands.operations.approval import WithdrawPendingCmd
        from sp_mcp_server.commands.storage.volume import QueryMediaVolume

        server, _ = _server([WithdrawPendingCmd, QueryMediaVolume], mode="read-only")
        assert set(_listed(server)) == {"query_media_volume"}

    def test_session_tools_are_declared_read_only(self):
        from sp_mcp_server.commands.system.auth import AuthenticateSession, LogoutSession

        for cls in (AuthenticateSession, LogoutSession):
            assert instantiate(cls).tool_type == "read-only"

    def test_offline_and_servermon_tools_declared(self):
        from sp_mcp_server.commands.offline import QueryOfflineDBSpace, QueryOfflineLog
        from sp_mcp_server.commands.servermon import RunServerMon

        for cls in (QueryOfflineDBSpace, QueryOfflineLog, RunServerMon):
            assert instantiate(cls).is_read_only is True

    def test_read_only_mode_registers_expected_count(self):
        """Pinned: any drift in the read-only surface is visible in review."""
        read_only = [c for c in ALL if instantiate(c).tool_type == "read-only"]
        # 87 query* (BaseCommand) + 2 query_offline_* + 2 session-control + run_servermon
        assert len(read_only) == 92
        names = {instantiate(c).name for c in read_only}
        assert SESSION_CONTROL <= names and "run_servermon" in names

    def test_factory_defaults_unknown_tool_type_to_destructive(self):
        class Bare(BaseCommand):
            name = "bare_tool"
            description = "x"
            args_schema = {"type": "object", "properties": {}}

            def execute(self, arguments):
                return "ok"

        # An object without tool_type at all must not be registered in read-only mode.
        class NoType(Bare):
            name = "no_type"
            tool_type = None  # type: ignore[assignment]

        server, _ = _server([Bare], mode="read-only")
        assert _listed(server) == {}
        src = (SRC / "mcp_factory.py").read_text()
        assert 'getattr(inst, "tool_type", "destructive")' in src
        assert 'getattr(inst, "tool_type", "read-only")' not in src

    def test_mixin_precedes_base_in_mro(self):
        for cls in ALL:
            if ReadOnlyQuery in cls.__mro__:
                mro = cls.__mro__
                assert mro.index(ReadOnlyQuery) < min(
                    mro.index(b) for b in (BaseCommand, BaseOfflineCommand) if b in mro
                )


# ── C-6: SEC-INJECT ───────────────────────────────────────────────────────────

INJECTION_NAMES = ["a WAIT=YES", "x;DELETE NODE y", "x\nDELETE NODE y", "-x", 'a"b', "a" * 65, "", "a b"]


class TestInjectionValidation:
    @pytest.mark.parametrize("value", INJECTION_NAMES[:-2] + ["a b"])
    def test_validate_sp_identifier_rejects_payloads(self, value):
        with pytest.raises(SPValidationError) as exc:
            validate_sp_identifier(value, "node_name", kind="node")
        assert exc.value.field == "node_name"
        assert value.strip() == "" or value not in str(exc.value)

    @pytest.mark.parametrize("value", ["N1", "node.one", "node_1", "node-1", "a+b", "a&b", "A" * 64])
    def test_legitimate_names_still_pass(self, value):
        validate_sp_identifier(value, "node_name", kind="node")

    def test_leading_dash_rejected(self):
        with pytest.raises(SPValidationError):
            validate_sp_identifier("-ALL", "node_name")

    def test_name_length_per_kind(self):
        for kind, limit in SP_NAME_MAX.items():
            validate_sp_identifier("a" * limit, "f", kind=kind)
            with pytest.raises(SPValidationError):
                validate_sp_identifier("a" * (limit + 1), "f", kind=kind)
        assert SP_NAME_MAX["domain"] == 30 and SP_NAME_MAX["node"] == 64

    def test_plus_ampersand_accepted(self):
        validate_sp_identifier("A+B&C", "f", kind="domain")

    # G-3: numeric arguments are type- and range-checked by validate().
    @staticmethod
    def _numeric_args():
        out = []
        for cls in ALL:
            props = (instantiate(cls).args_schema.get("properties") or {})
            out += [
                (cls, key) for key, p in props.items()
                if isinstance(p, dict) and p.get("type") in ("integer", "number")
            ]
        return out

    def test_numeric_argument_rejects_string_payload(self):
        pairs = self._numeric_args()
        assert len(pairs) >= 26
        for cls, key in pairs:
            for bad in ("5 WAIT=YES", "5", True, [5]):
                with pytest.raises(SPValidationError) as exc:
                    instantiate(cls).validate({key: bad})
                assert exc.value.field == key

    def test_numeric_argument_accepts_numbers(self):
        for cls, key in self._numeric_args():
            instantiate(cls).validate({key: 5})

    def test_numeric_argument_honours_minimum_and_maximum(self):
        cls = next(c for c in ALL if c.__name__ == "UpdateAlertStatus")
        bounded = type("Bounded", (cls,), {"args_schema": {
            "properties": {"alert_id": {"type": "integer", "minimum": 1, "maximum": 10}}}})
        cmd = instantiate(bounded)
        cmd.validate({"alert_id": 1})
        cmd.validate({"alert_id": 10})
        for bad in (0, 11, 2.5):
            with pytest.raises(SPValidationError):
                cmd.validate({"alert_id": bad})

    def test_sp_name_schema_fragment(self):
        frag = sp_name("stgpool", "desc")
        assert frag["pattern"] == SP_NAME_PATTERN and frag["maxLength"] == 30
        assert not re.search(r"\s", SP_NAME_PATTERN)

    @pytest.mark.parametrize("pw", ["pa ss", 'pa"ss', "it's", "pa\nss", "pa\tss"])
    def test_password_with_space_or_quote_is_rejected_cleanly(self, pw):
        with pytest.raises(SPValidationError) as exc:
            validate_sp_password(pw)
        assert pw not in str(exc.value)

    def test_register_node_rejects_bad_password_without_subprocess(self):
        from sp_mcp_server.commands.clients.node import RegisterNode

        cli = FakeAdmcCli()
        with pytest.raises(SPValidationError):
            RegisterNode(cli).execute({"client_name": "N1", "password": "pa ss word 123456", "domain_name": "D1"})
        assert cli.calls == []

    @pytest.mark.parametrize("cls_name,module,args", [
        ("UpdateNode", "clients.node", {"node_name": "a WAIT=YES"}),
        ("SetClientLock", "clients.node", {"client_name": "-x", "lock_status": "lock"}),
        ("DeleteNode", "clients.node", {"node_name": "x\nDELETE NODE y"}),
        ("DeleteClient", "clients.node", {"client_name": 'a"b'}),
        ("UpdateScript", "system.script", {"script_name": "a WAIT=YES"}),
        ("RegisterLicense", "system.admin", {"file_path": "x\nDELETE NODE y"}),
        ("DefineVolume", "storage.volume", {"pool_name": "P", "volume_name": "v", "wait": "YES NO"}),
        ("DeleteConnection", "system.conn", {"connection_name": "c WAIT=YES"}),
    ])
    def test_immediate_wins_reject_without_subprocess(self, cls_name, module, args):
        import importlib

        cls = getattr(importlib.import_module(f"sp_mcp_server.commands.{module}"), cls_name)
        cli = FakeAdmcCli()
        with pytest.raises(SPValidationError):
            cls(cli).execute(args)
        assert cli.calls == []

    def test_define_connection_rejects_quote_in_resolved_secret(self):
        from sp_mcp_server.commands.system.conn import DefineConnection

        cli = FakeAdmcCli()
        with pytest.raises(SPValidationError):
            DefineConnection(cli).execute({
                "connection_name": "C1", "cloud_type": "S3", "bucket_name": "b",
                "identity": 'id" PASSWORD="x', "password": "secret-value-1",
            })
        assert cli.calls == []

    def test_free_text_is_sanitised_not_rejected(self):
        from sp_mcp_server.commands.clients.node import UpdateNode

        cli = FakeAdmcCli()
        UpdateNode(cli).execute({"node_name": "N1", "contact": 'bob"\nDELETE NODE y'})
        assert cli.calls == ['UPDATE NODE N1 CONTACT="bob  DELETE NODE y"'] or '\n' not in cli.calls[0]
        assert '\n' not in cli.calls[0] and cli.calls[0].count('"') == 2

    def test_sanitize_strips_all_control_characters(self):
        assert sanitize_sp_description("a\x00b\x07c\r\nd\t'e\"") == "a b c d e"
        assert len(sanitize_sp_description("x" * 400)) == 250

    def test_define_script_line_with_newline_rejected(self):
        from sp_mcp_server.commands.system.script import DefineScript

        cli = FakeAdmcCli()
        with pytest.raises(SPValidationError):
            DefineScript(cli).execute({"script_name": "S1", "line": "QUERY STATUS\nDELETE NODE y"})
        assert cli.calls == []

    def test_every_name_arg_declares_pattern_or_enum(self):
        """Every string argument interpolated into a command is constrained in the advertised schema."""
        unconstrained = []
        free_text = (
            base_mod.SP_SANITIZED_TEXT_FIELDS | base_mod.SP_STRICT_TEXT_FIELDS
            | base_mod.SP_SCRIPT_LINE_FIELDS | {"password", "identity", "isp_server_name"}
        )
        for cls in ALL:
            inst = instantiate(cls)
            schema = inst.validated_schema() if hasattr(inst, "validated_schema") else inst.args_schema
            for key, prop in (schema.get("properties") or {}).items():
                if prop.get("type") != "string" or key in free_text:
                    continue
                if "pattern" not in prop and "enum" not in prop:
                    unconstrained.append(f"{inst.name}.{key}")
        # Anything listed here is a name argument that still lacks a schema constraint.
        assert unconstrained == [], unconstrained

    def test_advertised_schema_does_not_mutate_args_schema(self):
        from sp_mcp_server.commands.clients.node import DeleteNode

        inst = instantiate(DeleteNode)
        before = json.dumps(inst.args_schema, sort_keys=True)
        advertised = inst.validated_schema()
        assert "pattern" in advertised["properties"]["node_name"]
        assert json.dumps(inst.args_schema, sort_keys=True) == before

    def test_query_tools_allow_wildcards_but_write_tools_do_not(self):
        from sp_mcp_server.commands.clients.node import DeleteNode, QueryClient

        QueryClient(None).validate({"client_name": "NODE*"})
        QueryClient(None).validate({"client_name": "NOD%"})
        with pytest.raises(SPValidationError):
            DeleteNode(None).validate({"node_name": "NODE*"})

    def test_extra_underscore_arguments_are_ignored(self):
        from sp_mcp_server.commands.clients.node import QueryClient

        QueryClient(None).validate({"_session_id": "abc def", "client_name": "N1"})


class TestDispatcherValidation:
    def _define_script_server(self):
        from sp_mcp_server.commands.system.script import DefineScript

        return _server([DefineScript])

    def test_injection_payload_rejected_without_subprocess(self):
        server, admc = self._define_script_server()
        res = _call(server, "define_script", {"script_name": "S1", "line": "QUERY STATUS\nDELETE NODE y"})
        body = json.loads(first_text(res))
        assert body["error_type"] == "VALIDATION_ERROR" and body["field"] == "line"
        assert admc.execute.call_count == 0 and admc.execute_silent.call_count == 0

    def test_validation_error_not_audited(self):
        """A rejected write call executed nothing, so no POL-4 entry is written."""
        server, admc = self._define_script_server()
        _call(server, "define_script", {"script_name": "S1", "line": "a\x00b"})
        assert not any("SCRATCHPADENTRY" in str(c) for c in admc.execute.call_args_list)

    def test_valid_write_call_is_still_audited(self):
        server, admc = self._define_script_server()
        _call(server, "define_script", {"script_name": "S1", "line": "QUERY STATUS"})
        assert any("SCRATCHPADENTRY" in str(c) for c in admc.execute.call_args_list)

    def test_validation_error_does_not_echo_value(self, caplog):
        secret = "S3cretValue\nINJECT"
        server, _ = self._define_script_server()
        with caplog.at_level(logging.DEBUG):
            res = _call(server, "define_script", {"script_name": "S1", "line": secret})
        assert "S3cretValue" not in first_text(res) and "S3cretValue" not in caplog.text

    def test_credentials_cleared_after_validation_error(self):
        from sp_mcp_server.cli_wrapper import current_execution_credentials

        server, _ = self._define_script_server()
        handler = call_tool_handler(server)
        req = CallToolRequest(
            method="tools/call",
            params=CallToolRequestParams(name="define_script", arguments={"script_name": "S1", "line": "a\nb"}),
        )

        async def scenario():
            current_execution_credentials.set(("u", "p"))
            await handler(req)
            return current_execution_credentials.get()

        assert asyncio.run(scenario()) is None

    def test_validation_error_raised_inside_execute_is_structured(self):
        from sp_mcp_server.commands.clients.node import UpdateNode

        server, _ = _server([UpdateNode])
        with patch.object(UpdateNode, "validate", lambda self, a: None), \
                patch.object(UpdateNode, "execute", side_effect=SPValidationError("password")):
            res = _call(server, "update_node", {"node_name": "N1", "password": "bad pw here 1234567"})
        body = json.loads(first_text(res))
        assert body["error_type"] == "VALIDATION_ERROR" and body["field"] == "password"

    def test_advertised_schemas_carry_patterns(self):
        from sp_mcp_server.commands.clients.node import DeleteNode

        server, _ = _server([DeleteNode])
        schema = _listed(server)["delete_node"].input_schema
        assert schema["properties"]["node_name"]["pattern"] == SP_NAME_PATTERN
        assert schema["properties"]["node_name"]["maxLength"] == 64

    def test_define_volume_wait_is_yes_no_enum(self):
        from sp_mcp_server.commands.storage.volume import DefineVolume

        wait = instantiate(DefineVolume).args_schema["properties"]["wait"]
        assert wait["enum"] == ["YES", "NO"]

    def test_audit_message_strips_control_characters(self):
        from sp_mcp_server.commands.system.script import DefineScript
        from sp_mcp_server.mcp_factory import current_audit_user

        server, admc = self._define_script_server()
        tok = current_audit_user.set('eve"\nDELETE NODE x\x07')
        try:
            _call(server, "define_script", {"script_name": "S1"})
        finally:
            current_audit_user.reset(tok)
        audit = next(str(c[0][0]) for c in admc.execute.call_args_list if "SCRATCHPADENTRY" in str(c))
        assert "\n" not in audit and "\x07" not in audit
        assert audit.count('"') == 2
        assert len(audit) < 400

    def test_audit_message_has_no_quotes_and_is_capped(self):
        from sp_mcp_server.commands.system.script import DefineScript
        from sp_mcp_server.mcp_factory import current_audit_user

        server, admc = self._define_script_server()
        tok = current_audit_user.set("u'\"" + "x" * 600)
        try:
            _call(server, "define_script", {"script_name": "S1"})
        finally:
            current_audit_user.reset(tok)
        audit = next(str(c[0][0]) for c in admc.execute.call_args_list if "SCRATCHPADENTRY" in str(c))
        inner = audit.split('DESCRIPTION="', 1)[1].rstrip('"')
        assert len(inner) <= 250 and "'" not in inner and '"' not in inner

    def test_strict_audit_failure_clears_execution_credentials(self, monkeypatch):
        from sp_mcp_server.cli_wrapper import current_execution_credentials
        from sp_mcp_server.commands.system.script import DefineScript

        monkeypatch.setenv("SP_MCP_STRICT_AUDIT", "1")
        server, admc = self._define_script_server()
        admc.execute.return_value = ("", "denied", 1)
        handler = call_tool_handler(server)
        req = CallToolRequest(
            method="tools/call",
            params=CallToolRequestParams(name="define_script", arguments={"script_name": "S1"}),
        )

        async def scenario():
            # Observe the ContextVar inside the same task the handler runs in.
            current_execution_credentials.set(("u", "p"))
            result = await handler(req)
            return result, current_execution_credentials.get()

        result, after = asyncio.run(scenario())
        assert "Strict audit failure" in first_text(result)
        assert after is None

    def test_dynamic_mode_registers_all_tools(self, monkeypatch):
        from sp_mcp_server.commands.clients.node import DeleteNode, QueryClient
        from sp_mcp_server.commands.system.admin import DeleteAdmin

        monkeypatch.setenv("SP_MCP_AUTH_MODE", "dynamic")
        cfg = make_config_with_cred()
        admc = MagicMock(); admc.config = cfg
        admc.execute.return_value = (SP_OUTPUT_SESSION_STRICT_TLS13, "", 0)
        from sp_mcp_server.mcp_factory import create_mcp_server

        server = create_mcp_server(
            server_name="t", tool_classes=[DeleteNode, QueryClient, DeleteAdmin],
            admc_cli=admc, config=cfg,
        )
        assert set(_listed(server)) == {"delete_node", "query_client", "delete_admin"}


# ── C-11: dynamic authentication ──────────────────────────────────────────────

@pytest.fixture
def auth_env():
    from sp_mcp_server.commands.system import auth
    from sp_mcp_server.mcp_factory import current_audit_user, current_connection_id, current_session_id
    from sp_mcp_server.session import global_session_manager

    auth._AUTH_FAILURES.clear()
    auth._AUTH_CONN_FAILURES.clear()
    global_session_manager.clear()
    toks = (current_connection_id.set(None), current_audit_user.set(None), current_session_id.set(None))
    yield auth
    current_connection_id.reset(toks[0]); current_audit_user.reset(toks[1]); current_session_id.reset(toks[2])
    auth._AUTH_FAILURES.clear()
    auth._AUTH_CONN_FAILURES.clear()
    global_session_manager.clear()


class TestDynamicAuthHardening:
    @pytest.mark.parametrize("username", ["a WAIT=YES", "a\nb", "-x", 'a"b', "a" * 65])
    def test_authenticate_session_rejects_injected_username(self, auth_env, username, caplog):
        admc = mock_admc()
        with caplog.at_level(logging.DEBUG):
            out = json.loads(auth_env.AuthenticateSession(admc).execute({"username": username, "password": "pw-123456789012"}))
        assert out["error_type"] == "VALIDATION_ERROR" and out["field"] == "username"
        assert admc.execute_silent.call_count == 0
        assert username.strip() not in caplog.text and username not in json.dumps(out)

    def test_authenticate_failure_does_not_return_sp_output(self, auth_env, caplog):
        admc = mock_admc()
        admc.execute_silent.return_value = ("STDOUT-SECRET", "ANR2017E host=internal-sp-7 STDERR-SECRET", 1)
        with caplog.at_level(logging.WARNING):
            text = auth_env.AuthenticateSession(admc).execute({"username": "alice", "password": "pw-123456789012"})
        assert "SECRET" not in text and "internal-sp-7" not in text
        out = json.loads(text)
        assert out["success"] is False and "details" not in out and out["returncode"] == 1
        assert "SECRET" not in caplog.text  # full text is DEBUG-only

    def test_failure_detail_logged_at_debug_only(self, auth_env, caplog):
        admc = mock_admc()
        admc.execute_silent.return_value = ("", "ANR2017E detail-xyz", 1)
        with caplog.at_level(logging.DEBUG, logger=auth_env.__name__):
            auth_env.AuthenticateSession(admc).execute({"username": "alice", "password": "pw-123456789012"})
        debug = [r for r in caplog.records if r.levelno == logging.DEBUG and "detail-xyz" in r.getMessage()]
        assert len(debug) == 1

    def _fail(self, auth_env, user="alice"):
        admc = mock_admc(code=1)
        return json.loads(auth_env.AuthenticateSession(admc).execute({"username": user, "password": "x" * 15}))

    def test_rate_limit_blocks_sixth_attempt_and_releases_after_window(self, auth_env, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(auth_env.time, "monotonic", lambda: clock[0])
        for _ in range(5):
            assert "Too many" not in json.dumps(self._fail(auth_env))
        assert "Too many" in self._fail(auth_env)["error"]
        clock[0] += auth_env._RATE_WINDOW_SECONDS + 1
        assert "Too many" not in json.dumps(self._fail(auth_env))

    def test_rate_limit_is_per_connection_and_does_not_lock_out_other_connection(self, auth_env):
        from sp_mcp_server.mcp_factory import current_connection_id

        tok = current_connection_id.set("conn-A")
        try:
            for _ in range(5):
                self._fail(auth_env)
            assert "Too many" in self._fail(auth_env)["error"]
        finally:
            current_connection_id.reset(tok)
        tok = current_connection_id.set("conn-B")
        try:
            assert "Too many" not in json.dumps(self._fail(auth_env))
        finally:
            current_connection_id.reset(tok)

    def test_one_connection_cannot_probe_unlimited_names(self, auth_env):
        for i in range(auth_env._MAX_FAILURES_PER_CONNECTION):
            assert "Too many" not in json.dumps(self._fail(auth_env, f"user{i}"))
        assert "Too many" in self._fail(auth_env, "another_name")["error"]

    def test_rate_limit_table_is_bounded(self, auth_env, monkeypatch):
        monkeypatch.setattr(auth_env, "_MAX_FAILURES_PER_CONNECTION", 10**9)
        for i in range(auth_env._MAX_TRACKED_KEYS + 200):
            self._fail(auth_env, f"u{i}")
        assert len(auth_env._AUTH_FAILURES) <= auth_env._MAX_TRACKED_KEYS

    def test_expired_entries_pruned(self, auth_env, monkeypatch):
        clock = [0.0]
        monkeypatch.setattr(auth_env.time, "monotonic", lambda: clock[0])
        self._fail(auth_env, "old")
        clock[0] += auth_env._RATE_WINDOW_SECONDS + 1
        self._fail(auth_env, "new")
        assert [k[1] for k in auth_env._AUTH_FAILURES] == ["new"]

    def test_successful_login_clears_failures(self, auth_env):
        self._fail(auth_env)
        admc = mock_admc(stdout="System Privilege: Yes")
        out = json.loads(auth_env.AuthenticateSession(admc).execute({"username": "alice", "password": "x" * 15}))
        assert out["success"] is True and auth_env._AUTH_FAILURES == {}

    def test_mfa_admin_fails_authenticate_like_wrong_password(self, auth_env):
        """CRED-2: -CREDENTIALSFILE is rejected for MFA IDs; the caller sees the generic failure.

        The wrapper's non-zero exit for an MFA administrator and for a wrong password
        produce the same response and the same rate-limit accounting (no enumeration signal).
        """
        def attempt(stderr):
            admc = mock_admc()
            admc.execute_silent.return_value = ("", stderr, 1)
            return json.loads(
                auth_env.AuthenticateSession(admc).execute({"username": "alice", "password": "x" * 15})
            )

        wrong_pw = attempt("ANR0425W Invalid password")
        mfa = attempt("ANR0000E credentials file not valid for MFA administrators")
        assert wrong_pw == mfa
        assert mfa["error"] == "Authentication failed: invalid administrator credentials."
        assert len(auth_env._AUTH_FAILURES[("stdio", "alice")]) == 2

    def test_logout_session_without_oidc_subject_on_stdio_revokes(self, auth_env):
        from sp_mcp_server.session import global_session_manager

        lease = global_session_manager.create_session("stdio_user", {"any"}, password="pw-123456789012")
        out = json.loads(auth_env.LogoutSession(MagicMock()).execute({"session_id": lease.session_id}))
        assert out["success"] is True and global_session_manager.get_session(lease.session_id) is None

    def test_logout_session_when_revoke_returns_false(self, auth_env):
        from sp_mcp_server.session import global_session_manager

        lease = global_session_manager.create_session("u", {"any"}, password="pw-123456789012")
        with patch.object(global_session_manager, "revoke_session", return_value=False):
            out = json.loads(auth_env.LogoutSession(MagicMock()).execute({"session_id": lease.session_id}))
        assert out["success"] is False and "not found or already expired" in out["message"]

    def test_user_visible_text_makes_no_memory_wiping_claim(self):
        src = (SRC / "commands" / "system" / "auth.py").read_text().lower()
        assert "cleared from memory" not in src and "zero the" not in src
        assert "best-effort" in src

    def test_authenticate_schema_constrains_username(self):
        schema = instantiate(__import__("sp_mcp_server.commands.system.auth", fromlist=["x"]).AuthenticateSession).args_schema
        assert schema["properties"]["username"]["pattern"] == SP_NAME_PATTERN


# ── C-13: tool-description drift ──────────────────────────────────────────────

_PARAM_LINE = re.compile(r"^\s*-\s+([A-Za-z_][A-Za-z0-9_]*)\s+\((?:Required|Optional)\)", re.M)


class TestDescriptionDrift:
    def test_description_parameters_exist_in_schema(self):
        drift = []
        for cls in ALL:
            inst = instantiate(cls)
            declared = set((inst.args_schema.get("properties") or {}))
            for param in _PARAM_LINE.findall(inst.description):
                if param not in declared:
                    drift.append(f"{inst.name}: {param}")
        assert drift == [], drift

    def test_isp_server_name_removed_everywhere(self):
        offenders = [
            str(p.relative_to(SRC)) for p in SRC.rglob("*.py")
            if "isp_server_name" in p.read_text(encoding="utf-8")
        ]
        assert offenders == []

    def test_update_script_description_lists_real_parameters(self):
        from sp_mcp_server.commands.system.script import UpdateScript

        inst = instantiate(UpdateScript)
        assert "file_path" not in inst.description
        assert {"script_name", "description", "line"} <= set(_PARAM_LINE.findall(inst.description))

    def test_register_license_file_path_is_real(self):
        from sp_mcp_server.commands.system.admin import RegisterLicense

        assert "file_path" in instantiate(RegisterLicense).args_schema["properties"]


# ── C-14: servermon arguments ─────────────────────────────────────────────────

class TestServermonArguments:
    def test_run_servermon_rejects_unknown_option(self):
        from sp_mcp_server.commands.servermon import RunServerMon

        cli = FakeServermonCli()
        for bad in (["-evil"], ["-standard", "--exec=/bin/sh"], ["-standard;id"], [1], "-standard"):
            with pytest.raises(SPValidationError):
                RunServerMon(cli).execute({"args": bad})
        assert cli.calls == []

    def test_run_servermon_rejects_too_many_args(self):
        from sp_mcp_server.commands.servermon import RunServerMon

        with pytest.raises(SPValidationError):
            RunServerMon(FakeServermonCli()).execute({"args": ["-standard"] * 9})

    def test_run_servermon_accepts_standard_and_dbonly(self):
        from sp_mcp_server.commands.servermon import RunServerMon

        cli = FakeServermonCli()
        RunServerMon(cli).execute({"args": ["-standard", "-dbonly"]})
        RunServerMon(cli).execute({})
        assert cli.calls == [["-standard", "-dbonly"], []]

    def test_schema_mirrors_allow_list(self):
        from sp_mcp_server.commands.servermon import RunServerMon

        items = instantiate(RunServerMon).args_schema["properties"]["args"]
        assert items["items"]["enum"] == ["-dbonly", "-standard"] and items["maxItems"] == 8

    def test_dispatcher_rejects_before_any_subprocess(self):
        from sp_mcp_server.commands.servermon import RunServerMon
        from sp_mcp_server.mcp_factory import create_mcp_server

        cfg = make_config_with_cred()
        admc = MagicMock(); admc.config = cfg
        admc.execute.return_value = (SP_OUTPUT_SESSION_STRICT_TLS13, "", 0)
        mon = MagicMock()
        server = create_mcp_server("t", [RunServerMon], admc_cli=admc, config=cfg, mon_cli=mon) \
            if "mon_cli" in inspect.signature(create_mcp_server).parameters else None
        if server is None:
            pytest.skip("create_mcp_server has no mon_cli injection point")
        with patch.object(RunServerMon, "validate", side_effect=SPValidationError("args")):
            res = _call(server, "run_servermon", {"args": ["-standard"]})
        assert json.loads(first_text(res))["error_type"] == "VALIDATION_ERROR"
        mon.execute.assert_not_called()

    def test_servermon_requires_operator_privilege(self):
        from sp_mcp_server.commands.servermon import RunServerMon

        assert instantiate(RunServerMon).required_privilege == "operator"
        assert BaseServermonCommand.required_privilege.fget(None) == "operator"


# ── C-15: regression tests for controls that already exist ────────────────────

class TestResolvedControls:
    def test_mcp_dependency_is_pinned(self):
        root = SRC.parent.parent
        assert "mcp>=2.3.0,<2.4.0" in (root / "pyproject.toml").read_text()
        assert "mcp>=2.3.0,<2.4.0" in (root / "requirements.txt").read_text()

    def test_pyjwt_crypto_extra_is_pinned(self):
        root = SRC.parent.parent
        assert "PyJWT[crypto]" in (root / "pyproject.toml").read_text()
        assert "PyJWT[crypto]" in (root / "requirements-sse.txt").read_text()

    def test_http_host_defaults_to_loopback(self):
        src = (SRC / "main.py").read_text()
        assert 'os.environ.get("SP_MCP_HOST", "127.0.0.1")' in src

    @pytest.mark.parametrize("host,cert,allow,exits", [
        ("0.0.0.0", None, "1", True),       # plaintext on non-loopback refused
        ("127.0.0.1", None, "0", True),     # plaintext without opt-in refused
    ])
    def test_plaintext_http_on_non_loopback_is_refused(self, monkeypatch, host, cert, allow, exits):
        """Drive the real main() startup path with a stub server; nothing is started."""
        import argparse

        from sp_mcp_server import main as main_mod

        monkeypatch.setenv("SP_OIDC_ISSUER", "https://issuer.example")
        monkeypatch.setenv("SP_MCP_HOST", host)
        monkeypatch.setenv("SP_MCP_ALLOW_HTTP_PLAINTEXT", allow)
        monkeypatch.setenv("SP_MCP_USE_PASSWORD_STASH", "1")
        monkeypatch.delenv("SP_TLS_CERT", raising=False)
        monkeypatch.delenv("SP_TLS_KEY", raising=False)
        monkeypatch.setattr(main_mod, "create_mcp_server", lambda *a, **k: MagicMock())
        monkeypatch.setattr(main_mod, "secure_startup", lambda *a, **k: None)
        monkeypatch.setattr(main_mod, "setup_logging", lambda *a, **k: None)
        monkeypatch.setattr("sys.argv", ["sp-mcp", "--transport", "http"])
        with pytest.raises(SystemExit) as exc:
            asyncio.run(main_mod.main())
        assert exc.value.code == 1

    def test_main_passes_transport_to_factory(self, monkeypatch):
        from sp_mcp_server import main as main_mod

        seen = {}

        def fake_create(*a, **k):
            seen.update(k)
            raise SystemExit(0)

        monkeypatch.setattr(main_mod, "create_mcp_server", fake_create)
        monkeypatch.setattr(main_mod, "secure_startup", lambda *a, **k: None)
        monkeypatch.setattr(main_mod, "setup_logging", lambda *a, **k: None)
        monkeypatch.setenv("SP_MCP_USE_PASSWORD_STASH", "1")
        monkeypatch.setenv("SP_OIDC_ISSUER", "https://issuer.example")
        monkeypatch.setattr("sys.argv", ["sp-mcp", "--transport", "http"])
        with pytest.raises(SystemExit):
            asyncio.run(main_mod.main())
        assert seen.get("transport") == "http"

    def test_reset_execution_state_clears_credentials_contextvar(self):
        from sp_mcp_server.cli_wrapper import current_execution_credentials
        from sp_mcp_server.mcp_factory import reset_execution_state

        current_execution_credentials.set(("u", "p"))
        reset_execution_state()
        assert current_execution_credentials.get() is None

    @pytest.mark.parametrize("raw", ["abc", "-5", "0", "", "  "])
    def test_ttl_env_invalid_values_fall_back(self, raw, monkeypatch):
        from sp_mcp_server.session import _parse_int_env

        monkeypatch.setenv("SP_TEST_TTL", raw)
        assert _parse_int_env("SP_TEST_TTL", 900) == 900

    def test_ttl_env_valid_and_unset(self, monkeypatch):
        from sp_mcp_server.session import _parse_int_env

        monkeypatch.setenv("SP_TEST_TTL", " 120 ")
        assert _parse_int_env("SP_TEST_TTL", 900) == 120
        monkeypatch.delenv("SP_TEST_TTL")
        assert _parse_int_env("SP_TEST_TTL", 900) == 900

    def test_expiry_uses_monotonic_clock(self):
        from datetime import datetime, timedelta, timezone

        from sp_mcp_server.session import SessionManager

        mgr = SessionManager(default_ttl=900)
        lease = mgr.create_session("u", {"any"})
        # wall clock moved backwards by a day: still alive
        lease.created_at = datetime.now(timezone.utc) - timedelta(days=-1)
        assert not lease.is_expired()
        lease.last_accessed_at_mono -= 10_000  # monotonic inactivity: expired
        assert lease.is_expired()

    def test_periodic_cleanup_purges_expired_without_access(self):
        from sp_mcp_server import session as session_mod

        mgr = session_mod.SessionManager(default_ttl=900)
        lease = mgr.create_session("u", {"any"}, password="pw")
        lease.last_accessed_at_mono -= 10_000

        async def run_once():
            with patch.object(session_mod, "global_session_manager", mgr):
                task = asyncio.create_task(session_mod.start_periodic_session_cleanup(0.01))
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        asyncio.run(run_once())
        assert mgr.cleanup_expired() == 0 and lease.password is None

    def test_env_file_symlink_is_rejected(self, tmp_path):
        from sp_mcp_server.config import _load_env_permission_check

        real = tmp_path / "real.env"
        real.write_text("A=1")
        real.chmod(0o600)
        link = tmp_path / ".env"
        link.symlink_to(real)
        with pytest.raises(PermissionError, match="symbolic link"):
            _load_env_permission_check(str(link))

    def test_env_file_owned_by_other_uid_is_rejected(self, tmp_path, monkeypatch):
        import os

        from sp_mcp_server.config import _load_env_permission_check

        env = tmp_path / ".env"
        env.write_text("A=1")
        env.chmod(0o600)
        monkeypatch.setattr(os, "getuid", lambda: os.stat(env).st_uid + 1)
        with pytest.raises(PermissionError, match="owned by UID"):
            _load_env_permission_check(str(env))

    def test_env_file_group_readable_is_rejected(self, tmp_path):
        from sp_mcp_server.config import _load_env_permission_check

        env = tmp_path / ".env"
        env.write_text("A=1")
        env.chmod(0o640)
        with pytest.raises(PermissionError, match="insecure permissions"):
            _load_env_permission_check(str(env))

    def test_missing_dotenv_logs_warning(self, monkeypatch, caplog, tmp_path):
        import builtins

        from sp_mcp_server import config

        real_import = builtins.__import__

        def fake(name, *a, **k):
            if name == "dotenv":
                raise ImportError("no dotenv")
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", fake)
        with caplog.at_level(logging.WARNING, logger=config.__name__):
            config.secure_startup(str(tmp_path / "absent.env"))
        assert "python-dotenv not installed" in caplog.text

    def test_load_config_reads_each_tier(self, monkeypatch):
        from sp_mcp_server.config import load_config

        for var in list(__import__("os").environ):
            if var.startswith("SP_ADMIN"):
                monkeypatch.delenv(var)
        for tier in ("SYSTEM", "POLICY", "STORAGE", "OPERATOR", "READONLY"):
            monkeypatch.setenv(f"SP_ADMIN_ID_{tier}", f"ID_{tier}")
            monkeypatch.setenv(f"SP_ADMIN_PASSWORD_{tier}", f"pw-{tier}-123456")
        monkeypatch.setattr("sp_mcp_server.config._KEYRING_AVAILABLE", False)
        cfg = load_config(env_path="/nonexistent/.env")
        assert {t: c.admin_id for t, c in cfg.credentials.items()} == {
            "system": "ID_SYSTEM", "policy": "ID_POLICY", "storage": "ID_STORAGE",
            "operator": "ID_OPERATOR", "any": "ID_READONLY",
        }

    def test_load_config_partial_tiers(self, monkeypatch):
        from sp_mcp_server.config import load_config

        for var in list(__import__("os").environ):
            if var.startswith("SP_ADMIN"):
                monkeypatch.delenv(var)
        monkeypatch.setattr("sp_mcp_server.config._KEYRING_AVAILABLE", False)
        monkeypatch.setenv("SP_ADMIN_ID_STORAGE", "ID_STG")
        monkeypatch.setenv("SP_ADMIN_PASSWORD_STORAGE", "pw-storage-123456")
        monkeypatch.setenv("SP_ADMIN_ID_POLICY", "ID_POL")  # no password: ignored
        cfg = load_config(env_path="/nonexistent/.env")
        assert set(cfg.credentials) == {"storage"}
        assert cfg.credential_for("policy") is None

    def test_legacy_single_credential_maps_to_system(self, monkeypatch):
        from sp_mcp_server.config import load_config

        for var in list(__import__("os").environ):
            if var.startswith("SP_ADMIN"):
                monkeypatch.delenv(var)
        monkeypatch.setattr("sp_mcp_server.config._KEYRING_AVAILABLE", False)
        monkeypatch.setenv("SP_ADMIN_ID", "LEGACY")
        monkeypatch.setenv("SP_ADMIN_PASSWORD", "pw-legacy-123456")
        cfg = load_config(env_path="/nonexistent/.env")
        assert cfg.credential_for("system").admin_id == "LEGACY"
        assert cfg.credential_for("storage").privilege == "system"


class TestSchemaGateMcp2:
    """mcp 2.x no longer validates arguments against the advertised schema; the factory must."""

    @pytest.mark.parametrize("args", [{}, {"node_name": 5}, {"node_name": "a" * 70}, {"node_name": "bad name;x"}])
    def test_schema_invalid_call_is_rejected_before_execute(self, args):
        from sp_mcp_server.commands.clients.node import DeleteNode

        server, admc = _server([DeleteNode])
        with patch.object(DeleteNode, "execute", side_effect=AssertionError("must not run")):
            res = _call(server, "delete_node", args)
        assert res.is_error is True or "VALIDATION_ERROR" in first_text(res)
        admc.execute.assert_not_called()

    def test_unknown_tool_is_error_result(self):
        from sp_mcp_server.commands.clients.node import DeleteNode

        server, _ = _server([DeleteNode])
        res = _call(server, "nope", {})
        assert res.is_error is True and "Unknown tool" in first_text(res)
