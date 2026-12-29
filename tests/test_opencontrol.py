"""The OpenControl export asserts reviewed mappings only and matches the published schemas."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from security_lakehouse.cli import main
from security_lakehouse.opencontrol import build_opencontrol, write_opencontrol
from security_lakehouse.oscal import build_component_definition

SCHEMAS = Path(__file__).parent / "fixtures" / "opencontrol"


def _violations(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    kind = schema.get("type", "str")
    if kind == "map":
        if not isinstance(value, dict):
            return [f"{path}: not a map"]
        fields = schema["mapping"]
        problems = [f"{path}.{k}: required" for k, v in fields.items() if v.get("required") and k not in value]
        for key, item in value.items():
            rule = fields.get(key, fields.get("="))
            problems += [f"{path}.{key}: unknown"] if rule is None else _violations(item, rule, f"{path}.{key}")
        return problems
    if kind == "seq":
        if not isinstance(value, list):
            return [f"{path}: not a list"]
        return [p for i, item in enumerate(value) for p in _violations(item, schema["sequence"][0], f"{path}[{i}]")]
    if kind == "any":
        return []
    if not isinstance(value, bool if kind == "bool" else str):
        return [f"{path}: not {kind}"]
    return [f"{path}: not in enum"] if "enum" in schema and value not in schema["enum"] else []


def _schema(name: str) -> dict[str, Any]:
    return yaml.safe_load((SCHEMAS / f"{name}.yaml").read_text(encoding="utf-8"))


def _read(root: Path, name: str) -> Any:
    return yaml.safe_load((root / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def exported(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("opencontrol") / "out"
    assert main(["opencontrol", "export", "--out", str(root)]) == 0
    return root


def test_every_exported_file_matches_the_published_schema(exported: Path) -> None:
    index = _read(exported, "opencontrol.yaml")
    assert _violations(index, _schema("opencontrol")) == []
    for section, schema in (("standards", "standard"), ("certifications", "certification")):
        assert index[section]
        for name in index[section]:
            assert _violations(_read(exported, name), _schema(schema)) == [], name
    assert index["components"]
    for name in index["components"]:
        assert _violations(_read(exported, f"{name}/component.yaml"), _schema("component")) == [], name


def test_components_assert_exactly_the_reviewed_mappings_and_every_key_resolves(exported: Path) -> None:
    index = _read(exported, "opencontrol.yaml")
    standards = {}
    for name in index["standards"]:
        document = _read(exported, name)
        standards[document.pop("name")] = set(document)
    asserted = set()
    for name in index["components"]:
        component = _read(exported, f"{name}/component.yaml")
        assert component["satisfies"]
        for item in component["satisfies"]:
            assert item["control_key"] in standards[item["standard_key"]]
            asserted.add((component["key"], item["control_key"]))
            # a mapping is not a claim that anyone operates the control
            assert "implementation_status" not in item
            assert "implementation_statuses" not in item
    reviewed = {
        (component["props"][0]["value"], requirement["props"][0]["value"])
        for component in build_component_definition()["component-definition"]["components"]
        for implementation in component.get("control-implementations", [])
        for requirement in implementation["implemented-requirements"]
    }
    assert asserted == reviewed


def test_certifications_list_every_requirement_so_gaps_stay_visible(exported: Path) -> None:
    index = _read(exported, "opencontrol.yaml")
    for standard_path, certification_path in zip(index["standards"], index["certifications"], strict=True):
        standard = _read(exported, standard_path)
        certification = _read(exported, certification_path)
        assert set(certification["standards"][standard["name"]]) == set(standard) - {"name"}
    soc2 = _read(exported, "certifications/soc2.yaml")
    assert len(soc2["standards"]["soc2"]) == 61


def _safeguard(review_status: str) -> dict[str, Any]:
    return {
        "safeguards": [
            {
                "safeguard_id": "SG-X-001",
                "title": 'Quote " colon: # and\nnewline',
                "objective": "- not a list",
                "owner": "security",
                "satisfies": [{"control_id": "C-1", "role": "primary", "review_status": review_status}],
            }
        ]
    }


CATALOG = {"C-1": {"control_id": "C-1", "framework_id": "custom", "title": "yes"}}


def test_a_proposed_mapping_is_never_exported_as_satisfied(tmp_path: Path) -> None:
    files = build_opencontrol(_safeguard("proposed"), CATALOG)
    assert files["opencontrol.yaml"]["components"] == []
    assert not any(name.startswith("components/") for name in files)
    assert files["standards/custom.yaml"]["C-1"]["name"] == "yes"


def test_text_survives_the_yaml_round_trip(tmp_path: Path) -> None:
    files = build_opencontrol(_safeguard("proposed"), CATALOG)
    files["odd.yaml"] = {
        "a: b": ['x: "y" # z', "", "null", "é\u2028\x7f\x85\ufeff", "ok \U0001f600", {"k": ["- v"], "e": [], "m": {}}]
    }
    write_opencontrol(tmp_path / "out", files)
    for name, document in files.items():
        assert _read(tmp_path / "out", name) == document


def test_export_is_repeatable_and_never_overwrites(tmp_path: Path, exported: Path) -> None:
    assert build_opencontrol() == build_opencontrol()
    before = (exported / "opencontrol.yaml").read_bytes()
    with pytest.raises(SystemExit, match="not empty"):
        main(["opencontrol", "export", "--out", str(exported)])
    assert (exported / "opencontrol.yaml").read_bytes() == before


@pytest.mark.parametrize("name", ["../x.yaml", "/x.yaml", "a/../../x.yaml", "a\\x.yaml"])
def test_paths_cannot_leave_the_export_directory(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="unsafe"):
        write_opencontrol(tmp_path / "out", {name: {}})
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("command", [["opencontrol", "export"], ["oscal", "export", "--component-definition"]])
@pytest.mark.parametrize("state", ["missing", "unverified"])
def test_a_lake_whose_review_decisions_cannot_be_read_is_not_exported(
    tmp_path: Path, command: list[str], state: str
) -> None:
    lake = tmp_path / "lake"
    if state == "unverified":
        log = lake / "gold" / "mapping_reviews.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text('{"decision": "reject", ', encoding="utf-8")
    with pytest.raises(SystemExit, match="lake"):
        main([*command, "--lake", str(lake), "--out", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()
