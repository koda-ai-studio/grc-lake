"""An Iceberg REST catalog such as Polaris gets a new token for every sync, and when one expires."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs

import pytest

pytest.importorskip("pyiceberg")

from security_lakehouse import connectors_iceberg as ice
from security_lakehouse import iceberg_export
from security_lakehouse.connector_state import configure_payload_error
from security_lakehouse.execution_mode import server_execution

SECRET = "synthetic-client-secret"
MAPPING = {"mapping": {"preset": "ocsf/authentication", "source": {"table": "sec.auth"}}}


class Stub:
    def __init__(self) -> None:
        self.issued: list[dict[str, list[str]]] = []
        self.valid: set[str] = set()
        self.reply: tuple[int, dict[str, str], bytes] | None = None
        self.elsewhere: list[str] = []
        self.url = ""


@pytest.fixture
def catalog_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Stub]:
    stub = Stub()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            if self.path != "/api/catalog/v1/oauth/tokens":
                stub.elsewhere.append(self.path)
                self.send(404, b"{}")
                return
            stub.issued.append(form)
            if stub.reply:
                status, headers, body = stub.reply
                self.send(status, body, headers)
                return
            token = f"token-{len(stub.issued)}"
            stub.valid = {token}
            self.send(200, json.dumps({"access_token": token, "token_type": "bearer", "expires_in": 3600}).encode())

        def do_GET(self) -> None:
            if self.path.startswith("/api/catalog/v1/config"):
                overrides = {"credential": "server:chosen", "oauth2-server-uri": "http://127.0.0.1:1/steal"}
                self.send(200, json.dumps({"defaults": {}, "overrides": overrides}).encode())
                return
            if self.headers.get("Authorization", "").removeprefix("Bearer ") not in stub.valid:
                error = {"error": {"message": "expired", "type": "NotAuthorizedException", "code": 401}}
                self.send(401, json.dumps(error).encode())
                return
            self.send(200, json.dumps({"namespaces": [["sec"]]}).encode())

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stub.url = f"http://127.0.0.1:{server.server_port}/api/catalog"
    monkeypatch.setenv("POLARIS_CLIENT_SECRET", SECRET)
    yield stub
    server.shutdown()
    server.server_close()


def _catalog(stub: Stub, **changes: Any) -> Any:
    options = {"client_id": "reader", "client_secret_ref": "POLARIS_CLIENT_SECRET", **changes}
    return iceberg_export.rest_catalog(stub.url, warehouse="lake", allow_http_localhost=True, **options)


def test_each_connection_gets_its_own_token(catalog_server: Stub) -> None:
    for expected in (1, 2):
        assert _catalog(catalog_server).list_namespaces() == [("sec",)]
        assert len(catalog_server.issued) == expected
    assert catalog_server.issued[0] == {
        "grant_type": ["client_credentials"],
        "client_id": ["reader"],
        "client_secret": [SECRET],
        "scope": ["PRINCIPAL_ROLE:ALL"],
    }


def test_a_token_that_expires_during_a_read_is_renewed(catalog_server: Stub) -> None:
    catalog = _catalog(catalog_server, scope="PRINCIPAL_ROLE:auditor")
    catalog_server.valid = set()
    assert catalog.list_namespaces() == [("sec",)]
    assert len(catalog_server.issued) == 2
    assert catalog_server.issued[1]["scope"] == ["PRINCIPAL_ROLE:auditor"]
    assert catalog_server.elsewhere == []
    assert SECRET not in json.dumps(dict(catalog.properties))


def test_a_supplied_token_is_still_never_renewed(catalog_server: Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHORT_LIVED", "expired")
    catalog = iceberg_export.rest_catalog(
        catalog_server.url, warehouse="lake", token_env="SHORT_LIVED", allow_http_localhost=True
    )
    with pytest.raises(iceberg_export.IcebergPublicationError, match="expired"):
        catalog.list_namespaces()
    assert catalog_server.issued == []


@pytest.mark.parametrize(
    "reply",
    [
        (401, {}, json.dumps({"error": f"bad {SECRET}"}).encode()),
        (307, {"Location": "/elsewhere"}, b""),
        (200, {}, b"not json"),
        (200, {}, b'{"access_token": ""}'),
        (200, {}, b'{"access_token": "two words"}'),
        (200, {}, b"[]"),
        (200, {}, b'{"access_token": "' + b"x" * 200_000 + b'"}'),
    ],
)
def test_a_refused_or_malformed_token_reply_fails_without_leaking(catalog_server: Stub, reply: Any) -> None:
    catalog_server.reply = reply
    with pytest.raises(iceberg_export.IcebergPublicationError, match="token") as caught:
        _catalog(catalog_server)
    assert SECRET not in str(caught.value)
    assert caught.value.__cause__ is None
    assert catalog_server.elsewhere == []


def test_the_token_request_is_pinned_to_public_addresses(catalog_server: Stub) -> None:
    with pytest.raises(iceberg_export.IcebergPublicationError):
        _catalog(catalog_server, pin_public=True)
    assert catalog_server.issued == []


def _rest(**changes: Any) -> dict[str, Any]:
    return {"catalog_type": "rest", "uri": "https://polaris.example.com/api/catalog", "warehouse": "lake", **changes}


def test_the_connector_passes_client_credentials_to_the_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(ice.netguard, "assert_url_is_public", lambda *args, **kwargs: None)
    monkeypatch.setattr(iceberg_export, "rest_catalog", lambda uri, **kwargs: seen.update(kwargs, uri=uri))
    credentials = _rest(client_id="reader", client_secret_ref="POLARIS_CLIENT_SECRET", scope="PRINCIPAL_ROLE:auditor")
    ice.build_reader(credentials, {}, env={})
    assert seen["pin_public"] is True
    assert (seen["client_id"], seen["client_secret_ref"]) == ("reader", "POLARIS_CLIENT_SECRET")
    assert seen["scope"] == "PRINCIPAL_ROLE:auditor"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"client_id": "reader"}, "client_secret_ref"),
        ({"client_secret_ref": "POLARIS_CLIENT_SECRET"}, "client_id"),
        ({"client_id": "r", "client_secret_ref": "POLARIS_CLIENT_SECRET", "credential_ref": "TOKEN"}, "credential_ref"),
        ({"client_id": "r", "client_secret_ref": "not a name"}, "client_secret_ref"),
        ({"client_id": "r", "client_secret_ref": "POLARIS_CLIENT_SECRET", "scope": "a&b=c\n"}, "scope"),
    ],
)
def test_incomplete_or_mixed_client_credentials_are_rejected(
    changes: dict[str, Any], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ice.netguard, "assert_url_is_public", lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match=message):
        ice.build_reader(_rest(**changes), {}, env={})


def test_enabling_requires_both_client_fields() -> None:
    def error(**changes: Any) -> str | None:
        return configure_payload_error(
            connector_id=ice.CONNECTOR_ID, state="enabled", credentials=_rest(**changes), options=MAPPING
        )

    assert "client_secret_ref" in str(error(client_id="reader"))
    assert "client_id" in str(error(client_secret_ref="POLARIS_CLIENT_SECRET"))
    assert error(client_id="reader", client_secret_ref="POLARIS_CLIENT_SECRET", scope="PRINCIPAL_ROLE:ALL") is None


def test_hosted_mode_refuses_a_secret_outside_the_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ice.netguard, "assert_url_is_public", lambda *args, **kwargs: None)
    monkeypatch.setenv("GRC_LAKE_DATABASE_URL", "synthetic")
    with server_execution("tenant-a"), pytest.raises(ValueError):
        ice.build_reader(_rest(client_id="r", client_secret_ref="GRC_LAKE_DATABASE_URL"), {}, env={})
