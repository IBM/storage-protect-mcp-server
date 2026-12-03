"""C-3: single, label-based privilege parser shared by startup (ACC-2) and dynamic auth."""

import ast
import pathlib

import pytest

from sp_mcp_server.privileges import (
    discover_privileges,
    parse_admins_select,
    parse_session_security,
    parse_sp_privileges,
)
from tests.fixtures import (
    SP_OUTPUT_ADMINS_SELECT_POLICY_STORAGE,
    SP_OUTPUT_ADMINS_SELECT_SYSTEM,
    SP_OUTPUT_PRIVILEGE_INCLUDED,
    SP_OUTPUT_PRIVILEGE_MALFORMED,
    SP_OUTPUT_PRIVILEGE_MARKER_ONLY,
    SP_OUTPUT_PRIVILEGE_NONE,
    SP_OUTPUT_PRIVILEGE_POLICY_STORAGE,
    SP_OUTPUT_PRIVILEGE_SYSTEM,
    SP_OUTPUT_PRIVILEGE_SYSTEM_NO_POLICY_YES,
)

ALL = frozenset({"any", "operator", "storage", "policy", "system"})
SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "sp_mcp_server"


class TestParseSpPrivileges:
    def test_system_implies_all_classes(self):
        assert parse_sp_privileges(SP_OUTPUT_PRIVILEGE_SYSTEM) == ALL

    def test_included_with_system_rows(self):
        assert parse_sp_privileges(SP_OUTPUT_PRIVILEGE_INCLUDED) == ALL

    def test_marker_only_output_means_system(self):
        assert parse_sp_privileges(SP_OUTPUT_PRIVILEGE_MARKER_ONLY) == ALL

    def test_policy_and_storage_only(self):
        assert parse_sp_privileges(SP_OUTPUT_PRIVILEGE_POLICY_STORAGE) == frozenset({"any", "policy", "storage"})

    def test_system_no_with_policy_yes_does_not_yield_system(self):
        got = parse_sp_privileges(SP_OUTPUT_PRIVILEGE_SYSTEM_NO_POLICY_YES)
        assert got == frozenset({"any", "policy"})
        assert "system" not in got

    @pytest.mark.parametrize("out", ["", None, SP_OUTPUT_PRIVILEGE_NONE, SP_OUTPUT_PRIVILEGE_MALFORMED])
    def test_unparseable_fails_closed_to_any(self, out):
        assert parse_sp_privileges(out) == frozenset({"any"})

    def test_csv_with_no_labels_does_not_guess_from_positions(self):
        csv = "ADMIN1,2026-01-01,1,2026-01-01,8,Yes,0,No,,Yes,Yes,Yes,Yes,Yes\n"
        assert parse_sp_privileges(csv) == frozenset({"any"})

    def test_case_insensitive(self):
        assert parse_sp_privileges("system privilege: YES\n") == ALL


class TestAdminsSelect:
    def test_select_policy_storage(self):
        got = parse_admins_select(SP_OUTPUT_ADMINS_SELECT_POLICY_STORAGE, "admin1")
        assert got == frozenset({"any", "policy", "storage"})

    def test_select_system(self):
        assert parse_admins_select(SP_OUTPUT_ADMINS_SELECT_SYSTEM, "ADMIN1") == ALL

    def test_select_other_admin_row_is_ignored(self):
        assert parse_admins_select(SP_OUTPUT_ADMINS_SELECT_SYSTEM, "someone_else") is None

    def test_select_garbage_returns_none(self):
        assert parse_admins_select("ADMIN1,maybe,no,no,no\n", "ADMIN1") is None


class TestDiscover:
    def test_select_path_preferred_and_quoted_as_one_argument(self):
        import shlex

        calls = []

        def run(cmd):
            calls.append(cmd)
            return SP_OUTPUT_ADMINS_SELECT_POLICY_STORAGE, "", 0

        assert discover_privileges(run, "ADMIN1") == frozenset({"any", "policy", "storage"})
        assert len(calls) == 1 and calls[0].startswith("SELECT ")
        argv = shlex.split(calls[0])
        assert argv[-1] == "upper(admin_name)=upper('ADMIN1')"  # WHERE clause stays a single token

    def test_falls_back_to_query_admin_when_select_fails(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            if cmd.startswith("SELECT"):
                return "", "ANR2034E column not found", 1
            return SP_OUTPUT_PRIVILEGE_POLICY_STORAGE, "", 0

        assert discover_privileges(run, "ADMIN1") == frozenset({"any", "policy", "storage"})
        assert calls[1] == "QUERY ADMIN ADMIN1 FORMAT=DETAILED"

    def test_returns_none_when_both_fail(self):
        assert discover_privileges(lambda c: ("", "err", 1), "ADMIN1") is None

    def test_unsafe_admin_id_never_reaches_select(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            return SP_OUTPUT_PRIVILEGE_NONE, "", 0

        discover_privileges(run, "x') OR ('1'='1")
        assert all(not c.startswith("SELECT") for c in calls)


class TestSessionSecurity:
    def test_labelled(self):
        assert parse_session_security("Session Security: Strict\nTransport Method: TLS 1.3") == ("Strict", "TLS 1.3")

    def test_value_based_without_positions(self):
        assert parse_session_security("ADMIN1,x,y,Strict,TLS 1.2,z") == ("Strict", "TLS 1.2")

    def test_unknown(self):
        assert parse_session_security("nothing here") == ("", "")


class TestSingleParserUsed:
    def test_auth_and_factory_use_the_shared_functions(self):
        auth = (SRC / "commands/system/auth.py").read_text()
        factory = (SRC / "mcp_factory.py").read_text()
        assert "parse_sp_privileges" in auth and "_parse_privileges" not in auth
        assert "discover_privileges" in factory and "_parse_sp_privilege" not in factory

    def test_no_positional_csv_indexing_left(self):
        for name in ("mcp_factory.py", "commands/system/auth.py", "privileges.py"):
            tree = ast.parse((SRC / name).read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                        and isinstance(node.slice.value, int) and node.slice.value >= 5:
                    name_id = getattr(node.value, "id", "")
                    assert name_id not in ("tokens", "fields"), f"{name}: positional index {node.slice.value}"
