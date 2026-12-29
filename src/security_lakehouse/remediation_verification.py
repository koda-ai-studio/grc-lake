"""Verify control-linked remediation using freshly collected, sealed evidence.

A receipt proves a point-in-time retest of the observed population, not complete
inventory coverage or sustained operating effectiveness. Risk exceptions are
never consulted when deciding whether a control passes.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from security_lakehouse.assessment import build_current_posture
from security_lakehouse.db import remediation
from security_lakehouse.db.identity_aliases import identity_aliases
from security_lakehouse.db.models import RemediationTask, _as_aware
from security_lakehouse.event_status import PASS_STATUSES, normalize_event_status
from security_lakehouse.execution_mode import application_database_configured
from security_lakehouse.generations import generation_identity, generation_reader
from security_lakehouse.io import read_json, read_jsonl
from security_lakehouse.verification import verify_lake_integrity


class RetestUnavailable(ValueError):
    """The current generation cannot be used to retest any task."""


@dataclass(frozen=True)
class _ControlEvidence:
    """What one control's evidence supports, whichever task asks."""

    problem: str = ""
    evidence: list[dict[str, Any]] = field(default_factory=list)
    by_violation: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    earliest: datetime | None = None


@dataclass(frozen=True)
class _Retest:
    """One sealed generation, read once and checked against any number of tasks."""

    identity: dict[str, Any]
    moment: datetime
    tests: dict[str, list[dict[str, Any]]]
    posture: dict[str, Any]
    evidence: dict[str, list[dict[str, Any]]]
    raw: list[dict[str, Any]]
    lake: Path
    controls: dict[str, _ControlEvidence] = field(default_factory=dict)


def _load_retest(lake: Path, *, tenant_id: str, moment: datetime) -> _Retest:
    identity = generation_identity(lake)
    if not identity:
        raise RetestUnavailable("verification requires a sealed evidence generation")
    manifest = read_json(lake / "manifest.json")
    if manifest.get("tenant_id") != tenant_id or not verify_lake_integrity(lake)["ok"]:
        raise RetestUnavailable("verification requires an intact generation owned by this tenant")
    tests: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in read_jsonl(lake / "gold/control_tests.jsonl"):
        tests[row["control_id"]].append(row)
    evidence: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in read_jsonl(lake / "silver/normalized_events.jsonl"):
        for control_id in set(row.get("control_ids", [])):
            evidence[control_id].append(row)
    return _Retest(
        identity=identity,
        moment=moment,
        tests=dict(tests),
        posture=build_current_posture(lake, now=moment),
        evidence=dict(evidence),
        raw=[row["raw"] for row in read_jsonl(lake / "bronze/raw_events.jsonl") if row.get("raw")],
        lake=lake,
    )


_NOT_FRESH = "retest evidence must be observed and collected after the task was created, and not in the future"


def _control_evidence(retest: _Retest, control_id: str) -> _ControlEvidence:
    """Check one control once, however many tasks it has."""
    if control_id not in retest.controls:
        retest.controls[control_id] = _check_control(retest, control_id)
    return retest.controls[control_id]


def _check_control(retest: _Retest, control_id: str) -> _ControlEvidence:
    tests = retest.tests.get(control_id, [])
    if not tests or any(row.get("result") != "pass" for row in tests) or control_id in retest.posture["stale_controls"]:
        return _ControlEvidence("control must pass all tests with fresh, complete required evidence")
    evidence = retest.evidence.get(control_id, [])
    if not evidence:
        return _ControlEvidence("control has no evidence to verify")
    sources = {row.get("source") for row in evidence}
    from security_lakehouse.connector_errors import collection_gaps

    if collection_gaps([row for row in retest.raw if row.get("source") in sources]):
        return _ControlEvidence("partial collection cannot verify a remediation retest")
    from security_lakehouse.connector_state import latest_run

    for connector in {row.get("connector_id") for row in evidence} - {None, ""}:
        run = latest_run(retest.lake, str(connector), kind="sync")
        if not run or run.get("result") != "ok" or (run.get("metadata") or {}).get("partial"):
            return _ControlEvidence("partial or unsuccessful collection cannot verify a remediation retest")
    times: list[datetime] = []
    by_violation: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in evidence:
        observed = datetime.fromisoformat(row["event_time"].replace("Z", "+00:00"))
        collected = datetime.fromisoformat(row["evidence_collected_at"].replace("Z", "+00:00"))
        if observed.tzinfo is None or collected.tzinfo is None or not observed <= collected <= retest.moment:
            return _ControlEvidence(_NOT_FRESH)
        times.append(observed)
        for mapped in set(row["control_ids"]):
            by_violation[f"{mapped}:{row['event_id']}"].append(row)
    return _ControlEvidence("", evidence, dict(by_violation), min(times))


def _passing_evidence(retest: _Retest, task: RemediationTask) -> _ControlEvidence:
    """Fresh evidence that passes the task's control, or ``ValueError`` saying why not."""
    history = json.loads(task.verification_history or "[]")
    if history and any(receipt.get("generation") == retest.identity for receipt in history):
        raise ValueError("retest requires a new evidence generation after the previous verification")
    threshold = max(_as_aware(task.created_at), _as_aware(task.updated_at)) if history else _as_aware(task.created_at)
    control = _control_evidence(retest, str(task.control_id))
    if control.problem:
        raise ValueError(control.problem)
    if control.earliest is None or control.earliest <= threshold:
        raise ValueError(_NOT_FRESH)
    return control


FINDING_NOT_RETESTED = "the record that failed was not collected again"


def _finding_retested(control: _ControlEvidence, task: RemediationTask) -> bool:
    """Whether the record that opened the task is in the evidence; ``ValueError`` if it does not pass."""
    if not task.violation_id:
        return True
    records = control.by_violation.get(task.violation_id, [])
    if any(normalize_event_status(row["status"]) not in PASS_STATUSES for row in records):
        raise ValueError("the record that failed was collected again but does not pass")
    return bool(records)


@generation_reader
def retest_tasks(
    lake: Path, tasks: list[RemediationTask], *, tenant_id: str, now: datetime | None = None
) -> list[tuple[RemediationTask, str | None]]:
    """Pair each task with ``None`` when fresh evidence passes, or why it does not.

    Read-only: closing a task stays with :func:`verify_task` and its reviewer.
    """
    retest = _load_retest(lake, tenant_id=tenant_id, moment=now or datetime.now(UTC))
    results: list[tuple[RemediationTask, str | None]] = []
    for task in tasks:
        try:
            if not _finding_retested(_passing_evidence(retest, task), task):
                raise ValueError(FINDING_NOT_RETESTED)
        except ValueError as exc:
            results.append((task, str(exc)))
        else:
            results.append((task, None))
    return results


@generation_reader
def verify_task(
    session: Session,
    lake: Path,
    *,
    tenant_id: str,
    task_id: str,
    reviewer_id: str,
    reviewer: str,
    note: str = "",
    now: datetime | None = None,
) -> RemediationTask:
    """Close a task on fresh passing evidence.

    A finding whose record is gone (a retired asset, say) needs the reviewer's
    ``note``, and the receipt says that finding itself was not retested.
    """
    task = remediation.get_task(session, tenant_id=tenant_id, task_id=task_id)
    if task is None or not task.control_id:
        raise ValueError("verification requires a task with a control in this tenant")
    if not reviewer_id or not reviewer:
        raise ValueError("verification requires an authenticated reviewer")
    if task.authority_history is None:
        raise ValueError("historical task authority is unavailable; create a new task for an independent retest")
    actors = identity_aliases(session, tenant_id, reviewer) | identity_aliases(session, tenant_id, reviewer_id)
    implementers = set(json.loads(task.authority_history))
    implementers.update(identity_aliases(session, tenant_id, task.created_by))
    implementers.update(identity_aliases(session, tenant_id, task.owner))
    if (actors - {""}) & implementers:
        raise ValueError("verification requires an independent reviewer, not the creator or owner")
    note = remediation.clean_resolution_note(note)
    moment = now or datetime.now(UTC)
    retest = _load_retest(lake, tenant_id=tenant_id, moment=moment)
    control = _passing_evidence(retest, task)
    finding_retested = _finding_retested(control, task)
    if not finding_retested and not note:
        raise ValueError(f"{FINDING_NOT_RETESTED}; add a note saying why, for example that the asset was removed")
    receipt = {
        "verified_at": moment.isoformat(),
        "verified_by": reviewer,
        "reviewer_id": reviewer_id,
        "tenant_id": tenant_id,
        "control_id": task.control_id,
        "generation": retest.identity,
        "scope": "observed_assets",
        "finding_retested": finding_retested,
        "assessment_hash": retest.posture["assessment_hash"],
        "evidence": [{"event_id": row["event_id"], "raw_sha256": row["raw_sha256"]} for row in control.evidence],
    }
    previous_history = task.verification_history
    history = json.loads(previous_history or "[]")
    history.append(receipt)
    result = session.execute(
        update(RemediationTask)
        .where(
            RemediationTask.id == task.id,
            RemediationTask.tenant_id == tenant_id,
            RemediationTask.verification_history == previous_history,
            RemediationTask.updated_at == task.updated_at,
            RemediationTask.authority_history == task.authority_history,
        )
        .values(
            verification_history=json.dumps(history, sort_keys=True),
            status="resolved",
            resolution_note=note,
            resolved_at=moment,
            updated_at=moment,
        )
        .returning(RemediationTask.id)
    )
    if result.scalar_one_or_none() is None:
        raise ValueError("task changed during verification; reload it before retrying")
    session.refresh(task)
    return task


def reconcile_published_tasks(lake: Path, *, tenant_id: str) -> int:
    """Reopen verified tasks after a newly published failing control result.

    Called after publication only when an application database already exists,
    or in hosted mode with an explicitly configured external database.
    """

    from sqlalchemy import select

    from security_lakehouse.db.base import create_engine_for, session_factory, session_scope

    root = lake.parent.parent if lake.parent.name == "tenants" else lake
    if not application_database_configured(root):
        return 0
    failures = {r["control_id"] for r in read_jsonl(lake / "gold/control_posture.jsonl") if r.get("status") == "fail"}
    if not failures:
        return 0
    from security_lakehouse.db.migrate import require_head

    require_head(root)
    engine = create_engine_for(root)
    try:
        with session_scope(session_factory(engine)) as session:
            tasks = session.scalars(
                select(RemediationTask).where(
                    RemediationTask.tenant_id == tenant_id,
                    RemediationTask.status == "resolved",
                    RemediationTask.control_id.in_(failures),
                )
            ).all()
            for task in tasks:
                task.status = "open"
                task.resolved_at = None
                task.updated_at = datetime.now(UTC)
                task.resolution_note = "Reopened: a newly published assessment reports a control regression. Prior verification receipts are retained."
            return len(tasks)
    finally:
        engine.dispose()
