"""PostgreSQL evidence reader (preview): parameterized, read-only, and explicit about what it could not read."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from security_lakehouse import connectors_postgres as pg
from security_lakehouse import netguard
from security_lakehouse.connector_runner import run_connector_sync
from security_lakehouse.connector_state import append_config_event, configure_payload_error, run_probe
from security_lakehouse.execution_mode import server_execution
from security_lakehouse.io import read_json
from security_lakehouse.lake_mapping import MappingError, compile_select, resolve_mapping_ref

psycopg = pytest.importorskip("psycopg")

CONNECTOR = "postgres-evidence-db"
NOW = datetime.now(UTC).replace(microsecond=0)
CREDENTIALS = {"host": "db.example.com", "database": "hr", "user": "reader", "credential_ref": "APP_DB_PASSWORD"}
ENV = {"APP_DB_PASSWORD": "synthetic-password"}


def _spec(table: str = "hr.accounts", **overrides: Any) -> Any:
    fields = {
        "id": {"column": "id"},
        "observed_at": {"column": "checked_at"},
        "asset_id": {"column": "user"},
        "asset_type": {"const": "identity_account"},
        "event_type": {"const": "identity.mfa_enrollment"},
        "status": {"const": "not_evaluated"},
    }
    rules = [
        {
            "name": name,
            "when": [{"column": "mfa", "op": "eq", "value": value}],
            "status": status,
            "safeguard_ids": ["SG-MFAENROLLMENT-001"],
        }
        for name, value, status in (("enrolled", True, "pass"), ("missing", False, "open"))
    ]
    return {
        "spec_version": 1,
        "name": "accounts",
        "source": {"table": table},
        "fields": fields,
        "rules": rules,
        **overrides,
    }


def _connect_args(monkeypatch: pytest.MonkeyPatch, credentials: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    class Stop(Exception):
        pass

    def connect(**params: Any) -> Any:
        seen.update(params)
        raise Stop

    monkeypatch.setattr(psycopg, "connect", connect)
    client = pg.client_from_config(credentials, kwargs.pop("options", {}), env=kwargs.pop("env", ENV))
    with pytest.raises(Stop):
        client.fetch_mapping_rows(resolve_mapping_ref(_spec()), since=None, limit=1)
    return seen


def test_query_quotes_identifiers_and_binds_every_value() -> None:
    spec = resolve_mapping_ref(_spec(filters=[{"column": "user", "op": "in", "value": ["a'; DROP TABLE x", "b"]}]))
    query = compile_select(spec, "postgres", since="2026-09-21T00:00:00Z", limit=5)
    assert 'FROM "hr"."accounts"' in query.sql
    assert '"user" IN (%(p0)s, %(p1)s)' in query.sql
    assert '"checked_at" >= CAST(%(since)s AS timestamptz)' in query.sql
    assert "DROP" not in query.sql and "2026" not in query.sql
    assert query.params["p0"] == "a'; DROP TABLE x"


def test_a_table_in_another_database_is_refused() -> None:
    with pytest.raises(MappingError, match="too many parts"):
        compile_select(resolve_mapping_ref(_spec("other.hr.accounts")), "postgres")


def test_connection_verifies_the_server_and_ignores_ambient_libpq_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGHOST", "elsewhere.example.net")
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.9")
    monkeypatch.setenv("PGSSLMODE", "disable")
    monkeypatch.setenv("PGOPTIONS", "-c row_security=on")
    args = _connect_args(monkeypatch, CREDENTIALS)
    assert (args["host"], args["port"], args["dbname"], args["user"]) == ("db.example.com", 5432, "hr", "reader")
    assert args["password"] == "synthetic-password"
    assert args["sslmode"] == "verify-full" and args["hostaddr"] == ""
    assert Path(args["sslrootcert"]).is_file()
    assert (args["options"], args["sslcertmode"], args["gssencmode"]) == ("", "disable", "disable")


def test_a_private_ca_file_is_named_by_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    credentials = {**CREDENTIALS, "ca_file_ref": "APP_DB_CA"}
    args = _connect_args(monkeypatch, credentials, env={**ENV, "APP_DB_CA": "/etc/ssl/company-ca.pem"})
    assert (args["sslmode"], args["sslrootcert"]) == ("verify-full", "/etc/ssl/company-ca.pem")
    with pytest.raises(ValueError, match="ca_file_ref"):
        pg.client_from_config(credentials, {}, env=ENV)


def test_a_host_without_a_ca_bundle_needs_an_explicit_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pg.ssl, "get_default_verify_paths", lambda: type("Paths", (), {"cafile": None}))
    monkeypatch.setattr(pg, "_CA_BUNDLES", ())
    with pytest.raises(ValueError, match="ca_file_ref"):
        pg.client_from_config(CREDENTIALS, {}, env=ENV)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"host": ""}, "host"),
        ({"host": "a.example.com,b.example.com"}, "host"),
        ({"host": "/var/run/postgresql"}, "host"),
        ({"host": "db.example.com sslmode=disable"}, "host"),
        ({"port": "0"}, "port"),
        ({"port": "abc"}, "port"),
        ({"database": ""}, "database"),
        ({"database": "host=evil.example.net"}, "database"),
        ({"user": ""}, "user"),
        ({"credential_ref": "NOT_SET"}, "credential_ref"),
        ({"sslmode": "require"}, "sslmode"),
        ({"sslmode": "disable"}, "loopback"),
        ({"sslmode": "disable", "host": "::1%x,127.0.0.1"}, "host"),
    ],
)
def test_unsafe_or_incomplete_connection_settings_are_refused(change: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message) as caught:
        pg.client_from_config({**CREDENTIALS, **change}, {}, env=ENV)
    assert "synthetic-password" not in str(caught.value)


@pytest.mark.parametrize("value", ["0", "3601", "soon"])
def test_statement_timeout_is_bounded(value: str) -> None:
    with pytest.raises(ValueError, match="statement_timeout_seconds"):
        pg.client_from_config(CREDENTIALS, {"statement_timeout_seconds": value}, env=ENV)


def test_server_mode_pins_a_public_address_and_refuses_private_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    addresses = {"db.example.com": "93.184.216.34", "internal.example.com": "10.0.0.5"}
    monkeypatch.setattr(netguard.socket, "getaddrinfo", lambda host, *_a, **_k: [(2, 1, 6, "", (addresses[host], 0))])
    name = "GRC_LAKE_TENANT_ACME__DB"
    credentials = {**CREDENTIALS, "credential_ref": name}
    env = {name: "synthetic-password"}
    with server_execution("acme"):
        assert _connect_args(monkeypatch, credentials, env=env)["hostaddr"] == "93.184.216.34"
        private = pg.client_from_config({**credentials, "host": "internal.example.com"}, {}, env=env)
        with pytest.raises(ValueError, match="non-public"):
            private.fetch_mapping_rows(resolve_mapping_ref(_spec()), since=None, limit=1)
        with pytest.raises(ValueError, match="loopback"):
            pg.client_from_config({**credentials, "host": "127.0.0.1", "sslmode": "disable"}, {}, env=env)
        monkeypatch.setenv("GRC_LAKE_POSTGRES_PRIVATE_HOSTS", "internal.example.com")
        allowed = _connect_args(monkeypatch, {**credentials, "host": "internal.example.com"}, env=env)
        assert allowed["hostaddr"] == "10.0.0.5"


def test_enabling_needs_a_scope_a_credential_and_a_mapping() -> None:
    def error(credentials: dict[str, Any], options: dict[str, Any]) -> str | None:
        return configure_payload_error(
            connector_id=CONNECTOR, state="enabled", credentials=credentials, options=options
        )

    message = error({}, {}) or ""
    assert all(field in message for field in ("host", "database", "user", "credential_ref", "mapping"))
    assert error(CREDENTIALS, {"mapping": _spec()}) is None


def _enable(lake: Path, credentials: dict[str, Any], **options: Any) -> None:
    append_config_event(
        lake,
        connector_id=CONNECTOR,
        state="enabled",
        actor="test",
        credentials=credentials,
        options={"mapping": _spec(), **options},
    )


def _verdicts(lake: Path) -> dict[str, str]:
    rows = read_json(lake / "gold/ccf_assessment.json")["asset_results"]
    return {row["asset_id"]: row["status"] for row in rows if row["safeguard_id"] == "SG-MFAENROLLMENT-001"}


def test_fixture_rows_reach_the_control_assessment(tmp_path: Path) -> None:
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    rows = [
        {"id": index, "user": user, "mfa": mfa, "checked_at": NOW.isoformat()}
        for index, (user, mfa) in enumerate((("alice", True), ("bob", False), ("carol", None)))
    ]
    (fixtures / "accounts.json").write_text(json.dumps(rows))
    lake = tmp_path / "lake"
    _enable(lake, CREDENTIALS)
    run_connector_sync(lake, connector_id=CONNECTOR, fixture_dir=fixtures)
    assert _verdicts(lake) == {"alice": "pass", "bob": "fail"}


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch):
    """A disposable database on the server named by TEST_POSTGRES_URL, with a least-privilege reader."""
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("requires TEST_POSTGRES_URL")
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1"}:
        pytest.skip("live reader tests connect without TLS, so they need a loopback server")
    name, password = "grc_reader_" + uuid.uuid4().hex, uuid.uuid4().hex
    base = {"host": parsed.host, "port": parsed.port or 5432, "user": parsed.username, "password": parsed.password}
    with psycopg.connect(**base, dbname=parsed.database, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        admin.execute(f"CREATE ROLE \"{name}\" LOGIN PASSWORD '{password}'")
        admin.execute(f"ALTER ROLE \"{name}\" SET timezone = 'America/New_York'")
    owner = psycopg.connect(**base, dbname=name, autocommit=True)
    owner.execute(
        'CREATE SCHEMA hr; CREATE TABLE hr.accounts (id uuid PRIMARY KEY, "user" text, mfa boolean,'
        " checked_at timestamptz, seen_local timestamp, address inet, score numeric, detail jsonb)"
    )
    owner.execute(f'GRANT USAGE ON SCHEMA hr TO "{name}"; GRANT SELECT ON hr.accounts TO "{name}"')
    monkeypatch.setenv("APP_DB_PASSWORD", password)
    credentials = {
        "host": "127.0.0.1",
        "port": str(base["port"]),
        "database": name,
        "user": name,
        "credential_ref": "APP_DB_PASSWORD",
        "sslmode": "disable",
    }
    try:
        yield owner, credentials
    finally:
        owner.close()
        with psycopg.connect(**base, dbname=parsed.database, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
            admin.execute(f'DROP ROLE "{name}"')


def _insert(owner: Any, user: str, mfa: bool | None, *, minutes_ago: int = 5, score: str = "1.5") -> None:
    moment = NOW - timedelta(minutes=minutes_ago)
    owner.execute(
        "INSERT INTO hr.accounts VALUES (%s, %s, %s, %s, %s, '192.0.2.7', %s, '{\"team\": \"it\"}')",
        (uuid.uuid4(), user, mfa, moment, moment.replace(tzinfo=None), score),
    )


def _read(credentials: dict[str, Any], spec: dict[str, Any], **kwargs: Any) -> list[dict[str, Any]]:
    client = pg.client_from_config(credentials, kwargs.pop("options", {}))
    return client.fetch_mapping_rows(resolve_mapping_ref(spec), since=kwargs.get("since"), limit=100)


def test_live_sync_evaluates_rows_and_reads_only_what_is_new(database: Any, tmp_path: Path) -> None:
    owner, credentials = database
    for user, mfa, age in (("alice", True, 180), ("carol", None, 180), ("bob", False, 5)):
        _insert(owner, user, mfa, minutes_ago=age)
    lake = tmp_path / "lake"
    _enable(lake, credentials)
    probe = run_probe(lake, connector_id=CONNECTOR)
    assert (probe["result"], probe["metadata"]["probe_mode"]) == ("ok", "live")
    assert run_connector_sync(lake, connector_id=CONNECTOR).evidence_count == 3
    assert _verdicts(lake) == {"alice": "pass", "bob": "fail"}
    _insert(owner, "dave", True, minutes_ago=1)
    assert run_connector_sync(lake, connector_id=CONNECTOR).evidence_count == 2
    assert _verdicts(lake) == {"alice": "pass", "bob": "fail", "dave": "pass"}


def test_live_values_are_json_safe_and_times_do_not_depend_on_the_session(database: Any) -> None:
    owner, credentials = database
    _insert(owner, "alice", True, score="NaN")
    attributes = {key: {"column": key} for key in ("address", "score", "detail")}
    spec = _spec(attributes=attributes)
    spec["fields"]["observed_at"] = {"column": "seen_local"}
    [row] = _read(credentials, spec, since=(NOW - timedelta(minutes=10)).isoformat())
    json.dumps(row, allow_nan=False)
    assert (row["user"], row["address"], row["score"], row["detail"]) == ("alice", "192.0.2.7", None, {"team": "it"})
    spec["source"]["lookback_minutes"] = 0
    assert _read(credentials, spec, since=(NOW - timedelta(minutes=1)).isoformat()) == []


def test_live_connection_ignores_ambient_libpq_variables(database: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    owner, credentials = database
    _insert(owner, "alice", True)
    with monkeypatch.context() as ambient:
        for name, value in (("PGHOSTADDR", "192.0.2.9"), ("PGSSLMODE", "verify-full"), ("PGOPTIONS", "-c bogus=1")):
            ambient.setenv(name, value)
        rows = _read(credentials, _spec())
    assert len(rows) == 1


def test_live_session_cannot_write(database: Any) -> None:
    owner, credentials = database
    owner.execute(f'GRANT ALL ON hr.accounts TO "{credentials["user"]}"')
    client = pg.client_from_config(credentials, {})
    with client.session() as connection, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        connection.execute("DELETE FROM hr.accounts")


def test_live_row_security_fails_instead_of_hiding_rows(database: Any, tmp_path: Path) -> None:
    owner, credentials = database
    _insert(owner, "alice", True)
    _insert(owner, "bob", False)
    owner.execute("ALTER TABLE hr.accounts ENABLE ROW LEVEL SECURITY")
    owner.execute("CREATE POLICY passing_only ON hr.accounts FOR SELECT USING (mfa)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _read(credentials, _spec())
    _enable(tmp_path / "lake", credentials)
    assert run_probe(tmp_path / "lake", connector_id=CONNECTOR)["result"] == "error"


def test_live_statement_timeout_stops_a_long_query(database: Any) -> None:
    owner, credentials = database
    owner.execute("CREATE VIEW hr.slow AS SELECT a.* FROM hr.accounts a, pg_sleep(10)")
    owner.execute(f'GRANT SELECT ON hr.slow TO "{credentials["user"]}"')
    _insert(owner, "alice", True)
    with pytest.raises(psycopg.errors.QueryCanceled):
        _read(credentials, _spec("hr.slow"), options={"statement_timeout_seconds": 1})


def test_live_table_over_the_limit_is_read_to_the_end(database: Any, tmp_path: Path) -> None:
    owner, credentials = database
    for index in range(12):
        # Three rows share each time, so page boundaries fall inside a tie.
        _insert(owner, f"user{index:02}", index != 11, minutes_ago=600 - index // 3)
    owner.execute("UPDATE hr.accounts SET checked_at = checked_at + interval '123.456 milliseconds'")
    lake = tmp_path / "lake"
    _enable(lake, credentials, max_rows_per_sync=5)
    syncs = 0
    while run_connector_sync(lake, connector_id=CONNECTOR).coverage_gaps:
        assert "pass" not in _verdicts(lake).values()
        syncs += 1
        assert syncs < 10
    assert syncs >= 2
    assert _verdicts(lake) == {f"user{i:02}": "fail" if i == 11 else "pass" for i in range(12)}


def test_live_undated_row_keeps_a_table_over_the_limit_partial(database: Any, tmp_path: Path) -> None:
    owner, credentials = database
    for index in range(4):
        _insert(owner, f"user{index}", True, minutes_ago=600 - index)
    _insert(owner, "undated", True)
    owner.execute("""UPDATE hr.accounts SET checked_at = NULL WHERE "user" = 'undated'""")
    lake = tmp_path / "lake"
    _enable(lake, credentials, max_rows_per_sync=2)
    for _ in range(8):
        assert run_connector_sync(lake, connector_id=CONNECTOR).coverage_gaps
        assert "pass" not in _verdicts(lake).values()
