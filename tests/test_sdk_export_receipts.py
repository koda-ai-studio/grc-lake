"""Sync and async integrations can verify bounded export completeness."""

import asyncio

import httpx
import pytest

from security_lakehouse.sdk import AsyncGrcLakeClient, GrcLakeClient

HEADERS = {
    "X-Export-Schema-Version": "grc-lake.findings.v1",
    "X-Export-Limit": "2",
    "X-Export-Total-Count": "3",
    "X-Export-Truncated": "true",
}


def call_sdk(async_mode, method, headers, **kwargs):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, text='{"finding_id":"example"}\n', headers=headers)

    transport = httpx.MockTransport(handler)
    if async_mode:

        async def run():
            async with AsyncGrcLakeClient("https://example.test", transport=transport) as client:
                return await getattr(client, method)(**kwargs)

        result = asyncio.run(run())
    else:
        with GrcLakeClient("https://example.test", transport=transport) as client:
            result = getattr(client, method)(**kwargs)
    assert len(requests) == 1
    return result


@pytest.mark.parametrize("async_mode", [False, True])
def test_sdk_export_receipt_exposes_truncation(async_mode):
    result = call_sdk(async_mode, "export_findings_result", HEADERS, limit=2)
    assert result.text == '{"finding_id":"example"}\n'
    assert result.schema_version == "grc-lake.findings.v1"
    assert (result.limit, result.total_count, result.truncated) == (2, 3, True)


@pytest.mark.parametrize("async_mode", [False, True])
@pytest.mark.parametrize(
    "headers", [HEADERS, {}, {**HEADERS, "X-Export-Truncated": "false"}, {**HEADERS, "X-Export-Limit": "-1"}]
)
def test_sdk_require_complete_rejects_missing_invalid_or_truncated_receipts(async_mode, headers):
    with pytest.raises(ValueError, match="export"):
        call_sdk(async_mode, "export_findings", headers, require_complete=True)


@pytest.mark.parametrize("async_mode", [False, True])
def test_sdk_require_complete_accepts_complete_receipt(async_mode):
    headers = {**HEADERS, "X-Export-Total-Count": "1", "X-Export-Truncated": "false"}
    assert call_sdk(async_mode, "export_findings", headers, require_complete=True).endswith("\n")


@pytest.mark.parametrize("async_mode", [False, True])
def test_sdk_text_export_keeps_older_server_compatibility(async_mode):
    assert call_sdk(async_mode, "export_findings", {}).endswith("\n")


def test_sdk_receipt_matches_real_export_headers(tmp_path):
    from test_api_v1 import _spin

    server = _spin(tmp_path)
    try:
        host, port = server.server_address
        with GrcLakeClient(f"http://{host}:{port}") as client:
            result = client.export_findings_result(limit=5, require_complete=True)
        assert result.total_count == 1
        assert result.limit == 5
        assert result.truncated is False
        assert "SOC2-CC6.1:evt-001" in result.text
    finally:
        server.shutdown()
        server.server_close()
