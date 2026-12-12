"""Generic cursor-pagination iterator.

Different APIs cursor differently (Okta ``Link: rel="next"``, Jira
``startAt``/``total``, AWS ``NextToken``). :func:`paginate` factors out the loop
so a runner supplies three small callables and gets a flat item stream, with a
page cap as a runaway guard.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any, TypeVar

Page = TypeVar("Page")
Item = TypeVar("Item")


class IncompleteCollectionError(RuntimeError):
    """A page budget was exhausted. Yielded items are not a complete collection.

    The cursor is available to the caller for explicit resumption, but is never
    interpolated in the error message because provider cursors may be sensitive.
    """

    def __init__(self, *, cursor: Any, pages_fetched: int, reason: str = "page budget exhausted") -> None:
        super().__init__(f"collection incomplete: {reason} after {pages_fetched} pages")
        self.cursor = cursor
        self.pages_fetched = pages_fetched


def _link_parts(value: str, delimiter: str) -> list[str]:
    parts = []
    start = 0
    quoted = angle = escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
        elif quoted:
            if char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif angle:
            if char == ">":
                angle = False
        elif char == '"':
            quoted = True
        elif char == "<":
            angle = True
        elif char == delimiter:
            parts.append(value[start:index].strip())
            start = index + 1
    if quoted or angle or escaped:
        raise ValueError("collection incomplete: malformed pagination Link header")
    parts.append(value[start:].strip())
    return parts


def next_link_url(link_header: str) -> str | None:
    """Read RFC 8288 next relations without splitting quoted text or URI cursors."""
    token = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
    parameter = re.compile(rf'({token})(?:\s*=\s*({token}|"(?:[^"\\]|\\.)*"))?')
    next_url = None
    for part in _link_parts(link_header, ","):
        if not part:
            continue
        segments = _link_parts(part, ";")
        target = re.fullmatch(r"<([^<>\s]+)>", segments[0])
        if target is None:
            raise ValueError("collection incomplete: malformed pagination Link target")
        params: dict[str, str] = {}
        for segment in segments[1:]:
            match = parameter.fullmatch(segment)
            if match is None:
                raise ValueError("collection incomplete: malformed pagination Link parameter")
            name, value = match.groups()
            value = value or ""
            if value.startswith('"'):
                value = re.sub(r"\\(.)", r"\1", value[1:-1])
            params.setdefault(name.lower(), value)
        # An anchor changes the link context; it is not this collection's next page.
        if "anchor" in params or "next" not in params.get("rel", "").lower().split():
            continue
        url = target.group(1)
        if next_url is not None and next_url != url:
            raise ValueError("collection incomplete: ambiguous pagination next links")
        next_url = url
    return next_url


def object_rows(value: Any, *, label: str) -> list[dict[str, Any]]:
    """Reject malformed collections instead of silently dropping evidence rows."""
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{label} collection incomplete: expected an array of objects")
    return value


def paginate(
    fetch_page: Callable[[Any | None], Page],
    extract_items: Callable[[Page], Iterable[Item]],
    next_cursor: Callable[[Page], Any | None],
    *,
    start_cursor: Any | None = None,
    max_pages: int = 1000,
) -> Iterator[Item]:
    """Yield items across pages until ``next_cursor`` returns None; raise if the cap truncates collection.

    ``fetch_page(cursor)`` returns a page; ``extract_items(page)`` its rows;
    ``next_cursor(page)`` the next cursor or None when exhausted.
    """
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max_pages must be a positive integer")
    cursor = start_cursor
    seen = [start_cursor] if start_cursor is not None else []
    for index in range(max_pages):
        page = fetch_page(cursor)
        yield from extract_items(page)
        cursor = next_cursor(page)
        if cursor is None:
            return
        if cursor in seen:
            raise IncompleteCollectionError(cursor=cursor, pages_fetched=index + 1, reason="repeated pagination cursor")
        seen.append(cursor)

    raise IncompleteCollectionError(cursor=cursor, pages_fetched=max_pages)
