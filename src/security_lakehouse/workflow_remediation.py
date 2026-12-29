"""Workflow steps that turn findings into fix tasks and retest those tasks.

One failing evidence record can fail several controls. It is one thing to fix,
so it becomes one item and one task that names every affected control.

No step here closes a task. A task linked to a control closes only when an
independent person verifies it (:mod:`security_lakehouse.remediation_verification`);
the retest reports which tasks are ready for that review and why others are not.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from security_lakehouse.execution_mode import application_database_configured, evaluation_tenant_id
from security_lakehouse.ledger import chain_lock
from security_lakehouse.models import SEVERITY_SCORE
from security_lakehouse.read_cache import DerivedCache, input_versions
from security_lakehouse.timeutil import utc_now
from security_lakehouse.tracking import list_events
from security_lakehouse.violation_rows import VIOLATION_INPUTS, violations_with_framework

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

DEFAULT_ITEMS = 25
MAX_ITEMS = 100

_RECORDS: DerivedCache[list[dict[str, Any]]] = DerivedCache(max_entries=8, per_root=1)


class WorkflowStepError(ValueError):
    """A step failure whose message is written here and safe to show in a run."""


@contextmanager
def _application_session(lake: Path) -> Iterator[tuple[Session, str]]:
    root = lake.parent.parent if lake.parent.name == "tenants" else lake
    if not application_database_configured(root):
        raise WorkflowStepError("fix tasks need the server's application database")
    from security_lakehouse.auth.authority import INSECURE_IDENTITY
    from security_lakehouse.db.base import create_engine_for, session_factory, session_scope
    from security_lakehouse.db.models import Tenant

    tenant_id = evaluation_tenant_id(lake)
    engine = create_engine_for(root)
    try:
        with session_scope(session_factory(engine)) as session:
            # A local server without sign-in has no Tenant row; its other task routes use the same ID.
            if tenant_id != INSECURE_IDENTITY.tenant_id and session.get(Tenant, tenant_id) is None:
                raise WorkflowStepError(
                    "this server has no organization for the run; use the console, the API or --all-tenants"
                )
            yield session, tenant_id
    finally:
        engine.dispose()


def _failing_records(lake: Path) -> list[dict[str, Any]]:
    """Open violations grouped by failing evidence record, most severe first.

    Cached per input version, because a repeated step asks once for each item.
    Callers must not modify the records.
    """
    if not (lake / "silver/normalized_events.jsonl").is_file():
        raise WorkflowStepError("no evaluated evidence; sync a source and run an evaluation first")
    return _RECORDS.get(lake, "failing", input_versions(lake, VIOLATION_INPUTS), lambda: _group_violations(lake))


def _group_violations(lake: Path) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    accounts: dict[str, set[str]] = {}
    for row in violations_with_framework(lake):
        account, event_id = str(row["source_account_id"]), str(row["event_id"])
        accounts.setdefault(event_id, set()).add(account)
        group = groups.setdefault(
            (account, event_id),
            {
                "violation_id": row["violation_id"],
                "control_id": row["control_id"],
                "asset_id": row["asset_id"],
                "asset_name": row.get("asset_name") or row["asset_id"],
                "asset_owner": row["asset_owner"],
                "source": row["source"],
                "source_account_id": account,
                "environment": row["environment"],
                "event_type": row["event_type"],
                "severity": row["severity"],
                "severity_score": row["severity_score"],
                "detected_at": row["detected_at"],
                "violation_ids": [],
                "control_ids": [],
            },
        )
        group["violation_ids"].append(row["violation_id"])
        group["control_ids"].append(row["control_id"])
    for (_account, event_id), group in groups.items():
        group["ambiguous"] = len(accounts[event_id]) > 1
        group["controls"] = ", ".join(group["control_ids"])
        group["control_count"] = len(group["control_ids"])
    return sorted(groups.values(), key=lambda g: (-int(g["severity_score"]), g["asset_id"], g["violation_id"]))


def _limit(params: dict[str, Any]) -> int:
    try:
        value = int(params.get("limit") or DEFAULT_ITEMS)
    except (TypeError, ValueError):
        value = 0
    if not 1 <= value <= MAX_ITEMS:
        raise WorkflowStepError(f"limit must be a whole number from 1 to {MAX_ITEMS}")
    return value


def _tasked_violations(lake: Path) -> set[str]:
    from security_lakehouse.db import remediation

    with _application_session(lake) as (session, tenant_id):
        return {task.violation_id for task in remediation.open_tasks(session, tenant_id=tenant_id) if task.violation_id}


def _triage_states(lake: Path) -> dict[str, str]:
    return {event["violation_id"]: event["state"] for event in list_events(lake)}


def open_findings(lake: Path, params: dict[str, Any], *, awaiting: set[str]) -> dict[str, Any]:
    """List failing records nobody has acted on; ``awaiting`` holds IDs pending approval."""
    minimum = str(params.get("minimum_severity") or "high").lower()
    if minimum not in SEVERITY_SCORE:
        raise WorkflowStepError(f"minimum_severity must be one of {', '.join(SEVERITY_SCORE)}")
    limit = _limit(params)
    control_id = str(params.get("control_id") or "")
    records = [
        record
        for record in _failing_records(lake)
        if int(record["severity_score"]) >= SEVERITY_SCORE[minimum]
        and (not control_id or control_id in record["control_ids"])
    ]
    tasked = _tasked_violations(lake)
    states = _triage_states(lake)
    dismissed = {violation_id for violation_id, state in states.items() if state == "dismissed"}
    picked_up = {violation_id for violation_id, state in states.items() if state in {"triaged", "in_progress"}}
    if str(params.get("untriaged_only") or "").lower() != "true":
        picked_up = set()
    counts = {"already_handled_count": 0, "awaiting_approval_count": 0, "dismissed_count": 0, "triaged_count": 0}
    new = []
    for record in records:
        ids = set(record["violation_ids"])
        # An ID shared by two accounts cannot prove which of them was handled.
        if ids & tasked and not record["ambiguous"]:
            counts["already_handled_count"] += 1
        elif ids & awaiting and not record["ambiguous"]:
            counts["awaiting_approval_count"] += 1
        elif ids <= dismissed and not record["ambiguous"]:
            counts["dismissed_count"] += 1
        elif ids & picked_up and not record["ambiguous"]:
            counts["triaged_count"] += 1
        else:
            new.append(record)
    return {
        "items": [dict(record) for record in new[:limit]],
        "count": len(new[:limit]),
        "new_count": len(new),
        "truncated": len(new) > limit,
        "open_count": len(records),
        **counts,
        "passed": not new,
    }


def create_task(lake: Path, params: dict[str, Any], *, dry_run: bool = False, actor: str = "") -> dict[str, Any]:
    violation_id = str(params.get("violation_id") or "").strip()
    if not violation_id:
        raise WorkflowStepError("violation_id is required")
    matches = [record for record in _failing_records(lake) if violation_id in record["violation_ids"]]
    if len(matches) > 1:
        raise WorkflowStepError("this finding ID is reported by more than one account; create the task by hand")
    if not matches:
        return {
            "created": False,
            "task_id": None,
            "violation_id": violation_id,
            "reason": "the finding is no longer open",
        }
    finding = matches[0]
    title = str(params.get("title") or "").strip() or f"Fix {finding['asset_name']}: {finding['event_type']}"
    owner = str(params.get("owner") or finding["asset_owner"] or "")
    due_at = None
    if params.get("due_in_days") not in (None, ""):
        try:
            days = int(params["due_in_days"])
        except (TypeError, ValueError):
            days = 0
        if not 1 <= days <= 365:
            raise WorkflowStepError("due_in_days must be a whole number from 1 to 365")
        due_at = utc_now() + timedelta(days=days)
    preview = {"violation_id": violation_id, "control_id": finding["control_id"], "owner": owner, "title": title}
    if dry_run:
        return {"dry_run": True, "would": f"open a fix task: {title}", **preview}

    from security_lakehouse.db import remediation
    from security_lakehouse.db.models import REMEDIATION_PRIORITIES

    # The lock covers lookup and insert, so two approvals cannot open the same task twice.
    with chain_lock(lake / "gold/workflow_tasks"), _application_session(lake) as (session, tenant_id):
        existing = remediation.open_tasks(session, tenant_id=tenant_id, violation_ids=finding["violation_ids"])
        if existing:
            return {**preview, "created": False, "task_id": existing[0].id, "reason": "an open task already exists"}
        task = remediation.create_task(
            session,
            tenant_id=tenant_id,
            title=title[:255],
            description=f"Asset {finding['asset_id']} in {finding['source_account_id']} ({finding['source']}). "
            f"Fails: {finding['controls']}.",
            control_id=finding["control_id"],
            violation_id=violation_id,
            owner=owner,
            priority=finding["severity"] if finding["severity"] in REMEDIATION_PRIORITIES else "low",
            due_at=due_at,
            created_by=actor,
        )
        return {**preview, "created": True, "task_id": task.id, "reason": ""}


def task_retests(lake: Path, params: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    limit = _limit(params)
    with _application_session(lake) as (session, tenant_id):
        from security_lakehouse.db import remediation
        from security_lakehouse.remediation_verification import RetestUnavailable, retest_tasks

        tasks = [task for task in remediation.open_tasks(session, tenant_id=tenant_id) if task.control_id]
        try:
            results = retest_tasks(lake, tasks, tenant_id=tenant_id) if tasks else []
        except RetestUnavailable as exc:
            raise WorkflowStepError(str(exc)) from exc
        ready, not_ready = [], []
        for task, reason in results:
            row = {
                "task_id": task.id,
                "title": task.title,
                "control_id": task.control_id,
                "violation_id": task.violation_id,
                "owner": task.owner,
            }
            if reason is None:
                ready.append(row)
            else:
                not_ready.append({**row, "reason": reason})
    return {
        "items": ready[:limit],
        "not_ready": not_ready[:limit],
        "open_task_count": len(tasks),
        "ready_count": len(ready),
        "not_ready_count": len(not_ready),
        "truncated": max(len(ready), len(not_ready)) > limit,
        "passed": bool(ready),
    }


__all__ = ["WorkflowStepError", "create_task", "open_findings", "task_retests"]
