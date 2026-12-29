"""Graph reads beyond the concurrency limit wait briefly for a slot instead of failing."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("sqlalchemy")
pytest.importorskip("alembic")

from security_lakehouse import investigation_graph as graph_module
from security_lakehouse.graph_admission import GraphBuildSlots, graph_queue_seconds
from test_graph_build_admission import URL, _bearer, _env


def _error(response: Any) -> str:
    return str(response.json()["errors"][0]["code"])


def test_queue_setting_defaults_and_validation() -> None:
    assert graph_queue_seconds({}) == 10.0
    assert graph_queue_seconds({"GRC_LAKE_GRAPH_QUEUE_SECONDS": "0"}) == 0.0
    for bad in ("-1", "nan", "inf", "x", "61"):
        with pytest.raises(ValueError):
            graph_queue_seconds({"GRC_LAKE_GRAPH_QUEUE_SECONDS": bad})


def test_simultaneous_readers_all_succeed_within_the_same_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, client, token = _env(tmp_path, monkeypatch, GRC_LAKE_GRAPH_QUEUE_SECONDS="60")
    real = graph_module.investigation_graph
    lock = threading.Lock()
    running = peak = 0

    def tracked(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        try:
            time.sleep(0.05)
            return real(*args, **kwargs)
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(graph_module, "investigation_graph", tracked)
    with client, ThreadPoolExecutor(max_workers=12) as pool:
        responses = list(pool.map(lambda _: client.get(URL, headers=_bearer(token)), range(12)))

    assert [r.status_code for r in responses] == [200] * 12
    assert len({r.json()["data"]["version"] for r in responses}) == 1
    assert peak == app.state.graph_build_slots.tenant_capacity == 2
    assert app.state.graph_build_slots.active == app.state.graph_build_slots.waiting == 0


def test_a_reader_that_waits_too_long_is_told_to_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, client, token = _env(
        tmp_path, monkeypatch, GRC_LAKE_GRAPH_BUILD_CONCURRENCY="1", GRC_LAKE_GRAPH_QUEUE_SECONDS="0.2"
    )
    started, release = threading.Event(), threading.Event()

    def builder(lake: Path, **kwargs: Any) -> dict[str, Any]:
        started.set()
        assert release.wait(10)
        return {"nodes": [], "edges": []}

    monkeypatch.setattr(graph_module, "investigation_graph", builder)
    with client, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.get, URL, headers=_bearer(token))
        try:
            assert started.wait(10)
            begun = time.monotonic()
            busy = client.get(URL, headers=_bearer(token))
            assert time.monotonic() - begun >= 0.2
            assert (busy.status_code, _error(busy)) == (503, "graph_build_capacity")
            assert busy.headers["Retry-After"] == "1"
        finally:
            release.set()
        assert first.result(10).status_code == 200
    assert app.state.graph_build_slots.active == app.state.graph_build_slots.waiting == 0


def test_waiting_readers_hold_no_database_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, client, token = _env(tmp_path, monkeypatch, GRC_LAKE_GRAPH_BUILD_CONCURRENCY="1")
    started, release = threading.Event(), threading.Event()

    def builder(lake: Path, **kwargs: Any) -> dict[str, Any]:
        started.set()
        assert release.wait(10)
        return {"nodes": [], "edges": []}

    monkeypatch.setattr(graph_module, "investigation_graph", builder)
    slots, pool_state = app.state.graph_build_slots, app.state.sessionmaker.kw["bind"].pool
    with client, ThreadPoolExecutor(max_workers=6) as pool:
        first = pool.submit(client.get, URL, headers=_bearer(token))
        try:
            assert started.wait(10)
            queued = [pool.submit(client.get, URL, headers=_bearer(token)) for _ in range(5)]
            deadline = time.monotonic() + 5
            while (slots.waiting < 5 or pool_state.checkedout() > 1) and time.monotonic() < deadline:
                time.sleep(0.01)
            assert slots.waiting == 5
            assert pool_state.checkedout() <= 1
        finally:
            release.set()
        assert [r.result(10).status_code for r in (first, *queued)] == [200] * 6


def test_the_queue_is_bounded_and_leaves_room_for_other_tenants() -> None:
    async def scenario() -> None:
        slots = GraphBuildSlots(2, 1)
        assert await slots.acquire("a", 5) is None
        waiting = [asyncio.create_task(slots.acquire("a", 5)) for _ in range(slots.tenant_queue)]
        await asyncio.sleep(0)
        assert slots.waiting == slots.tenant_queue
        assert await slots.acquire("a", 5) == "graph_tenant_capacity"
        assert await slots.acquire("b", 5) is None
        slots.release("b")
        for task in waiting:
            slots.release("a")
            assert await task is None
        slots.release("a")
        assert slots.active == slots.waiting == 0

    asyncio.run(asyncio.wait_for(scenario(), 10))


def test_slots_pass_in_arrival_order_to_a_tenant_that_may_use_them() -> None:
    async def scenario() -> list[str]:
        slots = GraphBuildSlots(2, 1)
        assert await slots.acquire("a", 5) is None and await slots.acquire("b", 5) is None
        order: list[str] = []

        async def reader(name: str, tenant: str) -> None:
            assert await slots.acquire(tenant, 5) is None
            order.append(name)

        tasks = []
        for name, tenant in (("a1", "a"), ("b1", "b"), ("a2", "a")):
            tasks.append(asyncio.create_task(reader(name, tenant)))
            await asyncio.sleep(0)
        slots.release("b")
        await tasks[1]
        slots.release("a")
        await tasks[0]
        slots.release("a")
        await tasks[2]
        slots.release("a")
        slots.release("b")
        assert slots.active == slots.waiting == 0
        return order

    assert asyncio.run(asyncio.wait_for(scenario(), 10)) == ["b1", "a1", "a2"]


@pytest.mark.parametrize("granted_first", [False, True])
def test_a_cancelled_reader_never_keeps_a_place_or_a_slot(granted_first: bool) -> None:
    async def scenario() -> None:
        slots = GraphBuildSlots(1)
        assert await slots.acquire("a", 5) is None
        waiter = asyncio.create_task(slots.acquire("a", 5))
        await asyncio.sleep(0)
        if granted_first:
            slots.release("a")
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        if not granted_first:
            slots.release("a")
        assert slots.active == slots.waiting == 0

    asyncio.run(asyncio.wait_for(scenario(), 10))


def test_leaving_the_page_gives_up_the_place_in_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _client, token = _env(tmp_path, monkeypatch, GRC_LAKE_GRAPH_BUILD_CONCURRENCY="1")
    slots = app.state.graph_build_slots
    assert slots.try_acquire("someone-else") is None
    monkeypatch.setattr(graph_module, "investigation_graph", lambda *a, **k: pytest.fail("a gone reader was served"))
    sent: list[dict[str, Any]] = []

    async def drive() -> None:
        delivered = False

        async def receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": b"", "more_body": False}
            while not slots.waiting:
                await asyncio.sleep(0.01)
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": URL,
            "raw_path": URL.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver"), (b"authorization", f"Bearer {token}".encode())],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
            "state": {},
        }
        await asyncio.wait_for(app(scope, receive, send), 5)

    asyncio.run(drive())
    assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 503
    assert slots.waiting == 0 and slots.active == 1


def test_a_request_cancelled_as_its_slot_arrives_returns_the_slot() -> None:
    from security_lakehouse.server_routes.routers.vendor_risk import _admit

    async def scenario(ticks: int) -> None:
        slots = GraphBuildSlots(1)
        assert slots.try_acquire("a") is None
        gone = asyncio.create_task(asyncio.sleep(60))
        request = asyncio.create_task(_admit(slots, "a", 5, gone))
        while not slots.waiting:
            await asyncio.sleep(0)
        slots.release("a")
        for _ in range(ticks):
            await asyncio.sleep(0)
        request.cancel()
        outcome = (await asyncio.gather(request, return_exceptions=True))[0]
        if outcome is None:
            slots.release("a")
        gone.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert slots.active == slots.waiting == 0, ticks

    for ticks in range(6):
        asyncio.run(asyncio.wait_for(scenario(ticks), 10))
