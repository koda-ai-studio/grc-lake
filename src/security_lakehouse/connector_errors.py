"""Operator-facing connector errors and collection-gap reporting.

Run records cross the HTTP boundary, so third-party exception text is never
persisted verbatim (see ``connector_state._safe_run_error``). Errors raised by
our own connector code are different: their messages are written here, carry
no credentials, and tell an operator what to fix. Raising one of these types is
the contract that the message is safe to surface. Keep messages free of file
paths and URLs; the run-record persistence guard reduces any error containing
``/`` to its class name.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

COLLECTION_GAP_ATTRIBUTE = "collection_gap"


class ConnectorOperatorError(Exception):
    """A connector error whose message is safe and actionable for operators."""


class ConnectorConfigError(ConnectorOperatorError, ValueError):
    """The connector configuration or local runtime cannot support the request."""


class ConnectorAccessError(ConnectorOperatorError, RuntimeError):
    """The provider refused or could not serve a read the connector needs."""


class CollectionGapError(ConnectorAccessError):
    """One readable-scope sub-collection is unavailable (API disabled, permission missing).

    Collectors catch this per sub-collection, record a coverage-gap evidence row,
    and keep collecting the rest instead of failing the whole sync.
    """

    def __init__(
        self,
        message: str,
        *,
        collection: str,
        reason: str,
        api: str | None = None,
        permission: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.collection = collection
        self.reason = reason
        self.api = api
        self.permission = permission

    def attributes(self) -> dict[str, Any]:
        return {
            COLLECTION_GAP_ATTRIBUTE: True,
            "collection": self.collection,
            "reason": self.reason,
            "api": self.api,
            "permission": self.permission,
            "message": self.message,
        }


def unreadable_item_gaps(
    statuses: Iterable[int], *, item: str, collection: str, api: str, permission: str
) -> list[dict[str, Any]]:
    """Gap attributes, one per reason, for items whose own read returned an HTTP error status."""
    reasons = Counter(
        "permission_denied" if status in (401, 403) else "rate_limited" if status == 429 else "provider_error"
        for status in statuses
    )
    return [
        {
            **CollectionGapError(
                f"{api} did not return the {item} for {count} record(s); coverage is incomplete",
                collection=collection,
                reason=reason,
                api=api,
                permission=permission if reason == "permission_denied" else None,
            ).attributes(),
            "unreadable": count,
        }
        for reason, count in sorted(reasons.items())
    ]


def collection_gaps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Summarize coverage-gap evidence rows for run metadata and CLI output."""
    gaps: list[dict[str, Any]] = []
    for row in rows:
        attributes = row.get("attributes")
        if not isinstance(attributes, dict) or attributes.get(COLLECTION_GAP_ATTRIBUTE) is not True:
            continue
        gaps.append(
            {
                "source": row.get("source"),
                "collection": attributes.get("collection"),
                "reason": attributes.get("reason"),
                "api": attributes.get("api"),
                "permission": attributes.get("permission"),
                "message": attributes.get("message"),
            }
        )
    return gaps


__all__ = [
    "COLLECTION_GAP_ATTRIBUTE",
    "CollectionGapError",
    "ConnectorAccessError",
    "ConnectorConfigError",
    "ConnectorOperatorError",
    "collection_gaps",
    "unreadable_item_gaps",
]
