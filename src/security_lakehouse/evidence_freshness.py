"""Evidence freshness evaluation.

Continuous posture is only useful when the evidence feeding it is current.
This module turns normalized evidence rows into explicit freshness records
using source-specific connector SLOs where available, and the validity period of
the evidence type for imported records.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from security_lakehouse.connectors import load_connector_catalog
from security_lakehouse.evidence_eligibility import has_verdict
from security_lakehouse.evidence_validity import validity_days
from security_lakehouse.models import instant_sort_key, parse_event_time, utc_iso

STALE_STATUSES = {"stale", "expired", "missing"}
IMPORTED_CONNECTOR_ID = "managed-local-evidence"
_FUTURE_REASON = "evidence collection timestamp is in the future"
STATUS_SCORES = {"fresh": 100, "stale": 30, "expired": 0, "missing": 0}

SOURCE_CONNECTOR_ALIASES = {
    "audit-log": "snowflake-evidence-lake",
    "aws": "aws-posture",
    "azure": "azure-posture",
    "cloud-cspm": "object-storage-evidence",
    "compliance-export": "snowflake-evidence-lake",
    "gcp": "gcp-posture",
    "github": "github-security",
    "github-public-repo": "github-security",
    "github-repo-governance": "github-security",
    "gitlab": "gitlab-security",
    "gitlab-repo-governance": "gitlab-security",
    "google_workspace": "google-workspace-identity",
    "google-workspace": "google-workspace-identity",
    "identity-provider": "identity-provider",
    "jira": "jira-ticketing",
    "model-registry": "object-storage-evidence",
    "okta": "okta-identity",
    "runtime-gateway": "runtime-gateway",
    "scanner": "object-storage-evidence",
    "siem": "siem-alerts",
    "snyk": "snyk-vulnerabilities",
    "pagerduty": "pagerduty-incidents",
    "jumpcloud": "jumpcloud-identity",
    "cloudflare": "cloudflare-zones",
    "ticketing": "ticketing",
}


def build_evidence_freshness(
    rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    default_slo_minutes: int = 60 * 24 * 7,
    connectors: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return one freshness record per normalized evidence row."""
    return [
        record
        for record, _row in freshness_records_with_sources(
            rows, now=now, default_slo_minutes=default_slo_minutes, connectors=connectors
        )
    ]


def freshness_records_with_sources(
    rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    default_slo_minutes: int = 60 * 24 * 7,
    connectors: dict[str, dict[str, Any]] | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Return ``(record, source row)`` pairs in :func:`build_evidence_freshness` order."""
    evaluated_at = (now or datetime.now(UTC)).astimezone(UTC)
    connectors = load_connector_catalog() if connectors is None else connectors
    pairs = [
        (
            _freshness_record(
                row,
                connectors=connectors,
                evaluated_at=evaluated_at,
                default_slo_minutes=default_slo_minutes,
            ),
            row,
        )
        for row in rows
    ]
    return sorted(pairs, key=lambda pair: (pair[0]["status"], pair[0]["source"], pair[0]["event_id"]))


def freshness_status_changes(record: dict[str, Any]) -> Iterator[datetime]:
    """Yield the instants at which one freshness record changes status.

    A record is ``missing`` before its collection time, ``fresh`` until its
    age passes the limit in whole minutes, ``stale`` until it passes twice the
    limit, then ``expired``.
    """
    collected_raw = record.get("evidence_collected_at")
    if not collected_raw:
        return
    collected = parse_event_time(str(collected_raw)).astimezone(UTC)
    slo = int(record["freshness_slo_minutes"])
    expires_raw = record.get("expires_at")
    expires = parse_event_time(str(expires_raw)) if expires_raw else collected + timedelta(minutes=slo)
    yield collected
    yield expires + timedelta(minutes=1)
    yield expires + timedelta(minutes=slo + 1)


def freshness_status_interval(
    records: list[dict[str, Any]], evaluated_at: datetime
) -> tuple[datetime | None, datetime | None]:
    """Return ``[since, until)`` around ``evaluated_at`` in which no record changes status.

    A bound is ``None`` when no change lies on that side.
    """
    evaluated_at = evaluated_at.astimezone(UTC)
    since: datetime | None = None
    until: datetime | None = None
    for record in records:
        for change in freshness_status_changes(record):
            if change <= evaluated_at:
                since = change if since is None or change > since else since
            elif until is None or change < until:
                until = change
    return since, until


def summarize_source_freshness(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate freshness health by source for posture and UI filters."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        grouped[str(record["source"])].append(record)

    out: list[dict[str, Any]] = []
    for source, items in grouped.items():
        statuses = Counter(str(item["status"]) for item in items)
        latest = max((str(item.get("evidence_collected_at") or "") for item in items), key=instant_sort_key)
        stale_count = sum(statuses[status] for status in STALE_STATUSES)
        status = _source_status(statuses)
        out.append(
            {
                "source": source,
                "connector_id": str(items[0].get("connector_id") or "unknown"),
                "fresh_count": statuses["fresh"],
                "stale_count": statuses["stale"],
                "expired_count": statuses["expired"],
                "missing_count": statuses["missing"],
                "evidence_count": len(items),
                "latest_evidence_at": latest or None,
                "freshness_slo_minutes": min(int(item.get("freshness_slo_minutes") or 0) for item in items),
                "state": "current" if stale_count == 0 else "action_required",
                "status": status,
                "next_action": _next_action(status, source),
            }
        )
    return sorted(out, key=lambda item: (-int(item["stale_count"]), item["source"]))


def summarize_control_freshness(
    events: list[dict[str, Any]],
    *,
    required_evidence_types: list[str],
    now: datetime | None = None,
    default_slo_minutes: int = 60 * 24 * 7,
    connectors: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate required evidence types for a control test."""
    evaluated_at = (now or datetime.now(UTC)).astimezone(UTC)
    freshness_rows = build_evidence_freshness(
        events,
        now=evaluated_at,
        default_slo_minutes=default_slo_minutes,
        connectors=connectors,
    )
    current = _current_observations(freshness_rows)
    latest_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in current:
        for event_type in _record_evidence_types(row):
            latest_by_type[event_type].append(row)

    required = [str(item) for item in required_evidence_types]
    if not required:
        return _untyped_control_freshness(current, default_slo_minutes)
    missing = sorted(
        _missing_required_types(freshness_rows, current, set(required))
        | {item for item in required if any(row["status"] == "missing" for row in latest_by_type[item])}
    )
    stale = [item for item in required if any(row["status"] == "stale" for row in latest_by_type[item])]
    expired = [item for item in required if any(row["status"] == "expired" for row in latest_by_type[item])]
    if len(missing) == len(required):
        status = "missing"
    elif expired:
        status = "expired"
    elif stale or missing:
        status = "stale"
    else:
        status = "fresh"
    scores = [
        0 if item in missing else min((STATUS_SCORES[str(row["status"])] for row in latest_by_type[item]), default=0)
        for item in required
    ]
    relevant = [row for item in required for row in latest_by_type[item]]
    latest = max(relevant, key=_observation_time, default=None)
    return {
        "status": status,
        "score": int(round(sum(scores) / len(scores))) if scores else 0,
        "latest_evidence_at": latest.get("evidence_collected_at") if latest else None,
        "freshness_slo_minutes": default_slo_minutes,
        "missing_evidence_types": sorted(missing),
        "stale_evidence_types": sorted(stale),
        "expired_evidence_types": sorted(expired),
    }


def _untyped_control_freshness(freshness_rows: list[dict[str, Any]], default_slo_minutes: int) -> dict[str, Any]:
    # With no configured types, retain every current evidence population.
    dated = freshness_rows
    if not dated:
        return {
            "status": "missing",
            "score": STATUS_SCORES["missing"],
            "latest_evidence_at": None,
            "freshness_slo_minutes": default_slo_minutes,
            "missing_evidence_types": [],
            "stale_evidence_types": [],
            "expired_evidence_types": [],
        }
    latest = max(dated, key=_observation_time)
    status = _source_status(Counter(str(row["status"]) for row in dated))
    latest_types = sorted({kind for row in dated if row["status"] == status for kind in _record_evidence_types(row)})
    return {
        "status": status,
        "score": STATUS_SCORES[status],
        "latest_evidence_at": str(latest.get("evidence_collected_at") or "") or None,
        "freshness_slo_minutes": default_slo_minutes,
        "missing_evidence_types": [],
        "stale_evidence_types": latest_types if status == "stale" else [],
        "expired_evidence_types": latest_types if status == "expired" else [],
    }


def _observation_time(row: dict[str, Any]) -> datetime:
    if row.get("expires_at"):
        # An imported record's limit runs from when its work was done, so older history
        # imported later must not supersede the current record.
        slo = timedelta(minutes=int(row["freshness_slo_minutes"]))
        return parse_event_time(str(row["expires_at"])).astimezone(UTC) - slo
    value = row.get("evidence_collected_at")
    return parse_event_time(str(value)).astimezone(UTC) if value else datetime.min.replace(tzinfo=UTC)


def _current_observations(records: list[dict[str, Any]], *, verdict_only: bool = False) -> list[dict[str, Any]]:
    latest: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for row in records:
        if verdict_only and row.get("verdict_eligible") is False:
            continue
        for evidence_type in _record_evidence_types(row) or [""]:
            key = (
                str(row.get("tenant_id") or ""),
                str(row.get("connector_id") or ""),
                str(row.get("source") or ""),
                str(row.get("asset_id") or ""),
                evidence_type,
            )
            prior = latest.get(key)
            moment = _observation_time(row)
            if (
                prior is None
                or moment > _observation_time(prior)
                or (
                    moment == _observation_time(prior)
                    and STATUS_SCORES[str(row["status"])] < STATUS_SCORES[str(prior["status"])]
                )
            ):
                latest[key] = {**row, "evidence_types": [evidence_type] if evidence_type else []}
    return list(latest.values())


def stale_control_ids(records: list[dict[str, Any]], *, required_types: dict[str, list[str]] | None = None) -> set[str]:
    """Judge current observations per control, source, asset and evidence type.

    Historical rows remain available for period sampling and provenance. A new
    observation supersedes only its own evidence population, never another asset.
    """
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        for control in record.get("control_ids", []):
            grouped[str(control)].append(record)
    stale: set[str] = set()
    for control, rows in grouped.items():
        if current_evidence_is_stale(rows, required_types=(required_types or {}).get(control, [])):
            stale.add(control)
    return stale


def current_evidence_is_stale(records: list[dict[str, Any]], *, required_types: list[str] | None = None) -> bool:
    """Check only the latest observation in each tenant/source/asset/type population."""
    required = set(required_types or [])
    current = _current_observations(records, verdict_only=True)
    relevant = [row for row in current if not required or required.intersection(_record_evidence_types(row))]
    return bool(_missing_required_types(records, relevant, required)) or any(
        row["status"] in STALE_STATUSES for row in relevant
    )


def _missing_required_types(
    records: list[dict[str, Any]], current: list[dict[str, Any]], required: set[str]
) -> set[str]:
    """A different source may complete an asset, but another asset or tenant cannot.

    Include populations with only observations or unrelated evidence so that
    filtering ineligible rows cannot silently remove an incomplete asset.
    """
    if not required:
        return set()
    populations: dict[tuple[str, str], set[str]] = {
        (str(row.get("tenant_id") or ""), str(row.get("asset_id") or "")): set() for row in records
    }
    for row in current:
        key = str(row.get("tenant_id") or ""), str(row.get("asset_id") or "")
        populations[key].update(_record_evidence_types(row))
    missing = set()
    for observed in populations.values():
        missing.update(required - observed)
    return missing if populations else required


def _freshness_record(
    row: dict[str, Any],
    *,
    connectors: dict[str, dict[str, Any]],
    evaluated_at: datetime,
    default_slo_minutes: int,
) -> dict[str, Any]:
    source = str(row.get("source") or "unknown")
    connector_id = _connector_id_for_source(source, connectors)
    connector = connectors.get(connector_id, {})
    imported = connector_id == IMPORTED_CONNECTOR_ID and not row.get("connector_id")
    period_days = validity_days(_record_evidence_types(row)) if imported else None
    slo_minutes = (
        period_days * 24 * 60
        if period_days is not None
        else int(connector.get("freshness_slo_minutes") or default_slo_minutes)
    )
    collected_at_raw = str(row.get("evidence_collected_at") or row.get("event_time") or "")
    has_evidence = bool(str(row.get("evidence_ref") or "")) and row.get("evidence_available", True)

    if not collected_at_raw or not has_evidence:
        return {
            **_base_record(row, connector_id, evaluated_at, slo_minutes),
            "status": "missing",
            "score": STATUS_SCORES["missing"],
            "age_minutes": None,
            "expires_at": None,
            "reason": "source evidence or its collection timestamp is missing",
            "next_action": _next_action("missing", source),
        }

    collected_at = parse_event_time(collected_at_raw).astimezone(UTC)
    if collected_at > evaluated_at:
        return {
            **_base_record(row, connector_id, evaluated_at, slo_minutes),
            "status": "missing",
            "score": 0,
            "age_minutes": None,
            "expires_at": None,
            "reason": _FUTURE_REASON,
            "next_action": _next_action("missing", source),
        }
    started_at = collected_at
    if period_days is not None and row.get("event_time"):
        # Importing an old record again must not renew the work it describes.
        started_at = min(collected_at, parse_event_time(str(row["event_time"])).astimezone(UTC))
    return {
        **_base_record(row, connector_id, evaluated_at, slo_minutes),
        **_aged_fields(started_at, slo_minutes, evaluated_at, source, period_days),
    }


def refresh_record(record: dict[str, Any], evaluated_at: datetime) -> dict[str, Any]:
    """Return a stored freshness record as it stands at a later ``evaluated_at``.

    A record with no usable evidence stays as stored.
    """
    slo_minutes = int(record.get("freshness_slo_minutes") or 0)
    period_days = validity_days(_record_evidence_types(record))
    if not slo_minutes:
        return record
    if record.get("expires_at"):
        started_at = parse_event_time(str(record["expires_at"])).astimezone(UTC) - timedelta(minutes=slo_minutes)
    elif record.get("reason") == _FUTURE_REASON and period_days is None:
        started_at = parse_event_time(str(record["evidence_collected_at"])).astimezone(UTC)
    else:
        return record
    if started_at > evaluated_at:
        return record
    if record.get("connector_id") != IMPORTED_CONNECTOR_ID or slo_minutes != (period_days or 0) * 24 * 60:
        period_days = None
    source = str(record.get("source") or "unknown")
    return {
        **record,
        "evaluated_at": utc_iso(evaluated_at),
        **_aged_fields(started_at, slo_minutes, evaluated_at, source, period_days),
    }


def _aged_fields(
    started_at: datetime, slo_minutes: int, evaluated_at: datetime, source: str, period_days: int | None
) -> dict[str, Any]:
    age_minutes = int((evaluated_at - started_at).total_seconds() // 60)
    if age_minutes <= slo_minutes:
        status = "fresh"
    elif age_minutes <= slo_minutes * 2:
        status = "stale"
    else:
        status = "expired"
    return {
        "status": status,
        "score": STATUS_SCORES[status],
        "age_minutes": age_minutes,
        "expires_at": utc_iso(started_at + timedelta(minutes=slo_minutes)),
        "reason": _reason(status, source, slo_minutes, period_days),
        "next_action": _next_action(status, source),
    }


def _base_record(
    row: dict[str, Any],
    connector_id: str,
    evaluated_at: datetime,
    freshness_slo_minutes: int,
) -> dict[str, Any]:
    return {
        "event_id": str(row.get("event_id") or ""),
        "verdict_eligible": has_verdict(row),
        "tenant_id": str(row.get("tenant_id") or ""),
        "evidence_id": str(row.get("evidence_id") or row.get("event_id") or ""),
        "evidence_ref": str(row.get("evidence_ref") or ""),
        "source": str(row.get("source") or "unknown"),
        "connector_id": connector_id,
        "event_type": str(row.get("event_type") or ""),
        "evidence_types": _record_evidence_types(row),
        "asset_id": str(row.get("asset_id") or ""),
        "control_ids": [str(item) for item in row.get("control_ids", [])],
        "evidence_collected_at": utc_iso(
            parse_event_time(str(row.get("evidence_collected_at") or row.get("event_time")))
        )
        if row.get("evidence_collected_at") or row.get("event_time")
        else "",
        "evaluated_at": utc_iso(evaluated_at),
        "freshness_slo_minutes": freshness_slo_minutes,
    }


def _record_evidence_types(row: dict[str, Any]) -> list[str]:
    evidence_types = row.get("evidence_types")
    if isinstance(evidence_types, list):
        return [str(item) for item in evidence_types if str(item)]
    event_type = str(row.get("event_type") or "")
    return [event_type] if event_type else []


def _connector_id_for_source(source: str, connectors: dict[str, dict[str, Any]]) -> str:
    if source in connectors:
        return source
    if source in SOURCE_CONNECTOR_ALIASES:
        return SOURCE_CONNECTOR_ALIASES[source]
    normalized = source.replace("_", "-")
    if normalized in connectors:
        return normalized
    return IMPORTED_CONNECTOR_ID


def _reason(status: str, source: str, slo_minutes: int, period_days: int | None) -> str:
    limit = f"{slo_minutes} minute freshness SLO" if period_days is None else f"{period_days} day validity period"
    if status == "fresh":
        return f"{source} evidence is within the {limit}"
    if status == "stale":
        return f"{source} evidence exceeded the {limit}"
    return f"{source} evidence exceeded twice the {limit}"


def _source_status(statuses: Counter[str]) -> str:
    if statuses["expired"]:
        return "expired"
    if statuses["missing"]:
        return "missing"
    if statuses["stale"]:
        return "stale"
    return "fresh"


def _next_action(status: str, source: str) -> str:
    if status == "fresh":
        return "keep monitoring evidence freshness and source health"
    if status == "missing":
        return f"request missing {source} evidence and confirm collection metadata"
    if status == "expired":
        return f"recollect expired {source} evidence and rerun affected control tests"
    return f"refresh stale {source} evidence and rerun affected control tests"


def build_freshness_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate SLA breach counts for audit room and headless automation."""
    statuses = Counter(str(row.get("status") or "unknown") for row in records)
    stale_rows = [row for row in records if str(row.get("status") or "") in STALE_STATUSES]
    total = len(records)
    fresh_count = int(statuses.get("fresh", 0))
    stale_count = int(statuses.get("stale", 0))
    expired_count = int(statuses.get("expired", 0))
    missing_count = int(statuses.get("missing", 0))
    breach_count = len(stale_rows)
    fresh_rate = round(100 * fresh_count / total, 1) if total else 100.0
    sources = summarize_source_freshness(records)
    action_sources = [row for row in sources if row.get("state") == "action_required"]
    return {
        "total": total,
        "fresh_count": fresh_count,
        "stale_count": stale_count,
        "expired_count": expired_count,
        "missing_count": missing_count,
        "sla_breach_count": breach_count,
        "fresh_rate_pct": fresh_rate,
        "state": "healthy" if breach_count == 0 else "action_required",
        "sources": sources,
        "sources_needing_action": len(action_sources),
        "top_breaches": [
            {
                "event_id": row.get("event_id"),
                "source": row.get("source"),
                "status": row.get("status"),
                "age_minutes": row.get("age_minutes"),
                "reason": row.get("reason"),
                "next_action": row.get("next_action"),
                "control_ids": row.get("control_ids") or [],
            }
            for row in stale_rows[:25]
        ],
    }


__all__ = [
    "STALE_STATUSES",
    "build_evidence_freshness",
    "build_freshness_summary",
    "freshness_records_with_sources",
    "freshness_status_changes",
    "freshness_status_interval",
    "refresh_record",
    "stale_control_ids",
    "summarize_control_freshness",
    "summarize_source_freshness",
]
