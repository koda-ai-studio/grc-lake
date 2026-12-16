"""Typed Python client over the ``/api/v1`` surface (BR-5).

Agents and scripts should reach GRC Lake through the *same* contract a human
console uses -- the versioned ``/api/v1`` envelope ``{data, meta, errors}``.
This module ships :class:`GrcLakeClient`, a thin synchronous wrapper around
``httpx.Client`` that:

- attaches the ``Authorization: Bearer <api_key>`` header,
- parses the v1 envelope and returns the unwrapped ``data``,
- raises a typed :class:`GrcLakeError` carrying the envelope ``errors`` on any
  non-2xx response.

The client lives behind the optional ``sdk`` extra::

    pip install 'grc-lake[sdk]'

``httpx`` is imported lazily inside the client so ``import
security_lakehouse.sdk`` never hard-requires it -- only constructing a
:class:`GrcLakeClient` does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from security_lakehouse.jsontypes import JsonObject

if TYPE_CHECKING:  # pragma: no cover - typing only
    import httpx


class GrcLakeError(RuntimeError):
    """Raised when the API returns a non-2xx response.

    The structured v1 ``errors`` list (each entry a ``{"code", "detail"}``
    mapping) is preserved on :attr:`errors`, and the HTTP status on
    :attr:`status_code`, so callers can branch on machine-readable codes rather
    than scraping the message string.
    """

    def __init__(self, status_code: int, errors: list[JsonObject]) -> None:
        self.status_code = status_code
        self.errors = errors
        if errors:
            summary = "; ".join(f"{err.get('code', 'error')}: {err.get('detail', '')}".strip(": ") for err in errors)
        else:
            summary = "request failed"
        super().__init__(f"HTTP {status_code}: {summary}")


def _params(
    *,
    limit: int | None = None,
    offset: int | None = None,
    sort: str | None = None,
    filter: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build a query-param dict from the shared collection controls.

    ``filter`` maps ``field -> value`` (mirroring the ``?field=value`` contract
    in :mod:`security_lakehouse.api_v1`); ``extra`` carries resource-specific
    query knobs (e.g. ``status``/``severity``/``owner``). ``None`` values are
    dropped so they never reach the wire.
    """
    params: dict[str, Any] = {}
    if limit is not None:
        params["limit"] = limit
    if offset is not None:
        params["offset"] = offset
    if sort is not None:
        params["sort"] = sort
    if filter:
        for key, value in filter.items():
            if value is not None:
                params[key] = value
    for key, value in extra.items():
        if value is not None:
            params[key] = value
    return params


_EXPORT_MEDIA_TYPES = {"csv": "text/csv", "jsonl": "application/x-ndjson"}


@dataclass(frozen=True)
class FindingExportResult:
    """Portable export text and the server's row-bound receipt, not compliance proof."""

    text: str
    schema_version: str
    limit: int
    total_count: int
    truncated: bool


def _finding_export_result(response: httpx.Response, *, require_complete: bool = False) -> FindingExportResult:
    if not response.is_success:
        _parse_envelope(response)
    from security_lakehouse.finding_exports import parse_export_receipt

    return FindingExportResult(
        text=response.text, **parse_export_receipt(response.headers, require_complete=require_complete)
    )


def _validated_envelope(response: httpx.Response) -> JsonObject:
    """Validate status and return the full v1 envelope.

    Shared by the sync and async clients: both unwrap the same
    ``{data, meta, errors}`` envelope and raise the same
    :class:`GrcLakeError` on any non-2xx response, so the parsing contract
    lives in exactly one place.
    """
    invalid = GrcLakeError(
        response.status_code,
        [{"code": "invalid_response", "detail": "Expected a valid GRC Lake v1 API response"}],
    )
    try:
        body = response.json()
    except ValueError:
        raise invalid from None
    if not isinstance(body, dict):
        raise invalid
    errors = body.get("errors")
    if not isinstance(errors, list) or any(
        not isinstance(error, dict)
        or not isinstance(error.get("code"), str)
        or not isinstance(error.get("detail"), str)
        for error in errors
    ):
        raise invalid
    if not response.is_success:
        raise GrcLakeError(response.status_code, errors)
    meta = body.get("meta")
    if "data" not in body or not isinstance(meta, dict) or meta.get("api_version") != "v1" or errors:
        raise invalid
    return body


def _parse_envelope(response: httpx.Response) -> Any:
    return _validated_envelope(response)["data"]


@dataclass(frozen=True)
class CollectionPage:
    """One collection page and its server metadata; not a snapshot guarantee."""

    data: list[JsonObject]
    meta: JsonObject
    next_cursor: str | None


def _collection_query(
    resource: str, limit: int, cursor: str | None, sort: str | None, filter: dict[str, Any] | None
) -> dict[str, Any]:
    if resource not in {"controls", "control-tests", "evidence", "assets", "violations"}:
        raise ValueError("unsupported SDK collection")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer from 1 to 1000")
    if cursor is not None and (not isinstance(cursor, str) or not cursor):
        raise ValueError("cursor must be a nonempty string or None")
    if filter and {"limit", "offset", "cursor", "sort"}.intersection(filter):
        raise ValueError("filters cannot override pagination or sorting")
    return _params(limit=limit, sort=sort, filter=filter, cursor=cursor)


def _page_position(page: CollectionPage, expected: int | None) -> int:
    # A caller-supplied cursor is opaque. Use its reported offset when available.
    start = page.meta.get("offset", expected)
    if type(start) is not int or start < 0 or (expected is not None and start != expected):
        raise _invalid_page()
    end = start + len(page.data)
    count = page.meta["count"]
    if (page.data and end > count) or (end < count) != (page.next_cursor is not None):
        raise _invalid_page()
    return end


def _invalid_page() -> GrcLakeError:
    return GrcLakeError(200, [{"code": "invalid_response", "detail": "Invalid collection page metadata"}])


def _collection_page(response: httpx.Response, limit: int, expected: int | None) -> tuple[CollectionPage, int]:
    body = _validated_envelope(response)
    data, meta = body["data"], body["meta"]
    cursor = meta.get("next_cursor")
    if (
        not isinstance(data, list)
        or any(not isinstance(row, dict) for row in data)
        or "next_cursor" not in meta
        or (cursor is not None and (not isinstance(cursor, str) or not cursor))
        or type(meta.get("count")) is not int
        or meta["count"] < len(data)
        or type(meta.get("returned")) is not int
        or meta["returned"] != len(data)
        or len(data) > limit
        or (cursor is not None and (not data or len(data) >= meta["count"]))
        or (
            "limit" in meta
            and (
                type(meta["limit"]) is not int
                or not 1 <= meta["limit"] <= limit
                or len(data) > meta["limit"]
                or (cursor is not None and len(data) != meta["limit"])
            )
        )
    ):
        raise _invalid_page()
    page = CollectionPage(data=data, meta=dict(meta), next_cursor=cursor)
    return page, _page_position(page, expected)


def _pagination_error() -> GrcLakeError:
    return GrcLakeError(
        200,
        [{"code": "incomplete_pagination", "detail": "Collection traversal repeated a cursor or exceeded max_pages"}],
    )


class GrcLakeClient:
    """Synchronous client for the GRC Lake ``/api/v1`` surface.

    Example::

        from security_lakehouse.sdk import GrcLakeClient

        client = GrcLakeClient("https://grc-lake.example.com", api_key="tops_example_token")
        posture = client.get_posture()
        print(posture["posture"]["score"])

    The client is a context manager and should be closed (or used in a ``with``
    block) to release the underlying connection pool.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Create a client.

        Args:
            base_url: Root URL of the GRC Lake server (e.g.
                ``https://grc-lake.example.com``). The ``/api/v1`` prefix is
                added by each method.
            api_key: Bearer token minted via ``/api/v1/auth/keys``. Omit only
                for servers started with ``require_auth=False``.
            timeout: Per-request timeout in seconds.
            transport: Optional ``httpx`` transport, primarily for in-process
                ASGI testing (``httpx.ASGITransport(app=...)``).
        """
        import httpx  # lazy: keeps `import ...sdk` free of the httpx requirement

        headers = {"accept": "application/json"}
        if api_key:
            headers["authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=timeout,
            transport=transport,
        )

    # --- context manager / lifecycle ---------------------------------------
    def __enter__(self) -> GrcLakeClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._client.close()

    # --- envelope-aware transport ------------------------------------------
    def _unwrap(self, response: httpx.Response) -> Any:
        """Validate status and return the v1 envelope's data."""
        return _parse_envelope(response)

    def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return self._unwrap(self._client.get(path, params=params or None))

    def _post(self, path: str, *, json: JsonObject | None = None) -> Any:
        return self._unwrap(self._client.post(path, json=json or {}))

    def _patch(self, path: str, *, json: JsonObject | None = None) -> Any:
        return self._unwrap(self._client.patch(path, json=json or {}))

    def _delete(self, path: str) -> Any:
        return self._unwrap(self._client.delete(path))

    # --- discovery / posture -----------------------------------------------
    def describe_api(self) -> JsonObject:
        """Return the self-describing v1 contract (resource catalog + controls)."""
        return self._get("/api/v1")

    def get_posture(self) -> JsonObject:
        """Return the current compliance posture (score, frameworks, violations)."""
        return self._get("/api/v1/posture/current")

    def posture_as_of(self, as_of: str) -> JsonObject:
        """Return the posture as of a point in time.

        Selects the newest snapshot whose ``evaluated_at`` is at or before
        ``as_of`` (an ISO date or datetime). The result echoes ``found``,
        ``evaluated_at``, ``assessment_hash``, and ``requested_as_of``.
        """
        return self._get("/api/v1/posture/as-of", params={"as_of": as_of})

    # --- lake-backed read collections --------------------------------------
    def get_collection_page(
        self,
        resource: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> CollectionPage:
        """Read controls, control-tests, evidence, assets or violations with cursor metadata."""
        params = _collection_query(resource, limit, cursor, sort, filter)
        response = self._client.get(f"/api/v1/{resource}", params=params)
        return _collection_page(response, limit, 0 if cursor is None else None)[0]

    def iter_collection(
        self,
        resource: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
        max_pages: int = 1000,
    ) -> Iterator[JsonObject]:
        """Yield bounded cursor pages; only successful exhaustion establishes traversal completion.

        The API cursor is a position, not a pinned snapshot. Rows can change between requests.
        """
        if type(max_pages) is not int or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        filters = dict(filter) if filter is not None else None
        seen = {cursor} if cursor is not None else set()
        position = 0 if cursor is None else None
        for _ in range(max_pages):
            params = _collection_query(resource, limit, cursor, sort, filters)
            response = self._client.get(f"/api/v1/{resource}", params=params)
            page, position = _collection_page(response, limit, position)
            cursor = page.next_cursor
            if cursor is not None and cursor in seen:
                raise _pagination_error()
            yield from page.data
            if cursor is None:
                return
            seen.add(cursor)
        raise _pagination_error()

    def list_controls(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List control posture rows."""
        return self._get("/api/v1/controls", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    def list_control_tests(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List control test results."""
        return self._get("/api/v1/control-tests", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    def list_evidence(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List normalized evidence events."""
        return self._get("/api/v1/evidence", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    def list_assets(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List assets with their risk scores."""
        return self._get("/api/v1/assets", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    def list_violations(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List open posture violations."""
        return self._get("/api/v1/violations", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    def export_findings(
        self, *, format: str = "jsonl", limit: int | None = None, require_complete: bool = False
    ) -> str:
        """Download open findings as portable ``grc-lake.findings.v1`` text.

        ``format`` is ``"jsonl"`` (one object per line) or ``"csv"`` (RFC 4180
        with a header row). ``limit`` bounds the rows (server default 1000,
        maximum 10000); the server's ``X-Export-Truncated`` header reports
        whether more findings exist. Set ``require_complete=True`` to reject
        truncated exports or missing/inconsistent receipt headers. Use
        ``export_findings_result`` to retain metadata. See ``docs/FINDING_EXPORTS.md``.
        """
        response = self._client.get(
            "/api/v1/findings/export",
            params=_params(limit=limit, format=format),
            headers={"accept": _EXPORT_MEDIA_TYPES.get(format, "*/*")},
        )
        if not response.is_success:
            _parse_envelope(response)
        if require_complete:
            return _finding_export_result(response, require_complete=True).text
        return response.text

    def export_findings_result(
        self, *, format: str = "jsonl", limit: int | None = None, require_complete: bool = False
    ) -> FindingExportResult:
        """Download text with validated completeness metadata in one request.

        Missing or inconsistent receipt headers raise ValueError. With
        require_complete=True, truncated exports also raise ValueError.
        """
        response = self._client.get(
            "/api/v1/findings/export",
            params=_params(limit=limit, format=format),
            headers={"accept": _EXPORT_MEDIA_TYPES.get(format, "*/*")},
        )
        return _finding_export_result(response, require_complete=require_complete)

    def list_snapshots(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List point-in-time assessment snapshots."""
        return self._get("/api/v1/snapshots", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    def create_snapshot(self, reason: str = "api_request") -> JsonObject:
        """Write a new assessment snapshot to the gold zone and return its record."""
        return self._post("/api/v1/snapshots", json={"reason": reason})

    # --- risk register (GRC) -----------------------------------------------
    def list_risks(
        self,
        *,
        status: str | None = None,
        severity: str | None = None,
        owner: str | None = None,
    ) -> list[JsonObject]:
        """List risk-register entries, optionally filtered by status/severity/owner."""
        return self._get("/api/v1/risks", params=_params(status=status, severity=severity, owner=owner))

    def create_risk(self, **fields: Any) -> JsonObject:
        """Create a risk-register entry (e.g. ``title=``, ``severity=``, ``owner=``)."""
        return self._post("/api/v1/risks", json=dict(fields))

    def get_risk(self, risk_id: str) -> JsonObject:
        """Fetch a single risk by id.

        The server exposes risks as a tenant-scoped collection; this reads the
        list and selects the matching id, raising :class:`GrcLakeError` (404)
        when absent so the method behaves like a direct GET.
        """
        for risk in self.list_risks():
            if risk.get("id") == risk_id:
                return risk
        raise GrcLakeError(404, [{"code": "not_found", "detail": "risk not found"}])

    def update_risk(self, risk_id: str, **fields: Any) -> JsonObject:
        """Patch a risk-register entry; ``fields`` are the columns to change."""
        return self._patch(f"/api/v1/risks/{risk_id}", json=dict(fields))

    def delete_risk(self, risk_id: str) -> JsonObject:
        """Delete a risk-register entry."""
        return self._delete(f"/api/v1/risks/{risk_id}")

    # --- remediation -------------------------------------------------------
    def list_tasks(
        self,
        *,
        status: str | None = None,
        owner: str | None = None,
        overdue: bool | None = None,
    ) -> list[JsonObject]:
        """List remediation tasks, optionally filtered by status/owner/overdue."""
        return self._get("/api/v1/remediation/tasks", params=_params(status=status, owner=owner, overdue=overdue))

    def create_task(self, **fields: Any) -> JsonObject:
        """Create a remediation task (e.g. ``title=``, ``owner=``, ``priority=``)."""
        return self._post("/api/v1/remediation/tasks", json=dict(fields))


class AsyncGrcLakeClient:
    """Asynchronous client for the GRC Lake ``/api/v1`` surface.

    Mirrors :class:`GrcLakeClient` on ``httpx.AsyncClient`` -- same
    constructor, same method surface, and the same v1-envelope-unwrap /
    :class:`GrcLakeError` behavior (shared via :func:`_parse_envelope`) -- but
    every request method is a coroutine. Example::

        from security_lakehouse.sdk import AsyncGrcLakeClient

        async with AsyncGrcLakeClient("https://grc-lake.example.com", api_key="tops_example_token") as client:
            posture = await client.get_posture()
            print(posture["posture"]["score"])

    The client is an async context manager and should be closed (via
    :meth:`aclose`, or an ``async with`` block) to release the connection pool.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create an async client.

        Args:
            base_url: Root URL of the GRC Lake server (e.g.
                ``https://grc-lake.example.com``). The ``/api/v1`` prefix is
                added by each method.
            api_key: Bearer token minted via ``/api/v1/auth/keys``. Omit only
                for servers started with ``require_auth=False``.
            timeout: Per-request timeout in seconds.
            transport: Optional ``httpx`` async transport, primarily for
                in-process ASGI testing (``httpx.ASGITransport(app=...)``).
        """
        import httpx  # lazy: keeps `import ...sdk` free of the httpx requirement

        headers = {"accept": "application/json"}
        if api_key:
            headers["authorization"] = f"Bearer {api_key}"
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=timeout,
            transport=transport,
        )

    # --- context manager / lifecycle ---------------------------------------
    async def __aenter__(self) -> AsyncGrcLakeClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    # alias so callers can mirror the sync ``close()`` name.
    close = aclose

    # --- envelope-aware transport ------------------------------------------
    def _unwrap(self, response: httpx.Response) -> Any:
        """Validate status and return the v1 envelope's data."""
        return _parse_envelope(response)

    async def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return self._unwrap(await self._client.get(path, params=params or None))

    async def _post(self, path: str, *, json: JsonObject | None = None) -> Any:
        return self._unwrap(await self._client.post(path, json=json or {}))

    async def _patch(self, path: str, *, json: JsonObject | None = None) -> Any:
        return self._unwrap(await self._client.patch(path, json=json or {}))

    async def _delete(self, path: str) -> Any:
        return self._unwrap(await self._client.delete(path))

    # --- discovery / posture -----------------------------------------------
    async def describe_api(self) -> JsonObject:
        """Return the self-describing v1 contract (resource catalog + controls)."""
        return await self._get("/api/v1")

    async def get_posture(self) -> JsonObject:
        """Return the current compliance posture (score, frameworks, violations)."""
        return await self._get("/api/v1/posture/current")

    async def posture_as_of(self, as_of: str) -> JsonObject:
        """Return the posture as of a point in time.

        Selects the newest snapshot whose ``evaluated_at`` is at or before
        ``as_of`` (an ISO date or datetime). The result echoes ``found``,
        ``evaluated_at``, ``assessment_hash``, and ``requested_as_of``.
        """
        return await self._get("/api/v1/posture/as-of", params={"as_of": as_of})

    # --- lake-backed read collections --------------------------------------
    async def get_collection_page(
        self,
        resource: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> CollectionPage:
        """Read controls, control-tests, evidence, assets or violations with cursor metadata."""
        params = _collection_query(resource, limit, cursor, sort, filter)
        response = await self._client.get(f"/api/v1/{resource}", params=params)
        return _collection_page(response, limit, 0 if cursor is None else None)[0]

    async def iter_collection(
        self,
        resource: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
        max_pages: int = 1000,
    ) -> AsyncIterator[JsonObject]:
        """Yield bounded cursor pages; only successful exhaustion establishes traversal completion.

        The API cursor is a position, not a pinned snapshot. Rows can change between requests.
        """
        if type(max_pages) is not int or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        filters = dict(filter) if filter is not None else None
        seen = {cursor} if cursor is not None else set()
        position = 0 if cursor is None else None
        for _ in range(max_pages):
            params = _collection_query(resource, limit, cursor, sort, filters)
            response = await self._client.get(f"/api/v1/{resource}", params=params)
            page, position = _collection_page(response, limit, position)
            cursor = page.next_cursor
            if cursor is not None and cursor in seen:
                raise _pagination_error()
            for row in page.data:
                yield row
            if cursor is None:
                return
            seen.add(cursor)
        raise _pagination_error()

    async def list_controls(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List control posture rows."""
        return await self._get("/api/v1/controls", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    async def list_control_tests(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List control test results."""
        return await self._get(
            "/api/v1/control-tests", params=_params(limit=limit, offset=offset, sort=sort, filter=filter)
        )

    async def list_evidence(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List normalized evidence events."""
        return await self._get("/api/v1/evidence", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    async def list_assets(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List assets with their risk scores."""
        return await self._get("/api/v1/assets", params=_params(limit=limit, offset=offset, sort=sort, filter=filter))

    async def list_violations(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List open posture violations."""
        return await self._get(
            "/api/v1/violations", params=_params(limit=limit, offset=offset, sort=sort, filter=filter)
        )

    async def export_findings(
        self, *, format: str = "jsonl", limit: int | None = None, require_complete: bool = False
    ) -> str:
        """Download open findings as portable ``grc-lake.findings.v1`` text (see the sync client)."""
        response = await self._client.get(
            "/api/v1/findings/export",
            params=_params(limit=limit, format=format),
            headers={"accept": _EXPORT_MEDIA_TYPES.get(format, "*/*")},
        )
        if not response.is_success:
            _parse_envelope(response)
        if require_complete:
            return _finding_export_result(response, require_complete=True).text
        return response.text

    async def export_findings_result(
        self, *, format: str = "jsonl", limit: int | None = None, require_complete: bool = False
    ) -> FindingExportResult:
        """Download text with validated completeness metadata in one request.

        Missing or inconsistent receipt headers raise ValueError. With
        require_complete=True, truncated exports also raise ValueError.
        """
        response = await self._client.get(
            "/api/v1/findings/export",
            params=_params(limit=limit, format=format),
            headers={"accept": _EXPORT_MEDIA_TYPES.get(format, "*/*")},
        )
        return _finding_export_result(response, require_complete=require_complete)

    async def list_snapshots(
        self,
        *,
        limit: int | None = None,
        offset: int | None = None,
        sort: str | None = None,
        filter: dict[str, Any] | None = None,
    ) -> list[JsonObject]:
        """List point-in-time assessment snapshots."""
        return await self._get(
            "/api/v1/snapshots", params=_params(limit=limit, offset=offset, sort=sort, filter=filter)
        )

    async def create_snapshot(self, reason: str = "api_request") -> JsonObject:
        """Write a new assessment snapshot to the gold zone and return its record."""
        return await self._post("/api/v1/snapshots", json={"reason": reason})

    # --- risk register (GRC) -----------------------------------------------
    async def list_risks(
        self,
        *,
        status: str | None = None,
        severity: str | None = None,
        owner: str | None = None,
    ) -> list[JsonObject]:
        """List risk-register entries, optionally filtered by status/severity/owner."""
        return await self._get("/api/v1/risks", params=_params(status=status, severity=severity, owner=owner))

    async def create_risk(self, **fields: Any) -> JsonObject:
        """Create a risk-register entry (e.g. ``title=``, ``severity=``, ``owner=``)."""
        return await self._post("/api/v1/risks", json=dict(fields))

    async def get_risk(self, risk_id: str) -> JsonObject:
        """Fetch a single risk by id.

        The server exposes risks as a tenant-scoped collection; this reads the
        list and selects the matching id, raising :class:`GrcLakeError` (404)
        when absent so the method behaves like a direct GET.
        """
        for risk in await self.list_risks():
            if risk.get("id") == risk_id:
                return risk
        raise GrcLakeError(404, [{"code": "not_found", "detail": "risk not found"}])

    async def update_risk(self, risk_id: str, **fields: Any) -> JsonObject:
        """Patch a risk-register entry; ``fields`` are the columns to change."""
        return await self._patch(f"/api/v1/risks/{risk_id}", json=dict(fields))

    async def delete_risk(self, risk_id: str) -> JsonObject:
        """Delete a risk-register entry."""
        return await self._delete(f"/api/v1/risks/{risk_id}")

    # --- remediation -------------------------------------------------------
    async def list_tasks(
        self,
        *,
        status: str | None = None,
        owner: str | None = None,
        overdue: bool | None = None,
    ) -> list[JsonObject]:
        """List remediation tasks, optionally filtered by status/owner/overdue."""
        return await self._get("/api/v1/remediation/tasks", params=_params(status=status, owner=owner, overdue=overdue))

    async def create_task(self, **fields: Any) -> JsonObject:
        """Create a remediation task (e.g. ``title=``, ``owner=``, ``priority=``)."""
        return await self._post("/api/v1/remediation/tasks", json=dict(fields))


# Compatibility for existing Python integrations.
TrustOpsClient = GrcLakeClient
AsyncTrustOpsClient = AsyncGrcLakeClient
TrustOpsError = GrcLakeError

__all__ = [
    "AsyncGrcLakeClient",
    "AsyncTrustOpsClient",
    "FindingExportResult",
    "CollectionPage",
    "GrcLakeClient",
    "GrcLakeError",
    "TrustOpsClient",
    "TrustOpsError",
]
