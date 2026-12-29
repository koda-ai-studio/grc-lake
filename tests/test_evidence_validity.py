"""Imported evidence stays valid for the period its kind declares, counted from when the work was done."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from security_lakehouse.connectors import load_connector_catalog
from security_lakehouse.evidence_freshness import (
    build_evidence_freshness,
    current_evidence_is_stale,
    freshness_status_interval,
    summarize_source_freshness,
)
from security_lakehouse.evidence_validity import load_evidence_validity, validate_evidence_validity, validity_days
from security_lakehouse.io import read_json, write_jsonl
from security_lakehouse.pipeline import _evaluation_dependencies_sha256, _next_freshness_transition, run_pipeline
from security_lakehouse.safeguards import load_safeguards

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def event(kind="review_soc2_cc1_1", *, performed=timedelta(0), collected=timedelta(0), **overrides):
    return {
        "event_id": "evt",
        "tenant_id": "t",
        "source": "imported-records",
        "event_type": kind,
        "asset_id": "service:a",
        "status": "pass",
        "evidence_ref": "fixture://record",
        "event_time": (NOW - performed).isoformat(),
        "evidence_collected_at": (NOW - collected).isoformat(),
        **overrides,
    }


def judge(row, now=NOW):
    (record,) = build_evidence_freshness([row], now=now)
    return record


@pytest.mark.parametrize(
    "kind,days",
    [
        ("review_soc2_cc1_1", 366),
        ("isms_9_2_1_assessment", 366),
        ("nist53_ac_2_assessment", 366),
        ("recovery_completion_assessment", 92),
        ("retention.limit_check", 92),
    ],
)
def test_imported_evidence_is_current_through_its_period_and_stale_after(kind, days):
    fresh = judge(event(kind, performed=days * DAY, collected=days * DAY))
    assert (fresh["status"], fresh["freshness_slo_minutes"]) == ("fresh", days * 1440)
    assert f"{days} day" in fresh["reason"]
    assert judge(event(kind, performed=(days + 1) * DAY, collected=(days + 1) * DAY))["status"] == "stale"


def test_importing_an_old_record_today_does_not_renew_it():
    old = judge(event(performed=400 * DAY))
    assert old["status"] == "stale"
    assert old["age_minutes"] == 400 * 1440
    assert judge(event(performed=800 * DAY))["status"] == "expired"


def test_a_performed_date_after_collection_cannot_extend_the_period():
    assert judge(event(performed=-300 * DAY, collected=367 * DAY))["status"] == "stale"


@pytest.mark.parametrize(
    "kind",
    [
        "configuration.check_result",
        "identity.mfa_enrollment",
        "vulnerability.state",
        "processing.reconciliation",
        "ksi_iam_aam_assessment",
        "azure.security.assessment",
        "unknown_vendor_assessment",
    ],
)
def test_kinds_without_a_period_keep_the_one_day_limit(kind):
    assert validity_days([kind]) is None
    assert judge(event(kind, performed=2 * DAY, collected=2 * DAY))["status"] == "stale"


def test_a_record_with_several_kinds_uses_the_strictest_limit():
    assert validity_days(["review_soc2_cc1_1", "retention.limit_check"]) == 92
    assert validity_days(["review_soc2_cc1_1", "configuration.check_result"]) is None
    assert validity_days([]) is None


@pytest.mark.parametrize("overrides", [{"source": "aws"}, {"connector_id": "conn-1"}])
def test_connector_collected_evidence_keeps_the_connector_limit(overrides):
    record = judge(event(performed=3 * DAY, collected=3 * DAY, **overrides))
    assert record["status"] == "expired"
    assert record["freshness_slo_minutes"] <= 1440


def test_every_status_change_is_scheduled_from_when_the_work_was_done():
    row = event(performed=360 * DAY, collected=10 * DAY)
    record = judge(row)
    since, until = freshness_status_interval([record], NOW)
    assert since == NOW - 10 * DAY
    assert until == NOW + 6 * DAY + timedelta(minutes=1)
    assert judge(row, until - timedelta(seconds=1))["status"] == "fresh"
    assert judge(row, until)["status"] == "stale"
    assert datetime.fromisoformat(_next_freshness_transition([record])) == until


def test_a_source_with_mixed_limits_reports_the_strictest():
    records = build_evidence_freshness([event(), event("cloud.config", event_id="b")], now=NOW)
    for ordered in (records, records[::-1]):
        assert summarize_source_freshness(ordered)[0]["freshness_slo_minutes"] == 1440


def test_only_assessor_records_among_shipped_safeguard_evidence_last_a_year():
    timed, untimed = set(), set()
    for entry in load_safeguards()["safeguards"]:
        for kind in entry.get("required_evidence_types") or []:
            days = validity_days([kind])
            if days is None:
                untimed.add(kind)
                continue
            timed.add(kind)
            if days > 92:
                assert "assessor" in entry["evidence_requirement"].lower(), kind
    assert len(timed) > 1000
    assert not [kind for kind in timed if not kind.startswith("review_") and not kind.endswith("_assessment")]
    assert {kind for kind in untimed if kind.endswith("_assessment")} == {
        "ksi_iam_aam_assessment",
        "ksi_iam_apm_assessment",
    }


def test_shipped_periods_are_valid_and_explained():
    assert validate_evidence_validity() == []
    assert all(row["reason"] for row in load_evidence_validity()["periods"])


@pytest.mark.parametrize(
    "change,message",
    [
        ({"validity_days": 0}, "validity_days"),
        ({"validity_days": 367}, "validity_days"),
        ({"validity_days": True}, "validity_days"),
        ({"reason": " "}, "reason"),
        ({"evidence_types": ["*_assessment"]}, "wildcard"),
        ({"evidence_types": ["a", "a"]}, "more than once"),
        ({"evidence_types": []}, "evidence_types"),
    ],
)
def test_unsafe_period_files_are_rejected(tmp_path, change, message):
    period = {"validity_days": 92, "reason": "Quarterly.", "evidence_types": ["a"], **change}
    path = tmp_path / "validity.json"
    path.write_text(json.dumps({"schema_version": "trustops.evidence_validity.v1", "periods": [period]}))
    assert any(message in error for error in validate_evidence_validity(path))


def test_changing_a_period_changes_the_evaluation_fingerprint(monkeypatch):
    before = _evaluation_dependencies_sha256()
    monkeypatch.setattr(
        "security_lakehouse.evidence_validity.load_evidence_validity", lambda path=None: {"periods": []}
    )
    assert _evaluation_dependencies_sha256() != before


@pytest.mark.parametrize("age,expected", [(300, "pass"), (367, "stale")])
def test_an_annual_assessor_record_supports_its_reviewed_safeguard_for_a_year(tmp_path, age, expected):
    sid = "SG-REVIEW-SOC2-CC1-1"
    row = {
        "event_id": "annual",
        "tenant_id": "audit",
        "event_time": (datetime.now(UTC) - age * DAY).isoformat(),
        "source": "imported-records",
        "event_type": "review_soc2_cc1_1",
        "entity": {"asset_id": "service:a", "asset_type": "service"},
        "severity": "info",
        "status": "pass",
        "controls": ["SOC2-CC1.1"],
        "safeguard_ids": [sid],
        "evidence": {"uri": "fixture://annual", "collected_at": datetime.now(UTC).isoformat()},
    }
    raw = tmp_path / "raw.jsonl"
    write_jsonl(raw, [row])
    run_pipeline(raw, tmp_path / "lake", tenant_id="audit")
    result = read_json(tmp_path / "lake/gold/ccf_assessment.json")
    assert {r["safeguard_id"]: r["status"] for r in result["safeguards"]}[sid] == expected


@pytest.mark.parametrize("old_record_imported_later", [False, True])
def test_importing_review_history_does_not_replace_the_current_review(old_record_imported_later):
    current = event(performed=5 * DAY, collected=(2 if old_record_imported_later else 0) * DAY, event_id="current")
    old = event(performed=400 * DAY, event_id="old")
    records = build_evidence_freshness([old, current], now=NOW)
    assert {row["event_id"]: row["status"] for row in records} == {"old": "stale", "current": "fresh"}
    assert not current_evidence_is_stale(records, required_types=["review_soc2_cc1_1"])
    assert current_evidence_is_stale([row for row in records if row["event_id"] == "old"])


def test_no_connector_collects_an_assessor_record_kind():
    emitted = {kind for row in load_connector_catalog().values() for kind in row["evidence_types"]}
    assert not [kind for kind in emitted if kind.startswith("review_") or validity_days([kind]) == 366]
