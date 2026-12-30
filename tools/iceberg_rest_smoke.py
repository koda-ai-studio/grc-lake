"""Synthetic Polaris REST + independent DuckDB snapshot compatibility check.

Runs one disposable loopback-only Polaris container with a local FILE warehouse.
Test credentials are generated in memory, never printed or written to reports,
then destroyed with the container. This is not a cloud storage/deployment test.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import duckdb
import pyarrow as pa
import requests
from pyiceberg.exceptions import ForbiddenError

from security_lakehouse import connector_runner
from security_lakehouse.connector_state import append_config_event
from security_lakehouse.connectors_iceberg import IcebergCatalogReader
from security_lakehouse.iceberg_export import publish_iceberg, rest_catalog
from security_lakehouse.io import read_json, read_jsonl, write_jsonl
from security_lakehouse.pipeline import run_pipeline

POLARIS_IMAGE = "apache/polaris:1.7.0@sha256:3495f67f38cca33892a045f7dd3f46eb52387f0fd52d4145538a772fd8aedad7"
ROOT = Path(__file__).resolve().parents[1]

READER = "iceberg-parquet-lake"
READER_SECRET = "GRC_LAKE_POLARIS_SMOKE_SECRET"


def write_customer_tables(catalog):
    """One table already in OCSF and one custom table, each larger than one sync reads."""
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=6)
    template = json.loads((ROOT / "tests/fixtures/ocsf/ocsf_identity_events.json").read_text())[0]
    sign_ins = []
    for index in range(8):
        row = json.loads(json.dumps(template))
        row["metadata"]["uid"] = f"sign-in-{index}"
        row["user"]["uid"] = f"person-{index}"
        row["is_mfa"] = index != 6
        row["time_dt"] = start + timedelta(minutes=30 * index)
        sign_ins.append(row)
    accounts = [
        {"login": f"account-{index}", "mfa": index != 7, "checked": start + timedelta(minutes=index // 2)}
        for index in range(8)
    ]
    catalog.create_namespace("customer")
    for name, rows in (("sign_ins", sign_ins), ("accounts", accounts)):
        data = pa.Table.from_pylist(rows)
        # Write data before the catalog's first commit: directories the container
        # creates belong to its user, and this process could not write into them.
        with catalog.create_table_transaction(("customer", name), schema=data.schema) as transaction:
            transaction.append(data)


def read_customer_tables(root, catalog_uri, client_id):
    """Sync both tables through the connector as a read-only client, over several syncs."""

    def connect():
        return rest_catalog(
            catalog_uri,
            warehouse="tenant_a",
            client_id=client_id,
            client_secret_ref=READER_SECRET,
            allow_http_localhost=True,
        )

    catalogs = []

    def build_reader(*_args, **_kwargs):
        catalogs.append(connect())
        return IcebergCatalogReader(catalogs[-1])

    accounts = {
        "spec_version": 1,
        "name": "accounts",
        "source": {"table": "customer.accounts"},
        "fields": {
            "id": {"column": "login"},
            "observed_at": {"column": "checked"},
            "asset_id": {"column": "login"},
            "asset_type": {"const": "identity_account"},
            "event_type": {"const": "identity.mfa_enrollment"},
            "status": {"const": "not_evaluated"},
        },
        "rules": [
            {
                "name": name,
                "when": [{"column": "mfa", "op": "eq", "value": value}],
                "status": status,
                "safeguard_ids": ["SG-MFAENROLLMENT-001"],
            }
            for name, value, status in (("enrolled", True, "pass"), ("missing", False, "open"))
        ],
    }
    lake = root / "reader-lake"
    append_config_event(
        lake,
        connector_id=READER,
        state="enabled",
        actor="smoke",
        credentials={"catalog_type": "glue", "region": "us-east-1"},
        options={
            "mappings": [
                {"preset": "ocsf/authentication", "name": "sign_ins", "source": {"table": "customer.sign_ins"}},
                accounts,
            ],
            "max_rows_per_sync": 3,
        },
    )
    original = connector_runner.build_reader
    connector_runner.build_reader = build_reader
    try:
        syncs = 1
        while connector_runner.run_connector_sync(lake, connector_id=READER).coverage_gaps:
            rows = read_jsonl(lake / "raw/connector_events.jsonl")
            unfinished = {row["attributes"]["mapping"] for row in rows if row["attributes"].get("collection_gap")}
            assert unfinished
            assert not any(row["status"] == "pass" and row["attributes"]["mapping"] in unfinished for row in rows)
            syncs += 1
            assert syncs < 12
    finally:
        connector_runner.build_reader = original
    rows = read_jsonl(lake / "raw/connector_events.jsonl")
    assert len(rows) == 16
    results = read_json(lake / "gold/ccf_assessment.json")["asset_results"]
    enrolled = {row["asset_id"]: row["status"] for row in results if row["safeguard_id"] == "SG-MFAENROLLMENT-001"}
    assert enrolled == {f"account-{index}": "fail" if index == 7 else "pass" for index in range(8)}
    sign_ins = {
        row["attributes"]["source_id"][0]: row["status"] for row in rows if row["attributes"]["mapping"] == "sign_ins"
    }
    assert sign_ins == {f"sign-in-{index}": "open" if index == 6 else "pass" for index in range(8)}

    reader = catalogs[-1]
    reader._session.auth.auth_manager._token = "expired"
    assert reader.load_table(("customer", "accounts")).scan().to_arrow().num_rows == 8
    try:
        reader.load_table(("customer", "accounts")).append(pa.table({"login": ["intruder"]}))
    except ForbiddenError:
        pass
    else:
        raise RuntimeError("the read-only client could write")
    return syncs


def run():
    name = "trustops-iceberg-" + uuid4().hex[:12]
    bootstrap = secrets.token_urlsafe(32)
    environment = {**os.environ, "POLARIS_BOOTSTRAP_CREDENTIALS": f"POLARIS,root,{bootstrap}"}
    session = requests.Session()
    session.trust_env = False
    report = {"kind": "synthetic-local-polaris-proof", "polaris_image": POLARIS_IMAGE, "cloud_storage_tested": False}

    def docker(*args):
        result = subprocess.run(["docker", *args], env=environment, capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise RuntimeError("local Polaris container operation failed")
        return result.stdout.strip()

    with tempfile.TemporaryDirectory(prefix="trustops-polaris-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        root.chmod(0o755)
        warehouse = root / "warehouse"
        warehouse.mkdir(mode=0o777)
        warehouse.chmod(0o777)  # Synthetic shared FILE warehouse for the container UID.
        previous_umask = os.umask(0o002)
        try:
            docker(
                "run",
                "-d",
                "--name",
                name,
                # Both processes write the synthetic FILE warehouse. Preserve
                # the image's named user (required by Hadoop) and share the
                # runner's group; the temporary umask makes directories writable.
                "--group-add",
                str(os.getgid()),
                "-p",
                "127.0.0.1::8181",
                "-p",
                "127.0.0.1::8182",
                "-v",
                f"{warehouse}:{warehouse}",
                "-e",
                "POLARIS_BOOTSTRAP_CREDENTIALS",
                "-e",
                "polaris.realm-context.realms=POLARIS",
                "-e",
                "quarkus.otel.sdk.disabled=true",
                "-e",
                'polaris.features."ALLOW_INSECURE_STORAGE_TYPES"=true',
                "-e",
                'polaris.features."SUPPORTED_CATALOG_STORAGE_TYPES"=["FILE"]',
                "-e",
                "polaris.readiness.ignore-severe-issues=true",
                POLARIS_IMAGE,
            )
            port = docker("port", name, "8181/tcp").rsplit(":", 1)[1]
            health_port = docker("port", name, "8182/tcp").rsplit(":", 1)[1]
            base = f"http://127.0.0.1:{port}"
            for _ in range(120):
                try:
                    if session.get(f"http://127.0.0.1:{health_port}/q/health", timeout=2).status_code == 200:
                        break
                except requests.RequestException:
                    # Connection refusal is expected while Polaris starts.
                    pass
                time.sleep(0.5)
            else:
                raise RuntimeError("local Polaris health check timed out")

            def token(client_id, client_secret):
                response = session.post(
                    base + "/api/catalog/v1/oauth/tokens",
                    data={
                        "grant_type": "client_credentials",
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "scope": "PRINCIPAL_ROLE:ALL",
                    },
                    timeout=15,
                )
                if response.status_code != 200:
                    raise RuntimeError("test token issuance failed")
                return response.json()["access_token"]

            admin_token = token("root", bootstrap)

            def management(method, path, payload):
                response = session.request(
                    method,
                    base + "/api/management/v1" + path,
                    headers={"Authorization": "Bearer " + admin_token},
                    json=payload,
                    timeout=15,
                )
                if response.status_code not in (200, 201, 204):
                    raise RuntimeError(f"test catalog setup failed: {method} {path} ({response.status_code})")
                return response.json() if response.content else {}

            for suffix in ("a", "b"):
                location = warehouse / suffix
                location.mkdir()
                management(
                    "POST",
                    "/catalogs",
                    {
                        "catalog": {
                            "name": "tenant_" + suffix,
                            "type": "INTERNAL",
                            "readOnly": False,
                            "properties": {"default-base-location": location.as_uri()},
                            "storageConfigInfo": {"storageType": "FILE", "allowedLocations": [location.as_uri()]},
                        }
                    },
                )
            credentials = management("POST", "/principals", {"principal": {"name": "writer_a", "properties": {}}})[
                "credentials"
            ]
            management("POST", "/principal-roles", {"principalRole": {"name": "writer_a_role", "properties": {}}})
            management(
                "POST",
                "/catalogs/tenant_a/catalog-roles",
                {"catalogRole": {"name": "writer_a_catalog", "properties": {}}},
            )
            management("PUT", "/principals/writer_a/principal-roles", {"principalRole": {"name": "writer_a_role"}})
            management(
                "PUT",
                "/principal-roles/writer_a_role/catalog-roles/tenant_a",
                {"catalogRole": {"name": "writer_a_catalog"}},
            )
            management(
                "PUT",
                "/catalogs/tenant_a/catalog-roles/writer_a_catalog/grants",
                {"type": "catalog", "privilege": "CATALOG_MANAGE_CONTENT"},
            )
            # Token values live only in this process. The adapter receives the
            # environment-variable name, never a token in argv or a config file.
            token_name = "GRC_LAKE_POLARIS_SMOKE_TOKEN"
            os.environ[token_name] = token(credentials["clientId"], credentials["clientSecret"])
            catalog = rest_catalog(
                base + "/api/catalog", warehouse="tenant_a", token_env=token_name, allow_http_localhost=True
            )
            write_customer_tables(catalog)
            reader = management("POST", "/principals", {"principal": {"name": "reader_a", "properties": {}}})[
                "credentials"
            ]
            management("POST", "/principal-roles", {"principalRole": {"name": "reader_a_role", "properties": {}}})
            management(
                "POST",
                "/catalogs/tenant_a/catalog-roles",
                {"catalogRole": {"name": "reader_a_catalog", "properties": {}}},
            )
            management("PUT", "/principals/reader_a/principal-roles", {"principalRole": {"name": "reader_a_role"}})
            management(
                "PUT",
                "/principal-roles/reader_a_role/catalog-roles/tenant_a",
                {"catalogRole": {"name": "reader_a_catalog"}},
            )
            management(
                "PUT",
                "/catalogs/tenant_a/catalog-roles/reader_a_catalog/grants",
                {"type": "namespace", "namespace": ["customer"], "privilege": "TABLE_READ_DATA"},
            )
            os.environ[READER_SECRET] = reader["clientSecret"]
            report["customer_table_syncs"] = read_customer_tables(root, base + "/api/catalog", reader["clientId"])
            report["customer_tables_read"] = True
            report["expired_token_renewed"] = True
            report["read_only_client_cannot_write"] = True
            catalog.create_namespace("evidence_scope", properties={"trustops.tenant_id": "acme-prod"})
            lake = root / "lake"
            raw_rows = read_jsonl(ROOT / "data/raw/security_events.jsonl")
            raw_rows[0]["connector_id"] = "interop-fixture"
            raw = root / "raw.jsonl"
            write_jsonl(raw, raw_rows)
            run_pipeline(raw, lake, tenant_id="acme-prod")
            expected = [
                {"connector_id": None, "source_event_id": None, **row}
                for row in read_jsonl(lake / "silver/normalized_events.jsonl")
            ]
            first = publish_iceberg(lake, catalog, namespace="evidence_scope", tenant_id="acme-prod")
            retry = publish_iceberg(lake, catalog, namespace="evidence_scope", tenant_id="acme-prod")
            assert retry["snapshot_id"] == first["snapshot_id"] and retry["already_published"]
            table = catalog.load_table(("evidence_scope", "evidence"))
            with duckdb.connect() as db:
                db.execute("INSTALL iceberg")
                db.execute("LOAD iceberg")
                cursor = db.execute("SELECT * FROM iceberg_scan(?) ORDER BY event_id", [table.metadata_location])
                fields = [field[0] for field in cursor.description]
                actual = [dict(zip(fields, row, strict=True)) for row in cursor.fetchall()]
                assert actual == sorted(expected, key=lambda row: row["event_id"])
                from pyiceberg.types import StringType

                with table.update_schema() as update:
                    update.add_column("review_note", StringType(), required=False)
                changed = root / "changed.jsonl"
                write_jsonl(changed, read_jsonl(ROOT / "data/raw/security_events.jsonl")[:1])
                run_pipeline(changed, lake, tenant_id="acme-prod")
                second = publish_iceberg(lake, catalog, namespace="evidence_scope", tenant_id="acme-prod")
                table = catalog.load_table(("evidence_scope", "evidence"))
                assert db.execute("SELECT count(*) FROM iceberg_scan(?)", [table.metadata_location]).fetchone() == (1,)
                assert db.execute(
                    "SELECT count(*) FROM iceberg_scan(?, snapshot_from_id=?)",
                    [table.metadata_location, first["snapshot_id"]],
                ).fetchone() == (10,)
                assert db.execute("SELECT review_note FROM iceberg_scan(?)", [table.metadata_location]).fetchone() == (
                    None,
                )
                report["duckdb_version"] = duckdb.__version__
            try:
                denied = rest_catalog(
                    base + "/api/catalog", warehouse="tenant_b", token_env=token_name, allow_http_localhost=True
                )
                denied.list_namespaces()
            except ForbiddenError:
                report["catalog_permission_denial"] = True
            except Exception:  # noqa: BLE001 - any non-REST denial fails the smoke
                # Only a real REST denial is acceptable, not a local scope check.
                raise RuntimeError("unexpected cross-catalog denial type") from None
            else:
                raise RuntimeError("writer unexpectedly accessed the other catalog")
            report.update(
                {
                    "row_parity": True,
                    "retry_same_snapshot": True,
                    "historical_read": True,
                    "optional_schema_evolution": True,
                    "initial_rows": 10,
                    "current_rows": 1,
                    "first_snapshot_id": first["snapshot_id"],
                    "second_snapshot_id": second["snapshot_id"],
                    "passed": True,
                }
            )
            return report
        finally:
            os.umask(previous_umask)
            os.environ.pop("GRC_LAKE_POLARIS_SMOKE_TOKEN", None)
            os.environ.pop(READER_SECRET, None)
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
            session.close()


if __name__ == "__main__":
    try:
        print(json.dumps(run(), indent=2, sort_keys=True))
    except Exception as error:  # noqa: BLE001 - redacts provider errors before exit
        # Do not emit arbitrary HTTP/provider errors, request bodies, or tokens.
        causes = []
        cause = error
        while cause is not None and len(causes) < 5:
            causes.append(type(cause).__name__)
            cause = cause.__cause__ or cause.__context__
        print(json.dumps({"passed": False, "error_types": causes}))
        raise SystemExit(1) from None
