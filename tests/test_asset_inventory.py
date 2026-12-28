"""The asset collection names who reported each asset and where to investigate it."""

import json
from http import HTTPStatus
from pathlib import Path

from security_lakehouse.api_v1 import handle_get
from security_lakehouse.fixtures import find_fixture
from security_lakehouse.golden_fixture import GOLDEN_COMPANY
from security_lakehouse.investigation_graph import investigation_graph
from security_lakehouse.pipeline import run_pipeline


def _lake(tmp_path: Path, *observations: dict) -> Path:
    base = json.loads(find_fixture(GOLDEN_COMPANY).raw_path.read_text().splitlines()[0])
    rows = [
        {
            **base,
            "event_id": f"inventory-{index}",
            "source": observation["source"],
            "tenant_id": observation.get("account", "account-a"),
            "entity": {**base["entity"], "asset_id": observation["asset"], "asset_type": observation["type"]},
        }
        for index, observation in enumerate(observations)
    ]
    raw = tmp_path / "raw.jsonl"
    raw.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    run_pipeline(raw, tmp_path / "lake")
    return tmp_path / "lake"


def _assets(lake: Path, **params: str) -> list[dict]:
    status, body = handle_get("/api/v1/assets", {key: [value] for key, value in params.items()}, lake)
    assert status == HTTPStatus.OK
    return body["data"]


def test_an_asset_lists_every_source_that_reported_it(tmp_path):
    lake = _lake(
        tmp_path,
        {"source": "okta", "asset": "shared", "type": "service"},
        {"source": "aws", "asset": "shared", "type": "service"},
        {"source": "okta", "asset": "shared", "type": "service"},
        {"source": "okta", "asset": "other", "type": "service"},
    )
    assert {row["asset_id"]: row["sources"] for row in _assets(lake)} == {
        "shared": ["aws", "okta"],
        "other": ["okta"],
    }
    assert [row["asset_id"] for row in _assets(lake, sources="aws")] == ["shared"]


def test_the_same_asset_id_in_two_accounts_stays_two_assets(tmp_path):
    lake = _lake(
        tmp_path,
        {"source": "aws", "account": "account-a", "asset": "shared", "type": "service"},
        {"source": "okta", "account": "account-b", "asset": "shared", "type": "service"},
    )
    rows = _assets(lake)
    assert {row["source_account_id"]: row["sources"] for row in rows} == {"account-a": ["aws"], "account-b": ["okta"]}
    assert len({row["graph_node_id"] for row in rows}) == 2


def test_an_asset_links_to_its_own_investigation_node(tmp_path):
    lake = _lake(
        tmp_path,
        {"source": "aws", "asset": "a:service", "type": "service"},
        {"source": "github", "asset": "example/repo", "type": "repository"},
    )
    for row in _assets(lake):
        graph = investigation_graph(lake, platform_tenant_id="tenant", root=row["graph_node_id"], view="investigation")
        [node] = [node for node in graph["nodes"] if node["id"] == row["graph_node_id"]]
        assert (node["asset_id"], node["source_account_id"]) == (row["asset_id"], row["source_account_id"])


def test_an_asset_written_before_sources_were_recorded_does_not_invent_them(tmp_path):
    gold = tmp_path / "gold"
    gold.mkdir()
    legacy = {"asset_id": "old", "asset_type": "service", "risk_score": 1}
    (gold / "asset_risk.jsonl").write_text(json.dumps(legacy) + "\n", encoding="utf-8")
    [row] = _assets(tmp_path)
    assert "sources" not in row
