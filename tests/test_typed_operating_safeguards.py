"""Connector verdicts reach narrow safeguards without approving any framework mapping."""

import json
from pathlib import Path

import pytest

from security_lakehouse.connector_runner import CONNECTOR_RAW_FILE, run_connector_sync
from security_lakehouse.connector_state import append_config_event
from security_lakehouse.generations import active_generation
from security_lakehouse.io import read_json, read_jsonl
from security_lakehouse.lake_mapping import map_rows, resolve_mapping_ref, unevaluable_safeguards
from security_lakehouse.pipeline import run_pipeline
from security_lakehouse.safeguards import load_safeguards, validate_safeguards

FIXTURES = Path(__file__).parent / "fixtures"
MFA = "SG-MFAENROLLMENT-001"
SIGN_IN = "SG-MFASIGNIN-001"
VULNERABILITY = "SG-VULNFINDINGS-001"
BRANCH = "SG-BRANCHAPPROVAL-001"
CONFIG = "SG-CONFIGCHECK-001"
TYPED = {MFA, SIGN_IN, VULNERABILITY, BRANCH, CONFIG}


def _assess(lake: Path) -> dict:
    return read_json(lake / "gold/ccf_assessment.json")


def _status(assessment: dict, safeguard_id: str) -> str:
    return next(row["status"] for row in assessment["safeguards"] if row["safeguard_id"] == safeguard_id)


def _assets(assessment: dict, safeguard_id: str) -> dict[str, str]:
    return {
        row["asset_id"]: row["status"] for row in assessment["asset_results"] if row["safeguard_id"] == safeguard_id
    }


@pytest.mark.parametrize(
    "connector_id,fixture,safeguard_id",
    [
        ("okta-identity", "okta", MFA),
        ("google-workspace-identity", "google_workspace", MFA),
        ("aws-posture", "aws", MFA),
        ("aws-posture", "aws", CONFIG),
        ("gcp-posture", "gcp", CONFIG),
        ("azure-posture", "azure_defender", CONFIG),
        ("snyk-vulnerabilities", "snyk", VULNERABILITY),
        ("github-security", "github-governance", BRANCH),
    ],
)
def test_connector_fixture_reaches_a_typed_verdict(tmp_path, connector_id, fixture, safeguard_id):
    lake = tmp_path / "lake"
    options = {"repo": "acme/widgets"} if connector_id == "github-security" else {}
    append_config_event(lake, connector_id=connector_id, state="enabled", actor="fixture-reviewer", options=options)
    assert run_connector_sync(lake, connector_id=connector_id, fixture_dir=FIXTURES / fixture).result == "ok"
    bound = [row for row in read_jsonl(lake / CONNECTOR_RAW_FILE) if safeguard_id in row.get("safeguard_ids", [])]
    assert bound
    outcomes = {row["entity"]["asset_id"]: set() for row in bound}
    for row in bound:
        outcomes[row["entity"]["asset_id"]].add(row["status"])
    results = _assets(_assess(lake), safeguard_id)
    assert set(results) == set(outcomes)
    for asset_id, statuses in outcomes.items():
        expected = "fail" if "open" in statuses else "pass" if statuses == {"pass"} else "not_evaluated"
        assert results[asset_id] == expected, asset_id
    assert set(results.values()) & {"pass", "fail"}


def _ocsf(class_uid: int, **fields: object) -> dict:
    return {
        "class_uid": class_uid,
        "metadata": {"uid": "record-1", "version": "1.1.0"},
        "cloud": {"account": {"uid": "111122223333"}},
        **fields,
    }


def _run_ocsf(tmp_path: Path, preset: str, *rows: dict) -> dict:
    from security_lakehouse.models import utc_iso
    from security_lakehouse.timeutil import utc_now

    now = utc_now()
    spec = resolve_mapping_ref({"preset": f"ocsf/{preset}", "source": {"table": "t"}})
    result = map_rows(spec, [{**row, "time_dt": utc_iso(now)} for row in rows], collected_at=now, tenant_id="tenant-1")
    assert result.errors == []
    assert not TYPED & {row["safeguard_id"] for row in unevaluable_safeguards(result.events)}
    raw = tmp_path / "raw.jsonl"
    raw.write_text("".join(json.dumps(event) + "\n" for event in result.events), encoding="utf-8")
    run_pipeline(raw, tmp_path / "lake", tenant_id="tenant-1")
    return read_json((active_generation(tmp_path / "lake") or tmp_path / "lake") / "gold/ccf_assessment.json")


def _vulnerability(status_id: int) -> dict:
    return _ocsf(
        2002,
        severity_id=5,
        status_id=status_id,
        finding_info={"uid": "finding-1"},
        resource={"type": "AwsEc2Instance", "uid": "i-1"},
    )


def _logon_row(recorded: bool | None, user: str = "u-1") -> dict:
    row = _ocsf(3002, activity_id=1, status_id=1, user={"uid": user, "name": user}, src_endpoint={"ip": "192.0.2.10"})
    return row if recorded is None else {**row, "is_mfa": recorded}


@pytest.mark.parametrize("status_id,expected", [(1, "fail"), (4, "pass")])
def test_ocsf_vulnerability_state_determines_the_verdict(tmp_path, status_id, expected):
    assert _status(_run_ocsf(tmp_path, "vulnerability_finding", _vulnerability(status_id)), VULNERABILITY) == expected


@pytest.mark.parametrize("recorded,expected", [(True, "pass"), (False, "fail"), (None, "not_evaluated")])
def test_ocsf_sign_in_requires_an_explicit_mfa_value(tmp_path, recorded, expected):
    assert _status(_run_ocsf(tmp_path, "authentication", _logon_row(recorded)), SIGN_IN) == expected


def test_a_user_without_evaluated_sign_ins_blocks_the_population_pass(tmp_path):
    assessment = _run_ocsf(tmp_path, "authentication", _logon_row(True), _logon_row(None, "u-2"))
    assert _status(assessment, SIGN_IN) == "not_evaluated"


@pytest.mark.parametrize("status_id,expected", [(1, "pass"), (3, "fail")])
def test_ocsf_compliance_check_determines_the_verdict(tmp_path, status_id, expected):
    row = _ocsf(
        2003,
        severity_id=4,
        finding_info={"uid": "check-1"},
        compliance={"status_id": status_id},
        resource={"type": "AwsEc2Instance", "uid": "i-1"},
    )
    assert _status(_run_ocsf(tmp_path, "compliance_finding", row), CONFIG) == expected


def test_typed_safeguards_never_approve_a_requirement(tmp_path):
    definitions = {row["safeguard_id"]: row for row in load_safeguards()["safeguards"] if row["safeguard_id"] in TYPED}
    assert set(definitions) == TYPED
    for definition in definitions.values():
        assert len(definition["required_evidence_types"]) == 1
        for member in definition["satisfies"]:
            assert member["review_status"] == "proposed"
            assert "maintainer_review_ref" not in member
    assessment = _run_ocsf(tmp_path, "authentication", _logon_row(True))
    assert _status(assessment, SIGN_IN) == "pass"
    controls = {member["control_id"] for member in definitions[SIGN_IN]["satisfies"]}
    assert not [r for r in assessment["requirements"] if r["control_id"] in controls and r["status"] == "pass"]


def test_observed_sign_ins_support_requirements_without_counting_toward_them(tmp_path):
    """Recorded MFA shows neither enforcement nor account privilege, even once reviewed."""
    payload = load_safeguards()
    [sign_in] = [row for row in payload["safeguards"] if row["safeguard_id"] == SIGN_IN]
    assert {member["control_id"]: member["role"] for member in sign_in["satisfies"]} == {
        "NIST-800-53-IA-2.2": "supporting",
        "NIST-800-53-IA-2.1": "supporting",
        "SOC2-CC6.1": "supporting",
        "ISO27001-A.8.5": "supporting",
    }
    assessment = _run_ocsf(tmp_path, "authentication", _logon_row(True))
    [requirement] = [row for row in assessment["requirements"] if row["control_id"] == "SOC2-CC6.1"]
    assert SIGN_IN in {row["safeguard_id"] for row in requirement["contextual_mappings"]}
    assert SIGN_IN not in requirement["reviewed_safeguard_ids"]


@pytest.mark.parametrize(
    "safeguard_id,controls",
    [
        ("SG-VULNFINDINGS-001", {"NIST-800-53-SI-2", "NIST-800-53-RA-5", "SOC2-CC7.1", "ISO27001-A.8.8"}),
        ("SG-CONFIGCHECK-001", {"NIST-800-53-CM-6"}),
    ],
)
def test_provider_findings_support_requirements_without_claiming_them(safeguard_id, controls):
    """Open or closed findings and single checks show neither process, deadlines nor an approved baseline."""
    [definition] = [row for row in load_safeguards()["safeguards"] if row["safeguard_id"] == safeguard_id]
    assert {member["control_id"]: member["role"] for member in definition["satisfies"]} == dict.fromkeys(
        controls, "supporting"
    )


@pytest.mark.parametrize("roles,valid", [(("supporting", "inherited"), True), (("supporting", "equivalent"), False)])
def test_only_a_safeguard_that_claims_no_requirement_may_omit_a_primary(roles, valid):
    payload = json.loads(json.dumps(load_safeguards()))
    [sign_in] = [row for row in payload["safeguards"] if row["safeguard_id"] == SIGN_IN]
    sign_in["satisfies"] = [{**m, "role": role} for m, role in zip(sign_in["satisfies"], roles, strict=False)]
    payload["safeguards"] = [sign_in]
    problems = validate_safeguards(payload)
    assert any("exactly one primary" in problem for problem in problems) is not valid
