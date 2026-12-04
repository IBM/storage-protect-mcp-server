from sp_mcp_server.commands.system.server import QueryServerStatus
from sp_mcp_server.commands.operations.misc import QueryActivityLog
from sp_mcp_server.commands.servermon import RunServerMon

from tests.fixtures import (
    FakeAdmcCli,
    FakeServermonCli,
    SP_OUTPUT_STATUS_OK,
    SP_OUTPUT_SERVERMON_OK,
    CMD_QUERY_STATUS,
    CMD_QUERY_ACTLOG_SEARCH,
    CMD_QUERY_ACTLOG_FILTERED,
    ACTLOG_SEARCH_TERM,
    ACTLOG_BEGIN_DATE,
    ACTLOG_END_DATE,
    ACTLOG_BEGIN_TIME,
    ACTLOG_END_TIME,
    SERVERMON_ARGS_STANDARD_DBONLY,
)


def test_query_server_status():
    cli = FakeAdmcCli(stdout=SP_OUTPUT_STATUS_OK)
    cmd = QueryServerStatus(cli)  # type: ignore[arg-type]

    result = cmd.execute({})

    assert cli.calls == [CMD_QUERY_STATUS]
    assert result == SP_OUTPUT_STATUS_OK


def test_query_activity_log_with_search_only():
    cli = FakeAdmcCli()
    cmd = QueryActivityLog(cli)  # type: ignore[arg-type]

    cmd.execute({"search": "ANR2968E"})

    assert cli.calls == [CMD_QUERY_ACTLOG_SEARCH]


def test_query_activity_log_with_time_filters():
    cli = FakeAdmcCli()
    cmd = QueryActivityLog(cli)  # type: ignore[arg-type]

    cmd.execute(
        {
            "search": ACTLOG_SEARCH_TERM,
            "begindate": ACTLOG_BEGIN_DATE,
            "enddate": ACTLOG_END_DATE,
            "begintime": ACTLOG_BEGIN_TIME,
            "endtime": ACTLOG_END_TIME,
        }
    )

    assert cli.calls == [CMD_QUERY_ACTLOG_FILTERED]


def test_run_servermon_forwards_args():
    cli = FakeServermonCli(stdout=SP_OUTPUT_SERVERMON_OK)
    cmd = RunServerMon(cli)  # type: ignore[arg-type]

    result = cmd.execute({"args": SERVERMON_ARGS_STANDARD_DBONLY})

    assert cli.calls == [SERVERMON_ARGS_STANDARD_DBONLY]
    assert result == SP_OUTPUT_SERVERMON_OK


# ---------------------------------------------------------------------------
# INT-3 Secrets reference resolution tests (_resolve_secret & DefineConnection)
# ---------------------------------------------------------------------------


def test_resolve_secret_keyring_success(monkeypatch):
    """INT-3: Resolve 'keyring:<key>' successfully via OS keyring."""
    import keyring
    from sp_mcp_server.commands.system.conn import _resolve_secret, _SECRETS_KEYRING_SERVICE

    monkeypatch.setattr(keyring, "get_password", lambda svc, user: "cloud_key_value" if svc == _SECRETS_KEYRING_SERVICE and user == "s3user" else None)
    resolved = _resolve_secret("keyring:s3user")
    assert resolved == "cloud_key_value"


def test_resolve_secret_keyring_not_found_raises(monkeypatch):
    """INT-3: Raise ValueError when keyring secret is missing."""
    import pytest
    import keyring
    from sp_mcp_server.commands.system.conn import _resolve_secret

    monkeypatch.setattr(keyring, "get_password", lambda svc, user: None)
    with pytest.raises(ValueError, match="Secret 'unknown_user' not found in keyring"):
        _resolve_secret("keyring:unknown_user")


def test_resolve_secret_env_success(monkeypatch):
    """INT-3: Resolve 'env:<VAR>' successfully from environment."""
    from sp_mcp_server.commands.system.conn import _resolve_secret

    monkeypatch.setenv("SP_CLOUD_ACCESS_KEY", "env_resolved_key_789")
    resolved = _resolve_secret("env:SP_CLOUD_ACCESS_KEY")
    assert resolved == "env_resolved_key_789"


def test_resolve_secret_env_not_found_raises(monkeypatch):
    """INT-3: Raise ValueError when referenced env var is unset."""
    import pytest
    from sp_mcp_server.commands.system.conn import _resolve_secret

    monkeypatch.delenv("UNSET_CLOUD_KEY", raising=False)
    with pytest.raises(ValueError, match="Environment variable 'UNSET_CLOUD_KEY' is not set"):
        _resolve_secret("env:UNSET_CLOUD_KEY")


def test_resolve_secret_literal_fallback():
    """INT-3: Accept literal fallback string with warning."""
    from sp_mcp_server.commands.system.conn import _resolve_secret

    resolved = _resolve_secret("literal_secret_value")
    assert resolved == "literal_secret_value"


def test_define_connection_uses_resolved_secrets_and_execute_silent(monkeypatch):
    """INT-3: DefineConnection resolves secrets and uses execute_silent."""
    import keyring
    from sp_mcp_server.commands.system.conn import DefineConnection, _SECRETS_KEYRING_SERVICE

    monkeypatch.setattr(keyring, "get_password", lambda svc, user: "resolved_secret_pass" if user == "s3secret" else None)
    monkeypatch.setenv("SP_S3_ID_VAR", "resolved_access_id")

    calls = []
    class MockAdmc:
        def execute_silent(self, cmd, **kwargs):
            calls.append(cmd)
            return ("ANR2017I DEFINE CONNECTION completed.", "", 0)

    cmd = DefineConnection(MockAdmc())
    result = cmd.execute({
        "connection_name": "S3_CONN",
        "cloud_type": "S3",
        "bucket_name": "backup-bucket",
        "identity": "env:SP_S3_ID_VAR",
        "password": "keyring:s3secret",
    })

    assert len(calls) == 1
    assert "DEFINE CONNECTION S3_CONN" in calls[0]
    assert "IDENTITY=\"resolved_access_id\"" in calls[0]
    assert "PASSWORD=\"resolved_secret_pass\"" in calls[0]
    assert "ANR2017I" in result

