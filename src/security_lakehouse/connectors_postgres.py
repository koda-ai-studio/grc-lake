"""PostgreSQL evidence reader (preview).

Reads existing PostgreSQL tables and views through lake mappings, with one
parameterized SELECT per mapping (only validated, quoted identifiers reach the
SQL text). Least privilege is a dedicated login role with ``CONNECT`` on the
database, ``USAGE`` on the schema, and ``SELECT`` on the mapped tables or views.

Each read opens its own connection and a read-only transaction with a statement
timeout and a UTC session, so ``timestamp`` columns without a zone are read as
UTC whatever the role's default is. ``row_security`` is off: PostgreSQL then
raises an error when a policy would hide rows, instead of returning a partial
result that looks complete.

The connection verifies the server certificate and host name against the
operating system's CA bundle, or against the CA file named by ``ca_file_ref``. TLS can be turned
off only for a loopback server outside hosted mode. Every libpq setting that
could redirect or weaken the connection is passed explicitly, so ``PG*``
environment variables do not apply. In hosted mode the host must resolve to
public addresses and the connection is pinned to them, unless the operator lists
it in ``GRC_LAKE_POSTGRES_PRIVATE_HOSTS``.

Requires the ``server`` extra (``psycopg``).
"""

from __future__ import annotations

import ipaddress
import re
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from security_lakehouse import netguard
from security_lakehouse.connector_errors import ConnectorConfigError
from security_lakehouse.execution_mode import in_server_mode
from security_lakehouse.lake_mapping import (
    MappingSpec,
    compile_select,
    json_safe_row,
    probe_mappings,
    read_fixture_rows,
    resolve_mappings,
)
from security_lakehouse.runtime_environment import runtime_env
from security_lakehouse.secret_refs import resolve_secret_ref

CONNECTOR_ID = "postgres-evidence-db"
SOURCE = "postgres"
PRIVATE_HOSTS_ENV = "GRC_LAKE_POSTGRES_PRIVATE_HOSTS"
DEFAULT_PORT = 5432
DEFAULT_SCHEMA = "public"
DEFAULT_STATEMENT_TIMEOUT_SECONDS = 300
MAX_STATEMENT_TIMEOUT_SECONDS = 3600
CONNECT_TIMEOUT_SECONDS = 10

_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
_DATABASE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.$-]{0,62}")
_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.$@-]{0,127}")
_SCHEMA = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")


_CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem")


def system_ca_file() -> str:
    """The operating system's CA bundle.

    libpq's own ``sslrootcert=system`` is not used: the OpenSSL bundled with
    psycopg looks for its trust store in a build directory under ``/tmp``, which
    is normally missing and which any local user could create.
    """
    for candidate in (ssl.get_default_verify_paths().cafile, *_CA_BUNDLES):
        if candidate and Path(candidate).is_file():
            return candidate
    raise ConnectorConfigError("no system CA bundle was found; set ca_file_ref to a variable that holds a CA file path")


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if "%" in host:  # an IPv6 zone can hold a comma, which libpq reads as a second host
        return None
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _is_loopback(host: str) -> bool:
    address = _ip(host)
    return host.lower() == "localhost" if address is None else address.is_loopback


def _bounded_int(value: Any, default: int, maximum: int, label: str) -> int:
    message = f"{label} must be a whole number between 1 and {maximum}"
    try:
        number = default if value in (None, "") else int(str(value))
    except ValueError as exc:
        raise ValueError(message) from exc
    if not 1 <= number <= maximum:
        raise ValueError(message)
    return number


class PostgresClient:
    """Read-only PostgreSQL client."""

    def __init__(
        self,
        host: str,
        *,
        database: str,
        user: str,
        password: str,
        port: int = DEFAULT_PORT,
        schema: str = DEFAULT_SCHEMA,
        sslmode: str = "verify-full",
        ca_file: str | None = None,
        statement_timeout_seconds: int = DEFAULT_STATEMENT_TIMEOUT_SECONDS,
        private_hosts: frozenset[str] = frozenset(),
    ) -> None:
        if not (_HOST.fullmatch(host) or _ip(host)):
            raise ValueError("postgres-evidence-db host must be one host name or IP address")
        if not _DATABASE.fullmatch(database):
            raise ValueError("postgres-evidence-db database must be a plain database name")
        if not _USER.fullmatch(user):
            raise ValueError("postgres-evidence-db user must be a plain role name")
        if not _SCHEMA.fullmatch(schema):
            raise ValueError("postgres-evidence-db schema must contain only letters, digits, and underscores")
        if sslmode not in {"verify-full", "disable"}:
            raise ValueError("postgres-evidence-db sslmode must be verify-full, or disable for a local server")
        if sslmode == "disable" and (in_server_mode() or not _is_loopback(host)):
            raise ValueError("sslmode disable is allowed only for a loopback server outside hosted mode")
        self.host = host
        self.schema = schema
        self.statement_timeout_seconds = statement_timeout_seconds
        self.private_hosts = private_hosts
        self._params: dict[str, Any] = {
            "port": port,
            "dbname": database,
            "user": user,
            "password": password,
            "sslmode": sslmode,
            "sslrootcert": ca_file or ("" if sslmode == "disable" else system_ca_file()),
            "sslcertmode": "disable",
            "gssencmode": "disable",
            "options": "",
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "keepalives_idle": 30,
            "application_name": "grc-lake-reader",
        }

    def _target(self) -> dict[str, str]:
        if not in_server_mode():
            # An empty hostaddr keeps PGHOSTADDR from redirecting the connection.
            return {"host": self.host, "hostaddr": ""}
        if self.host.lower() in self.private_hosts:
            infos = netguard.socket.getaddrinfo(self.host, None, proto=netguard.socket.IPPROTO_TCP)
            addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
        else:
            addresses = netguard.assert_resolved_ip_is_public(self.host, label="postgres host")
        return {"host": ",".join([self.host] * len(addresses)), "hostaddr": ",".join(addresses)}

    @contextmanager
    def session(self) -> Iterator[Any]:
        """One connection in a read-only transaction, closed on exit."""
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - optional extra
            raise RuntimeError("postgres-evidence-db live reads need the 'server' extra (psycopg)") from exc
        params: dict[str, Any] = {**self._params, **self._target()}
        with psycopg.connect(**params, row_factory=dict_row, prepare_threshold=None) as conn:
            conn.read_only = True
            conn.execute(
                "SELECT set_config('row_security', 'off', true), set_config('TimeZone', 'UTC', true),"
                " set_config('statement_timeout', %s, true)",
                (f"{self.statement_timeout_seconds}s",),
            )
            yield conn

    def fetch_mapping_rows(self, spec: MappingSpec, *, since: str | None, limit: int) -> list[dict[str, Any]]:
        query = compile_select(spec, "postgres", since=since, limit=limit, default_namespace=(self.schema,))
        with self.session() as conn:
            return [json_safe_row(row) for row in conn.execute(query.sql, query.params).fetchall()]


class PostgresFixtureClient:
    """Offline reader: ``<table>.json``/``.jsonl`` rows from a fixture directory."""

    def __init__(self, fixture_dir: str | Path) -> None:
        self.fixture = Path(fixture_dir)

    def fetch_mapping_rows(self, spec: MappingSpec, *, since: str | None, limit: int) -> list[dict[str, Any]]:
        return read_fixture_rows(self.fixture, spec, since=since, limit=limit)


def client_from_config(
    credentials: dict[str, Any], options: dict[str, Any], *, env: dict[str, str] | None = None
) -> PostgresClient:
    env = runtime_env(env)

    def text(field: str, default: str = "") -> str:
        return str(credentials.get(field) or default).strip()

    password = resolve_secret_ref(text("credential_ref"), env, field="credential_ref")
    if not password:
        raise ValueError("postgres-evidence-db credential_ref must name a variable that holds the role's password")
    ca_file = None
    if text("ca_file_ref"):
        ca_file = resolve_secret_ref(text("ca_file_ref"), env, field="ca_file_ref", file_first=False)
        if not ca_file:
            raise ValueError("postgres-evidence-db ca_file_ref must name a variable that holds a CA file path")
    # Operator policy comes from the process, never from the connector's own settings.
    private_hosts = str(runtime_env().get(PRIVATE_HOSTS_ENV) or "")
    return PostgresClient(
        text("host"),
        port=_bounded_int(credentials.get("port"), DEFAULT_PORT, 65535, "postgres-evidence-db port"),
        database=text("database"),
        user=text("user"),
        password=password,
        schema=text("schema", DEFAULT_SCHEMA),
        sslmode=text("sslmode", "verify-full"),
        ca_file=ca_file,
        statement_timeout_seconds=_bounded_int(
            options.get("statement_timeout_seconds"),
            DEFAULT_STATEMENT_TIMEOUT_SECONDS,
            MAX_STATEMENT_TIMEOUT_SECONDS,
            "options.statement_timeout_seconds",
        ),
        private_hosts=frozenset(item.strip().lower() for item in private_hosts.split(",") if item.strip()),
    )


def probe_postgres_access(
    *, credentials: dict[str, Any], options: dict[str, Any], env: dict[str, str] | None = None
) -> dict[str, Any]:
    """Read at most one row per mapped table to prove the configured scope."""
    specs = resolve_mappings(options)
    if not specs:
        raise ValueError("postgres-evidence-db needs options.mapping or options.mappings")
    return probe_mappings(client_from_config(credentials, options, env=env), specs)
