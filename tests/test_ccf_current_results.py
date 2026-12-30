"""Framework results stop passing when their evidence expires, without a pipeline run."""

import gc
import json
from datetime import UTC, datetime, timedelta

import pytest

from security_lakehouse import api_legacy, api_v1, assessment, current_results, io, pipeline
from security_lakehouse.agents.tools import load_evidence_gaps
from security_lakehouse.audit_readiness import _control_test_counts
from security_lakehouse.cli import main
from security_lakehouse.evidence_freshness import build_evidence_freshness, refresh_record
from security_lakehouse.framework_detail import build_framework_detail
from security_lakehouse.framework_report import build_framework_report
from security_lakehouse.generations import active_generation, verify_generation
from security_lakehouse.graph import build_compliance_graph, build_repository_graph
from security_lakehouse.ingestion_metrics import build_eval_accuracy
from security_lakehouse.investigation_graph import investigation_graph
from security_lakehouse.io import read_jsonl, write_jsonl
from security_lakehouse.oscal import build_assessment_results
from security_lakehouse.programs import load_program_catalog
from security_lakehouse.server_app import _public_trust_summary
from security_lakehouse.workflows import _check_control_pass

CONTROL = "NIST-800-53-AC-10"
SAFEGUARD = "SG-NIST53-AC-10"
FRAMEWORK = "nist-800-53-rev5"
NOW = datetime.now(UTC)
DAY = timedelta(days=1)


def record(event_id="review-1", *, days_old=370, asset="role-1", asset_type="iam_role", **overrides):
    performed = (NOW - days_old * DAY).isoformat()
    return {
        "event_id": event_id,
        "tenant_id": "account-1",
        "event_time": performed,
        "source": "imported-reviews",
        "event_type": "nist53_ac_10_assessment",
        "entity": {"asset_id": asset, "asset_type": asset_type},
        "severity": "info",
        "status": "pass",
        "controls": [CONTROL],
        "safeguard_ids": [SAFEGUARD],
        "evidence": {"uri": f"fixture://{event_id}", "collected_at": performed},
        **overrides,
    }


@pytest.fixture
def evaluate(tmp_path, monkeypatch):
    """Run the pipeline as it would have run ``days_ago``; every read below uses the real clock."""

    def run(rows, *, days_ago=10):
        moment = NOW - days_ago * DAY

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment

        raw, lake = tmp_path / "raw.jsonl", tmp_path / "lake"
        write_jsonl(raw, rows)
        with monkeypatch.context() as past:
            past.setattr(pipeline, "datetime", Clock)
            past.setattr(assessment, "_utcnow", lambda: moment)
            pipeline.run_pipeline(raw, lake, tenant_id="platform")
        return lake

    return run


def _get(lake, path, **params):
    status, body = api_v1.handle_get(path, {key: [value] for key, value in params.items()}, lake)
    assert status == 200, body
    return body["data"]


def _only(rows, **match):
    (row,) = [row for row in rows if all(row.get(key) == value for key, value in match.items())]
    return row


def _props(finding):
    return {prop["name"]: prop["value"] for prop in finding["props"]}


def _oscal_finding(lake, **kwargs):
    document = build_assessment_results(lake, **kwargs)["assessment-results"]
    (finding,) = [f for f in document["results"][0]["findings"] if _props(f)["trustops-control-id"] == CONTROL]
    return finding


def _oscal_status(lake, **kwargs):
    return _props(_oscal_finding(lake, **kwargs))["trustops-ccf-status"]


def views(lake, capsys):
    """The framework result of one requirement as every live view reports it."""
    assert main(["assessment", "status", "--lake", str(lake), "--format", "summary"]) == 0
    cli_attested = "Framework  1 attested" in capsys.readouterr().out
    share = _public_trust_summary(lake, {"sensitivity_ceiling": "internal"})
    shared = _only(share["frameworks"], framework_id=FRAMEWORK)["attested_pass_count"]
    investigation = {node["id"]: node for node in investigation_graph(lake, root="control:" + CONTROL)["nodes"]}
    return {
        "controls": _only(_get(lake, "/api/v1/controls"), control_id=CONTROL)["ccf_status"],
        "control tests": _only(_get(lake, "/api/v1/control-tests"), control_id=CONTROL)["ccf_status"],
        "assessment": _only(_get(lake, "/api/v1/ccf/assessment")["requirements"], control_id=CONTROL)["status"],
        "safeguard": _only(_get(lake, "/api/v1/ccf/assessment")["safeguards"], safeguard_id=SAFEGUARD)["status"],
        "asset results": _get(lake, "/api/v1/ccf/asset-results", safeguard_id=SAFEGUARD)[0]["status"],
        "requirement gaps": _get(lake, "/api/v1/ccf/requirement-gaps", control_id=CONTROL)[0]["status"],
        "framework detail": _only(build_framework_detail(FRAMEWORK, lake)["controls"], control_id=CONTROL)[
            "ccf_status"
        ],
        "graph": _only(build_compliance_graph(lake)["nodes"], id="control:" + CONTROL)["ccf_status"],
        "investigation": investigation["control:" + CONTROL]["ccf_status"],
        "investigation safeguard": investigation["safeguard:" + SAFEGUARD]["status"],
        "oscal": _oscal_status(lake),
        "cli": "pass" if cli_attested else "stale",
        "trust share": "pass" if shared == 1 else "stale",
    }


def control_views(lake, capsys):
    """One control's status, and its test result, as every live view reports them."""
    capsys.readouterr()
    assert main(["assessment", "tests", "--lake", str(lake)]) == 0
    cli = json.loads(capsys.readouterr().out)["control_tests"]
    detail = _only(build_framework_detail(FRAMEWORK, lake)["controls"], control_id=CONTROL)
    graph = _only(build_compliance_graph(lake)["nodes"], id="control:" + CONTROL)
    investigation = _only(investigation_graph(lake, root="control:" + CONTROL)["nodes"], id="control:" + CONTROL)
    legacy_controls = api_legacy.handle_get("/api/controls", {}, lake)[1]["controls"]
    legacy_tests = api_legacy.handle_get("/api/control-tests", {}, lake)[1]["control_tests"]
    findings = build_assessment_results(lake)["assessment-results"]["results"][0]["findings"]
    (title,) = [row["title"] for row in findings if row["title"].startswith(CONTROL + " ")]
    statuses = {
        "controls": _only(_get(lake, "/api/v1/controls"), control_id=CONTROL)["status"],
        "legacy controls": _only(legacy_controls, control_id=CONTROL)["status"],
        "framework detail": detail["posture"]["status"],
        "graph": graph["posture_status"],
        "investigation": investigation["posture_status"],
        "oscal": title.rsplit(" ", 1)[-1],
    }
    counts, accuracy = _control_test_counts(lake), build_eval_accuracy(lake)
    results = {
        "control tests": _only(_get(lake, "/api/v1/control-tests"), control_id=CONTROL)["result"],
        "filtered": _get(lake, "/api/v1/control-tests", control_id=CONTROL)[0]["result"],
        "sorted": _only(_get(lake, "/api/v1/control-tests", sort="control_id"), control_id=CONTROL)["result"],
        "legacy tests": _only(legacy_tests, control_id=CONTROL)["result"],
        "framework detail": detail["test"]["result"],
        "graph": graph["status"],
        "investigation": investigation["status"],
        "workflow check": _check_control_pass(lake, {"control_id": CONTROL})["result"],
        "cli": _only(cli, control_id=CONTROL)["result"],
        "audit readiness": "pass" if counts["passing"] == 1 else "needs_evidence",
        "accuracy": "pass" if accuracy["passing"] == 1 else "needs_evidence",
        "agent gaps": "needs_evidence" if load_evidence_gaps(lake, role="admin") else "pass",
    }
    return statuses, results


def test_every_view_reports_stale_once_evidence_expires_without_a_pipeline_run(evaluate, capsys):
    lake = evaluate([record()])
    sealed = json.loads((lake / "gold/ccf_assessment.json").read_text())
    assert _only(sealed["requirements"], control_id=CONTROL)["status"] == "pass"
    generation = active_generation(lake)
    before = (generation / "generation.json").read_bytes()

    assert CONTROL in assessment.build_current_posture(lake)["stale_controls"]
    results = views(lake, capsys)
    assert results == dict.fromkeys(results, "stale")

    assert active_generation(lake) == generation
    assert (generation / "generation.json").read_bytes() == before
    verify_generation(generation)


def test_every_view_still_passes_while_evidence_is_current(evaluate, capsys):
    lake = evaluate([record(days_old=300)])
    assert set(views(lake, capsys).values()) == {"pass"}


def test_control_statuses_and_test_results_expire_without_a_pipeline_run(evaluate, capsys):
    lake = evaluate([record()])
    assert _only(read_jsonl(lake / "gold/control_posture.jsonl"), control_id=CONTROL)["status"] == "pass"
    assert _only(read_jsonl(lake / "gold/control_tests.jsonl"), control_id=CONTROL)["result"] == "pass"
    generation = active_generation(lake)

    statuses, results = control_views(lake, capsys)
    assert statuses == dict.fromkeys(statuses, "stale")
    assert results == dict.fromkeys(results, "needs_evidence")

    test = _only(_get(lake, "/api/v1/control-tests"), control_id=CONTROL)
    assert (test["freshness_status"], test["status"]) == ("stale", "collecting")
    node = _only(investigation_graph(lake, root="control:" + CONTROL)["nodes"], id="control:" + CONTROL)
    full = _only(build_compliance_graph(lake)["nodes"], id="control:" + CONTROL)
    fields = ("stale_evidence_types", "missing_evidence_types")
    assert [node[key] for key in fields] == [full[key] for key in fields]
    assert active_generation(lake) == generation
    verify_generation(generation)


@pytest.mark.parametrize(
    "rows", [[record(days_old=300)], [record("old", days_old=370), record("new", days_old=100)]], ids=["one", "newer"]
)
def test_control_results_still_pass_while_current_evidence_supports_them(evaluate, capsys, rows):
    statuses, results = control_views(evaluate(rows), capsys)
    assert set(statuses.values()) | set(results.values()) == {"pass"}


def test_reevaluated_control_rows_equal_a_run_at_that_time(evaluate, monkeypatch):
    rows = [
        record("old", days_old=370),
        record("new", days_old=100, asset="role-2"),
        record("open", days_old=370, asset="role-3", controls=["NIST-800-53-AC-11"], safeguard_ids=[], status="fail"),
        record(
            "cloud", days_old=12, source="aws", event_type="cloud.config", safeguard_ids=[], controls=["SOC2-CC7.1"]
        ),
        record("other", days_old=12, event_type="cloud.config", safeguard_ids=[], controls=["SOC2-CC6.1"]),
    ]
    lake = evaluate(rows)
    moment = current_results.reevaluation_time(lake)
    reevaluated = [current_results.current_control_posture(lake), current_results.current_control_tests(lake)]
    rerun = evaluate(rows, days_ago=(NOW - moment) / DAY)
    expected = [read_jsonl(rerun / f"gold/{name}.jsonl") for name in ("control_posture", "control_tests")]
    assert reevaluated == expected


def test_a_failed_control_stays_failed_after_its_evidence_expires(evaluate):
    lake = evaluate([record(status="fail")])
    assert _only(_get(lake, "/api/v1/controls"), control_id=CONTROL)["status"] == "fail"
    assert _only(_get(lake, "/api/v1/control-tests"), control_id=CONTROL)["result"] == "fail"


def test_control_test_pages_and_filters_use_the_reevaluated_rows(evaluate):
    others = ["NIST-800-53-AC-11", "NIST-800-53-AC-12"]
    lake = evaluate([record(), *(record(c, days_old=100, controls=[c], safeguard_ids=[]) for c in others)])
    rows = _get(lake, "/api/v1/control-tests")
    paged = [_get(lake, "/api/v1/control-tests", limit="1", offset=str(n))[0] for n in range(3)]
    assert paged == rows
    assert _get(lake, "/api/v1/control-tests", result="pass") == [row for row in rows if row["result"] == "pass"]
    assert CONTROL not in {row["control_id"] for row in _get(lake, "/api/v1/control-tests", result="pass")}


def test_program_tests_and_stored_freshness_share_one_default_limit():
    """Stored records decide when controls are judged again, so a program limit of its own would be missed."""
    (stored,) = build_evidence_freshness([{**record(), "event_type": "cloud.config"}], connectors={})
    assert {program["default_freshness_days"] * 24 * 60 for program in load_program_catalog()["programs"]} == {
        stored["freshness_slo_minutes"]
    }


def test_a_newer_current_record_keeps_the_pass_after_an_older_one_expires(evaluate, capsys):
    lake = evaluate([record("old", days_old=370), record("new", days_old=100)])
    freshness = {row["event_id"]: row["status"] for row in _get(lake, "/api/v1/evidence/freshness")}
    assert freshness == {"old": "stale", "new": "fresh"}
    assert set(views(lake, capsys).values()) == {"pass"}


def test_another_asset_cannot_keep_an_expired_asset_passing(evaluate):
    lake = evaluate([record("old", days_old=370), record("new", days_old=100, asset="role-2")])
    assert _only(_get(lake, "/api/v1/controls"), control_id=CONTROL)["ccf_status"] == "stale"
    assert [row["asset_id"] for row in _get(lake, "/api/v1/ccf/asset-results", status="stale")] == ["role-1"]


def test_a_failure_stays_a_failure_after_its_evidence_expires(evaluate):
    lake = evaluate([record(status="fail")])
    assert _only(_get(lake, "/api/v1/controls"), control_id=CONTROL)["ccf_status"] == "fail"


def test_evidence_freshness_views_agree_with_posture_after_expiry(evaluate, capsys):
    lake = evaluate([record("old", days_old=370), record("new", days_old=100, asset="role-2")])
    posture = assessment.build_current_posture(lake)["evidence_freshness"]
    assert posture["stale_count"] == 1

    rows = _get(lake, "/api/v1/evidence/freshness", status="stale")
    assert [row["event_id"] for row in rows] == ["old"]
    assert "exceeded the 366 day validity period" in rows[0]["reason"]
    assert _get(lake, "/api/v1/ingestion/status")["summary"]["stale_evidence"] == 1
    graph = {n["evidence_id"]: n for n in build_compliance_graph(lake)["nodes"] if n["kind"] == "evidence_type"}
    assert {key: node["freshness_status"] for key, node in graph.items()} == {"old": "stale", "new": "fresh"}
    nodes = investigation_graph(lake, root="control:" + CONTROL)["nodes"]
    assert {n["evidence_id"]: n["freshness_status"] for n in nodes if n["kind"] == "evidence_type"} == {
        "old": "stale",
        "new": "fresh",
    }
    detail = _only(build_framework_detail(FRAMEWORK, lake)["controls"], control_id=CONTROL)
    assert detail["evidence"]["freshness"] == {"fresh": 1, "stale": 1, "expired": 0}
    capsys.readouterr()
    assert main(["assessment", "stale-evidence", "--lake", str(lake)]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1


def test_repository_graph_agrees_after_expiry(evaluate):
    lake = evaluate([record(asset="repo-1", asset_type="repository", event_type="repository.audit")])
    evidence = _only(build_repository_graph(lake)["nodes"], kind="evidence")
    assert evidence["freshness_status"] == "expired"


def test_frozen_reads_keep_the_result_of_their_own_time(evaluate, monkeypatch):
    lake = evaluate([record()])
    with monkeypatch.context() as past:
        past.setattr(assessment, "_utcnow", lambda: NOW - 10 * DAY)
        snapshot = assessment.write_assessment_snapshot(lake)
    assert _oscal_status(lake, snapshot_id=snapshot.stem) == "pass"
    report = build_framework_report(lake, tenant_id="platform", framework_ids=[FRAMEWORK])
    assert _only(report["requirements"], control_id=CONTROL)["status"] == "pass"
    assert _oscal_status(lake) == "stale"


def test_snapshot_taken_after_expiry_does_not_freeze_or_export_a_pass(evaluate):
    lake = evaluate([record()])
    snapshot = assessment.write_assessment_snapshot(lake)
    frozen = json.loads(snapshot.read_text(encoding="utf-8"))
    assert CONTROL in frozen["stale_controls"]
    assert _only(frozen["control_posture"], control_id=CONTROL)["status"] == "stale"
    finding = _oscal_finding(lake, snapshot_id=snapshot.stem)
    assert finding["target"]["status"]["state"] == "not-satisfied"
    assert _props(finding)["trustops-status"] == "stale"
    assert _props(finding)["trustops-ccf-status"] == "stale"


def test_export_of_an_older_snapshot_withholds_a_pass_it_recorded_as_stale(evaluate, monkeypatch):
    lake = evaluate([record()])
    sealed = io.read_jsonl(lake / "gold" / "control_posture.jsonl")
    with monkeypatch.context() as released:
        released.setattr(assessment, "current_control_posture", lambda _lake: sealed)
        snapshot = assessment.write_assessment_snapshot(lake)
    finding = _oscal_finding(lake, snapshot_id=snapshot.stem)
    assert finding["target"]["status"]["state"] == "not-satisfied"
    assert _props(finding)["trustops-status"] == "stale"


def test_reads_reuse_one_evaluation_until_evidence_changes_status(evaluate, monkeypatch):
    lake = evaluate([record("old", days_old=370), record("new", days_old=360)])
    # Identify files by content throughout: a slow run would otherwise cross into stat identity and evaluate once more.
    monkeypatch.setattr(io, "_RACY_TIMESTAMP_WINDOW_NS", 10**18)
    clock = {"now": NOW}
    monkeypatch.setattr(current_results, "_utcnow", lambda: clock["now"])
    moments = []
    original = current_results._evaluate

    def counted(lake, moment):
        moments.append(moment)
        return original(lake, moment)

    monkeypatch.setattr(current_results, "_evaluate", counted)

    def status():
        return _only(_get(lake, "/api/v1/controls"), control_id=CONTROL)["ccf_status"]

    clock["now"] = NOW - 9 * DAY
    assert (status(), moments) == ("pass", [])
    clock["now"] = NOW
    assert (status(), status()) == ("pass", "pass")
    clock["now"] = NOW + 5 * DAY
    assert (status(), len(moments)) == ("pass", 1)
    clock["now"] = NOW + 7 * DAY
    assert (status(), status(), len(moments)) == ("stale", "stale", 2)


def test_a_replaced_evaluation_leaves_no_file_behind(evaluate):
    lake = evaluate([record()])
    current = current_results.current_assessment(lake)
    directory = current.path.parent
    assert directory.stat().st_mode & 0o077 == 0
    current_results._ASSESSMENTS.clear()
    del current
    gc.collect()
    assert not directory.exists()


def test_a_lake_without_its_catalogs_withholds_expired_passes(evaluate, tmp_path):
    lake = evaluate([record()])
    copy = tmp_path / "older"
    gold = [f"gold/{name}" for name in ("ccf_assessment.json", "evidence_freshness.jsonl")]
    gold += ["gold/control_posture.jsonl", "gold/control_tests.jsonl"]
    for relative in (*gold, "silver/normalized_events.jsonl"):
        (copy / relative).parent.mkdir(parents=True, exist_ok=True)
        (copy / relative).write_bytes((lake / relative).read_bytes())
    requirement = _only(_get(copy, "/api/v1/ccf/assessment")["requirements"], control_id=CONTROL)
    assert requirement["status"] == "not_evaluated"
    (row,) = _get(copy, "/api/v1/ccf/asset-results", safeguard_id=SAFEGUARD)
    assert row["status"] == "not_evaluated"
    assert "run the pipeline" in row["reasons"][-1]
    control = _only(_get(copy, "/api/v1/controls"), control_id=CONTROL)
    assert control["status"] == "not_evaluated"
    assert "run the pipeline" in control["rule_reasons"][-1]
    test = _only(_get(copy, "/api/v1/control-tests"), control_id=CONTROL)
    assert (test["result"], test["status"]) == ("needs_evidence", "collecting")
    assert "run the pipeline" in test["next_action"]


def test_oscal_findings_get_new_identities_when_expiry_changes_them(evaluate, monkeypatch):
    lake = evaluate([record()])
    monkeypatch.setattr(current_results, "_utcnow", lambda: NOW - 9 * DAY)
    before = build_assessment_results(lake)["assessment-results"]["results"][0]
    monkeypatch.setattr(current_results, "_utcnow", lambda: NOW)
    after = build_assessment_results(lake)["assessment-results"]["results"][0]
    assert before["findings"][0]["uuid"] != after["findings"][0]["uuid"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"event_type": "nist53_ac_10_assessment"},
        {"event_type": "cloud.config"},
        {"event_type": "cloud.config", "source": "aws"},
        {"evidence_ref": ""},
        {"event_type": "cloud.config", "evidence_collected_at": (NOW + DAY).isoformat()},
        {"event_time": (NOW - 300 * DAY).isoformat()},
    ],
)
@pytest.mark.parametrize("later", [timedelta(hours=1), 2 * DAY, 100 * DAY, 400 * DAY, 800 * DAY])
def test_a_refreshed_record_equals_one_evaluated_later(overrides, later):
    row = {
        "event_id": "e",
        "tenant_id": "t",
        "source": "imported-reviews",
        "event_type": "nist53_ac_10_assessment",
        "asset_id": "a",
        "status": "pass",
        "evidence_ref": "fixture://e",
        "event_time": NOW.isoformat(),
        "evidence_collected_at": NOW.isoformat(),
        **overrides,
    }
    (stored,) = build_evidence_freshness([row], now=NOW)
    (expected,) = build_evidence_freshness([row], now=NOW + later)
    refreshed = refresh_record(stored, NOW + later)
    if expected["status"] == "missing":
        expected["evaluated_at"] = stored["evaluated_at"]
    assert refreshed == expected
