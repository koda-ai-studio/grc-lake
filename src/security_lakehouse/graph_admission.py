"""Per-process admission and cooperative cancellation for investigation graph builds.

A graph build reads the tenant's whole evidence generation into memory, so an
unbounded number of concurrent builds can exhaust a replica. Reads beyond the
limit wait briefly in a bounded line, then are rejected. A running build
checks its token between phases and inside per-row loops; an aborted build
raises, so no partial graph is ever returned.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

DEFAULT_CONCURRENCY = 4
DEFAULT_TIMEOUT_SECONDS = 60.0
MAX_CONCURRENCY = 64
DEFAULT_QUEUE_SECONDS = 10.0
MAX_QUEUE_SECONDS = 60.0
QUEUE_PER_SLOT = 8


class GraphBuildAborted(RuntimeError):
    """A build stopped at a checkpoint; ``reason`` is ``deadline`` or ``disconnected``."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"graph build aborted: {reason}")
        self.reason = reason


class BuildToken:
    """Cancellation signal and optional deadline shared with one build thread."""

    def __init__(self, timeout_seconds: float | None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._cancelled = threading.Event()
        self._deadline = None if timeout_seconds is None else clock() + timeout_seconds

    def cancel(self) -> None:
        self._cancelled.set()

    def check(self) -> None:
        if self._cancelled.is_set():
            raise GraphBuildAborted("disconnected")
        if self._deadline is not None and self._clock() >= self._deadline:
            raise GraphBuildAborted("deadline")


@dataclass(eq=False)
class _Waiter:
    tenant_id: str
    loop: asyncio.AbstractEventLoop
    granted: asyncio.Event
    admitted: bool = False


class GraphBuildSlots:
    """Atomic process and authenticated-tenant limits with a bounded, first-come line.

    A freed slot goes straight to the first waiter whose tenant may use it, so
    waiting never raises the number of graphs in memory. A waiter holds no thread.
    """

    def __init__(self, capacity: int, tenant_capacity: int | None = None) -> None:
        if not 1 <= capacity <= MAX_CONCURRENCY:
            raise ValueError(f"graph build concurrency must be between 1 and {MAX_CONCURRENCY}")
        self.capacity = capacity
        self.tenant_capacity = max(1, capacity // 2) if tenant_capacity is None else tenant_capacity
        if not 1 <= self.tenant_capacity <= capacity:
            raise ValueError("graph tenant concurrency must be between 1 and process concurrency")
        self.queue = QUEUE_PER_SLOT * capacity
        self.tenant_queue = QUEUE_PER_SLOT * self.tenant_capacity
        self._waiters: list[_Waiter] = []
        self._active_by_tenant: dict[str, int] = {}
        self._lock = threading.Lock()
        self._active = 0

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    @property
    def waiting(self) -> int:
        with self._lock:
            return len(self._waiters)

    def try_acquire(self, tenant_id: str) -> str | None:
        """Return an atomic rejection code, or None after acquiring one slot."""
        if not tenant_id:
            raise ValueError("graph admission requires an authenticated tenant")
        with self._lock:
            return self._admit(tenant_id)

    def _admit(self, tenant_id: str) -> str | None:
        if self._active >= self.capacity:
            return "graph_build_capacity"
        tenant_active = self._active_by_tenant.get(tenant_id, 0)
        if tenant_active >= self.tenant_capacity:
            return "graph_tenant_capacity"
        self._active += 1
        self._active_by_tenant[tenant_id] = tenant_active + 1
        return None

    async def acquire(self, tenant_id: str, wait_seconds: float) -> str | None:
        """Like :meth:`try_acquire`, but wait up to ``wait_seconds`` for a slot.

        A cancelled caller holds neither a place in line nor a slot.
        """
        if not tenant_id:
            raise ValueError("graph admission requires an authenticated tenant")
        with self._lock:
            rejection = self._admit(tenant_id)
            if rejection is None or wait_seconds <= 0:
                return rejection
            tenant_waiting = sum(waiter.tenant_id == tenant_id for waiter in self._waiters)
            if len(self._waiters) >= self.queue or tenant_waiting >= self.tenant_queue:
                return rejection
            waiter = _Waiter(tenant_id, asyncio.get_running_loop(), asyncio.Event())
            self._waiters.append(waiter)
        try:
            async with asyncio.timeout(wait_seconds):
                await waiter.granted.wait()
        except TimeoutError:
            with self._lock:
                if waiter.admitted:
                    return None
                self._waiters.remove(waiter)
            return rejection
        except asyncio.CancelledError:
            with self._lock:
                if not waiter.admitted:
                    self._waiters.remove(waiter)
            if waiter.admitted:
                self.release(tenant_id)
            raise
        return None

    def _hand_over(self) -> None:
        for waiter in list(self._waiters):
            if self._active >= self.capacity:
                return
            if waiter.loop.is_closed():
                self._waiters.remove(waiter)
            elif self._admit(waiter.tenant_id) is None:
                self._waiters.remove(waiter)
                waiter.admitted = True
                waiter.loop.call_soon_threadsafe(waiter.granted.set)

    def release(self, tenant_id: str) -> None:
        with self._lock:
            tenant_active = self._active_by_tenant.get(tenant_id, 0)
            if not tenant_active:
                raise RuntimeError("graph build slot released more times than acquired for tenant")
            self._active -= 1
            if tenant_active == 1:
                del self._active_by_tenant[tenant_id]
            else:
                self._active_by_tenant[tenant_id] = tenant_active - 1
            self._hand_over()


def graph_tenant_capacity(env: Mapping[str, str], capacity: int) -> int:
    """Default to half the process slots (rounded down, minimum one)."""
    raw = env.get("GRC_LAKE_GRAPH_TENANT_CONCURRENCY", "").strip()
    limit = int(raw) if raw else max(1, capacity // 2)
    if not 1 <= limit <= capacity:
        raise ValueError("GRC_LAKE_GRAPH_TENANT_CONCURRENCY must be between 1 and process concurrency")
    return limit


def graph_queue_seconds(env: Mapping[str, str]) -> float:
    """Longest wait for a slot; ``0`` rejects at once."""
    raw = env.get("GRC_LAKE_GRAPH_QUEUE_SECONDS", "").strip() or str(DEFAULT_QUEUE_SECONDS)
    seconds = float(raw)
    if not 0 <= seconds <= MAX_QUEUE_SECONDS:
        raise ValueError(f"GRC_LAKE_GRAPH_QUEUE_SECONDS must be between 0 and {MAX_QUEUE_SECONDS:g}")
    return seconds


def graph_build_settings(env: Mapping[str, str]) -> tuple[int, float | None]:
    """Return ``(concurrency, timeout_seconds)``; a timeout of ``0`` disables the deadline."""
    raw_capacity = env.get("GRC_LAKE_GRAPH_BUILD_CONCURRENCY", "").strip() or str(DEFAULT_CONCURRENCY)
    capacity = int(raw_capacity)
    if not 1 <= capacity <= MAX_CONCURRENCY:
        raise ValueError(f"GRC_LAKE_GRAPH_BUILD_CONCURRENCY must be between 1 and {MAX_CONCURRENCY}")
    raw_timeout = env.get("GRC_LAKE_GRAPH_BUILD_TIMEOUT_SECONDS", "").strip() or str(DEFAULT_TIMEOUT_SECONDS)
    timeout = float(raw_timeout)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("GRC_LAKE_GRAPH_BUILD_TIMEOUT_SECONDS must be a finite number >= 0")
    return capacity, (timeout or None)
