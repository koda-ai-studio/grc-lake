"""Both SDKs reject gateway pages and broken API envelopes as failed reads."""

import asyncio

import httpx
import pytest

from security_lakehouse.api_contract import envelope, error_envelope
from security_lakehouse.sdk import AsyncGrcLakeClient, GrcLakeClient, GrcLakeError


def request(response, asynchronous):
    transport = httpx.MockTransport(lambda _: response)
    if asynchronous:

        async def run():
            async with AsyncGrcLakeClient("https://example.test", transport=transport) as client:
                return await client.get_posture()

        return asyncio.run(run())
    with GrcLakeClient("https://example.test", transport=transport) as client:
        return client.get_posture()


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "body",
    [
        b"<html>private-marker sign in</html>",
        b"",
        b"null",
        b"[]",
        b"{}",
        b'{"data": {}, "meta": {}, "errors": []}',
        b'{"data": {}, "meta": {"api_version": "v2"}, "errors": []}',
        b'{"data": {}, "meta": {"api_version": "v1"}, "errors": "private-marker"}',
        b'{"data": {}, "meta": {"api_version": "v1"}, "errors": [{"code":"failed","detail":"private-marker"}]}',
    ],
)
def test_success_status_cannot_hide_an_invalid_response(asynchronous, body):
    with pytest.raises(GrcLakeError) as caught:
        request(httpx.Response(200, content=body), asynchronous)
    assert caught.value.status_code == 200
    assert caught.value.errors[0]["code"] == "invalid_response"
    assert "private-marker" not in str(caught.value)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("errors", ["private-marker", ["private-marker"], [{"detail": []}], {"code": "x"}])
def test_malformed_error_payload_is_a_typed_sanitized_error(asynchronous, errors):
    with pytest.raises(GrcLakeError) as caught:
        request(httpx.Response(502, json={"errors": errors}), asynchronous)
    assert caught.value.status_code == 502
    assert "private-marker" not in str(caught.value)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("data", [None, [], {}, {"score": 0}])
def test_valid_empty_and_populated_envelopes_are_preserved(asynchronous, data):
    assert request(httpx.Response(200, json=envelope("posture", data)), asynchronous) == data


@pytest.mark.parametrize("asynchronous", [False, True])
def test_valid_api_error_preserves_status_and_error_code(asynchronous):
    with pytest.raises(GrcLakeError) as caught:
        request(httpx.Response(403, json=error_envelope("forbidden", "not authorized")), asynchronous)
    assert caught.value.status_code == 403
    assert caught.value.errors == [{"code": "forbidden", "detail": "not authorized"}]
