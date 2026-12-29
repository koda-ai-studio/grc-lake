"""Review candidates exercise the evaluator in isolation, never the shipped catalog."""

import csv
import json
from pathlib import Path

from security_lakehouse.ccf_contracts import evidence_contract_inventory
from security_lakehouse.ccf_evaluation import evaluate_safeguards
from test_ccf_operational_assessment import normalized


def test_family_candidates_cover_inventory_and_block_incomplete_evidence():
    reviews = Path(__file__).resolve().parents[1] / "docs/reviews"
    detailed = json.loads((reviews / "soc2-contract-drafts.json").read_text(encoding="utf-8"))["drafts"]
    with (reviews / "family-contract-candidates.csv").open(encoding="utf-8", newline="") as stream:
        candidates = list(csv.DictReader(stream))
    inventory = {r["safeguard_id"]: r for r in evidence_contract_inventory()["safeguards"]}
    # Each untyped safeguard has exactly one draft: a detailed SOC 2 one or a worksheet row.
    assert sorted(c["safeguard_id"] for c in [*candidates, *detailed]) == sorted(inventory)
    for c in candidates:
        sid = c["safeguard_id"]
        asset = c["asset_type"]
        assert asset in inventory[sid]["asset_types"], sid
        assert c["definition_digest"] == inventory[sid]["definition_digest"], sid
        types = [c["first_evidence_type"], c["second_evidence_type"]]
        assert len(set(types)) == 2 and all(types)
        definition = {
            "safeguard_id": sid,
            "asset_types": [asset],
            "title": inventory[sid]["title"],
            "required_evidence_types": types,
            "evaluation_rule": inventory[sid]["evaluation_rule"],
            "satisfies": [],
        }
        _exercise_candidate(definition)


def _exercise_candidate(definition):
    sid = definition["safeguard_id"]
    first, second = definition["required_evidence_types"]

    def event(kind, status="pass"):
        return normalized(
            bindings=[sid],
            asset_type=definition["asset_types"][0],
            event_id=kind,
            event_type=kind,
            evidence_types=[kind],
            status=status,
            severity="high" if status == "open" else "info",
            severity_score=4 if status == "open" else 0,
        )

    def verdict(*rows):
        result = evaluate_safeguards(list(rows), {"safeguards": [definition]}, {})
        return result["safeguards"][0]["status"]

    assert verdict(event(first), event(second)) == "pass", sid
    assert verdict(event(first)) == "not_evaluated", sid
    assert verdict(event(first), event("unrelated", "open")) == "not_evaluated", sid
    assert verdict(event(first), event(second, "not_evaluated")) == "not_evaluated", sid
    assert verdict(event(first), event(second, "observed")) == "not_evaluated", sid
    assert verdict(event(first, "open"), event(second, "not_evaluated")) == "fail", sid
    assert verdict(*(dict(event(t), asset_type="unrelated") for t in (first, second))) == "not_evaluated", sid
