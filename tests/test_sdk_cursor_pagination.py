"""Cursor-aware SDK reads preserve metadata and fail on incomplete traversal."""

import asyncio

import httpx
import pytest

from security_lakehouse.sdk import AsyncGrcLakeClient, GrcLakeClient, GrcLakeError


def page(rows, cursor, *, count=3):
    return {
        "data": rows,
        "meta": {"api_version": "v1", "count": count, "returned": len(rows), "next_cursor": cursor},
        "errors": [],
    }


def invoke(handler, asynchronous, operation, **kwargs):
    transport = httpx.MockTransport(handler)
    if asynchronous:

        async def run():
            async with AsyncGrcLakeClient("https://example.test", api_key="synthetic", transport=transport) as client:
                if operation == "page":
                    return await client.get_collection_page("violations", **kwargs)
                return [row async for row in client.iter_collection("violations", **kwargs)]

        return asyncio.run(run())
    with GrcLakeClient("https://example.test", api_key="synthetic", transport=transport) as client:
        if operation == "page":
            return client.get_collection_page("violations", **kwargs)
        return list(client.iter_collection("violations", **kwargs))


@pytest.mark.parametrize("asynchronous", [False, True])
def test_page_preserves_receipt_and_cursor(asynchronous):
    result = invoke(lambda _: httpx.Response(200, json=page([{"id": 1}], "opaque")), asynchronous, "page")
    assert result.data == [{"id": 1}]
    assert result.meta["count"] == 3
    assert result.next_cursor == "opaque"


@pytest.mark.parametrize("asynchronous", [False, True])
def test_iteration_preserves_query_and_auth_without_following_cursor_urls(asynchronous):
    requests = []
    cursor = "https://foreign.example/private?cursor=a&b=c"

    def handler(request):
        requests.append(request)
        assert request.url.host == "example.test"
        assert request.url.path == "/api/v1/violations"
        assert request.headers["authorization"] == "Bearer synthetic"
        assert request.url.params["limit"] == "2"
        assert request.url.params["sort"] == "-severity"
        assert request.url.params["owner"] == "team"
        if len(requests) == 1:
            assert "cursor" not in request.url.params
            return httpx.Response(200, json=page([{"id": 1}, {"id": 2}], cursor))
        assert request.url.params["cursor"] == cursor
        return httpx.Response(200, json=page([{"id": 3}], None))

    assert invoke(handler, asynchronous, "iterate", limit=2, sort="-severity", filter={"owner": "team"}) == [
        {"id": 1},
        {"id": 2},
        {"id": 3},
    ]
    assert len(requests) == 2


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "mode", ["repeat", "budget", "missing", "bad_rows", "bad_returned", "bad_cursor", "http_error"]
)
def test_incomplete_or_invalid_traversal_raises(asynchronous, mode):
    requests = []

    def handler(request):
        requests.append(request)
        body = page([{"id": len(requests)}], "private-marker")
        if mode == "missing":
            del body["meta"]["next_cursor"]
        if mode == "bad_rows":
            body["data"] = ["private-marker"]
        if mode == "bad_returned":
            body["meta"]["returned"] = 2
        if mode == "bad_cursor":
            body["meta"]["next_cursor"] = 0
        if mode == "http_error" and len(requests) > 1:
            return httpx.Response(429, json={"errors": [{"code": "rate_limited", "detail": "retry later"}]})
        return httpx.Response(200, json=body)

    with pytest.raises(GrcLakeError) as caught:
        invoke(handler, asynchronous, "iterate", max_pages=1 if mode == "budget" else 3)
    assert "private-marker" not in str(caught.value)
    assert len(requests) <= 2


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("kwargs", [{"max_pages": 0}, {"max_pages": True}, {"limit": 0}, {"filter": {"cursor": "x"}}])
def test_invalid_bounds_fail_before_request(asynchronous, kwargs):
    with pytest.raises(ValueError):
        invoke(lambda _: pytest.fail("unexpected request"), asynchronous, "iterate", **kwargs)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_empty_final_page_is_valid(asynchronous):
    assert invoke(lambda _: httpx.Response(200, json=page([], None, count=0)), asynchronous, "iterate") == []


@pytest.mark.parametrize("asynchronous", [False, True])
def test_real_collection_contract_can_resume_and_complete(tmp_path, asynchronous):
    from security_lakehouse import api_v1
    from test_cursor_pagination import _seed_lake

    _seed_lake(tmp_path)

    def handler(request):
        params = {key: request.url.params.get_list(key) for key in request.url.params}
        status, body = api_v1.handle_get(request.url.path, params, tmp_path)
        return httpx.Response(status, json=body)

    transport = httpx.MockTransport(handler)
    if asynchronous:

        async def run():
            async with AsyncGrcLakeClient("https://example.test", transport=transport) as client:
                first = await client.get_collection_page("controls", limit=10, sort="risk_score")
                rest = [
                    row
                    async for row in client.iter_collection(
                        "controls", limit=10, sort="risk_score", cursor=first.next_cursor
                    )
                ]
                return first, rest

        first, rest = asyncio.run(run())
    else:
        with GrcLakeClient("https://example.test", transport=transport) as client:
            first = client.get_collection_page("controls", limit=10, sort="risk_score")
            rest = list(client.iter_collection("controls", limit=10, sort="risk_score", cursor=first.next_cursor))
    assert first.meta["count"] == 25
    assert len(first.data) == 10
    assert len(rest) == 15
    assert [row["control_id"] for row in [*first.data, *rest]] == [f"CTRL-{i:03d}" for i in range(25)]


@pytest.mark.parametrize("resource", ["controls", "control-tests", "evidence", "assets", "violations"])
def test_supported_collection_paths(resource):
    def handler(request):
        assert request.url.path == "/api/v1/" + resource
        return httpx.Response(200, json=page([], None, count=0))

    with GrcLakeClient("https://example.test", transport=httpx.MockTransport(handler)) as client:
        assert client.get_collection_page(resource).data == []


def test_arbitrary_resource_is_rejected_before_request():
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected request"))
    with (
        GrcLakeClient("https://example.test", transport=transport) as client,
        pytest.raises(ValueError, match="unsupported"),
    ):
        client.get_collection_page("https://foreign.example/private")


def test_public_package_exports_page_type():
    from grc_lake.sdk import CollectionPage
    from security_lakehouse.sdk import CollectionPage as LegacyPage

    assert CollectionPage is LegacyPage


@pytest.mark.parametrize("asynchronous", [False, True])
def test_stopping_iteration_does_not_prefetch(asynchronous):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=page([{"id": 1}], "next"))

    transport = httpx.MockTransport(handler)
    if asynchronous:

        async def run():
            async with AsyncGrcLakeClient("https://example.test", transport=transport) as client:
                rows = client.iter_collection("violations")
                assert requests == []
                assert await anext(rows) == {"id": 1}
                await rows.aclose()

        asyncio.run(run())
    else:
        with GrcLakeClient("https://example.test", transport=transport) as client:
            rows = client.iter_collection("violations")
            assert requests == []
            assert next(rows) == {"id": 1}
            rows.close()
    assert len(requests) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("operation", ["page", "iterate"])
@pytest.mark.parametrize(
    "mode", ["early_end", "empty_more", "extra_cursor", "short_page", "wrong_start", "bool_offset", "oversized"]
)
def test_inconsistent_page_cannot_signal_completion(asynchronous, operation, mode):
    body = page([{"id": 1}], None)
    if mode == "empty_more":
        body = page([], "cursor")
    if mode == "extra_cursor":
        body = page([{"id": 1}], "cursor", count=1)
    if mode == "short_page":
        body = page([{"id": 1}], "cursor")
        body["meta"].update(offset=0, limit=2)
    if mode == "wrong_start":
        body["meta"]["offset"] = 2
    if mode == "bool_offset":
        body = page([], None, count=0)
        body["meta"]["offset"] = False
    if mode == "oversized":
        body = page([{}, {}, {}], None)
    with pytest.raises(GrcLakeError, match="invalid_response"):
        invoke(lambda _: httpx.Response(200, json=body), asynchronous, operation, limit=2)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("offset", [None, 0, 2])
def test_iterator_rejects_skipped_or_truncated_followup(asynchronous, offset):
    first = page([{"id": 1}], "next")
    last = page([{"id": 3}], None)
    if offset is not None:
        last["meta"]["offset"] = offset
    pages = iter([first, last])
    with pytest.raises(GrcLakeError):
        invoke(lambda _: httpx.Response(200, json=next(pages)), asynchronous, "iterate", limit=1)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("operation", ["page", "iterate"])
def test_resume_requires_position_to_verify_remaining_rows(asynchronous, operation):
    with pytest.raises(GrcLakeError, match="invalid_response"):
        invoke(lambda _: httpx.Response(200, json=page([{}], None)), asynchronous, operation, cursor="opaque")
