"""MCP finding exports disclose row bounds and reject incomplete strict output."""

import io
from email.message import Message

import pytest

pytest.importorskip("mcp")

from security_lakehouse import finding_exports, mcp_server, netguard
from test_mcp_server import _seeded_server, call_tool

HEADERS = {
    "X-Export-Schema-Version": "grc-lake.findings.v1",
    "X-Export-Limit": "1",
    "X-Export-Total-Count": "2",
    "X-Export-Truncated": "true",
}


@pytest.fixture
def local_export(tmp_path, monkeypatch):
    monkeypatch.setenv("GRC_LAKE_MCP_MODE", "local")

    def prepare(*args, **kwargs):
        return finding_exports.FindingExport(
            iter(['{"finding_id":"example"}\n']), "application/x-ndjson", "f.jsonl", 1, 2, True
        )

    monkeypatch.setattr(finding_exports, "prepare_export", prepare)
    return _seeded_server(tmp_path)


def test_local_mcp_returns_export_receipt(local_export):
    result = call_tool(local_export, "export_findings_result", limit=1)
    assert result["schema_version"] == "grc-lake.findings.v1"
    assert (result["limit"], result["total_count"], result["truncated"]) == (1, 2, True)
    assert result["text"].endswith("\n")


@pytest.mark.parametrize("tool", ["export_findings", "export_findings_result"])
def test_local_mcp_strict_export_rejects_truncation(local_export, tool):
    with pytest.raises(Exception, match="truncated"):
        call_tool(local_export, tool, limit=1, require_complete=True)


@pytest.mark.parametrize("headers", [HEADERS, {}, {**HEADERS, "X-Export-Truncated": "false"}])
def test_remote_mcp_strict_export_rejects_unverified_completeness(tmp_path, monkeypatch, headers):
    monkeypatch.setenv("GRC_LAKE_MCP_MODE", "remote")
    monkeypatch.setenv("GRC_LAKE_API_URL", "https://example.test")
    monkeypatch.setenv("GRC_LAKE_API_KEY", "synthetic-token")
    monkeypatch.setattr(netguard, "assert_url_is_public", lambda *a, **kw: "example.test")
    requests = []

    def open_request(request, **kwargs):
        requests.append(request)
        response = io.BytesIO(b'{"finding_id":"example"}\n')
        response.headers = Message()
        for key, value in headers.items():
            response.headers[key] = value
        return response

    monkeypatch.setattr(mcp_server, "_open_api_request", open_request)
    with pytest.raises(Exception, match="export"):
        call_tool(_seeded_server(tmp_path), "export_findings", require_complete=True)
    assert len(requests) == 1


@pytest.mark.parametrize("tool", ["export_findings", "export_findings_result"])
def test_strict_export_rejects_mcp_byte_truncation(tmp_path, monkeypatch, tool):
    monkeypatch.setenv("GRC_LAKE_MCP_MODE", "local")
    monkeypatch.setattr(
        finding_exports,
        "prepare_export",
        lambda *a, **kw: finding_exports.FindingExport(
            iter(["x" * 300_000]),
            "application/x-ndjson",
            "f.jsonl",
            1,
            1,
            False,
        ),
    )
    with pytest.raises(Exception, match="MCP output"):
        call_tool(_seeded_server(tmp_path), tool, require_complete=True)


@pytest.mark.parametrize("tool", ["export_findings", "export_findings_result"])
def test_local_complete_export_keeps_existing_wire_text(tmp_path, monkeypatch, tool):
    monkeypatch.setenv("GRC_LAKE_MCP_MODE", "local")
    result = call_tool(_seeded_server(tmp_path), tool, limit=5, require_complete=True)
    if tool == "export_findings_result":
        assert (result["total_count"], result["truncated"]) == (1, False)
        result = result["text"]
    assert "SOC2-CC6.1:evt-001" in result


def test_remote_complete_receipt_preserves_auth_and_uses_one_request(tmp_path, monkeypatch):
    monkeypatch.setenv("GRC_LAKE_MCP_MODE", "remote")
    monkeypatch.setenv("GRC_LAKE_API_URL", "https://example.test")
    monkeypatch.setenv("GRC_LAKE_API_KEY", "synthetic-token")
    monkeypatch.setattr(netguard, "assert_url_is_public", lambda *a, **kw: "example.test")
    requests = []

    def open_request(request, **kwargs):
        requests.append(request)
        response = io.BytesIO(b'{"finding_id":"example"}\n')
        response.headers = Message()
        for key, value in {
            **HEADERS,
            "X-Export-Limit": "5",
            "X-Export-Total-Count": "1",
            "X-Export-Truncated": "false",
        }.items():
            response.headers[key] = value
        return response

    monkeypatch.setattr(mcp_server, "_open_api_request", open_request)
    result = call_tool(_seeded_server(tmp_path), "export_findings_result", limit=5, require_complete=True)
    assert (result["limit"], result["total_count"], result["truncated"]) == (5, 1, False)
    assert len(requests) == 1
    assert requests[0].get_header("Authorization") == "Bearer synthetic-token"
    assert requests[0].get_header("Accept") == "application/x-ndjson"
    assert "require_complete" not in requests[0].full_url
    assert "synthetic-token" not in str(result)
