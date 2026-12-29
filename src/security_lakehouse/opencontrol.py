"""Export reviewed control mappings in the OpenControl YAML layout.

The export is one-way and carries no lake evidence. It states which framework
requirements a reviewed safeguard maps to, never that anyone operates it, so
``implementation_status`` is left out. The reviewed-only rule comes from the
OSCAL component definition this is built from.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from security_lakehouse.catalog import load_control_catalog, load_framework_registry
from security_lakehouse.jsontypes import JsonObject
from security_lakehouse.oscal import _oscal_token, build_component_definition

COMPONENT_SCHEMA_VERSION = "3.1.0"
PROJECT_SCHEMA_VERSION = "1.0.0"
_NOT_PLAIN_IN_YAML = re.compile("[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff]")


def build_opencontrol(
    safeguards_payload: JsonObject | None = None,
    catalog: dict[str, JsonObject] | None = None,
    *,
    lake_dir: str | Path | None = None,
) -> dict[str, JsonObject]:
    """Return each OpenControl document by its path in the export."""
    controls = catalog if catalog is not None else load_control_catalog()
    registry = load_framework_registry()
    definition = build_component_definition(safeguards_payload, controls, lake_dir=lake_dir)

    files: dict[str, JsonObject] = {}
    standards: dict[str, JsonObject] = {}
    for control_id, control in sorted(controls.items()):
        framework_id = str(control["framework_id"])
        standard = standards.setdefault(framework_id, {"name": framework_id})
        standard[control_id] = {
            "name": str(control.get("title") or control_id),
            "family": str(control.get("risk_domain") or ""),
            "description": str(control.get("evidence_requirement") or ""),
        }
    for framework_id, standard in sorted(standards.items()):
        filename = f"{_oscal_token(framework_id)}.yaml"
        if f"standards/{filename}" in files:
            raise ValueError(f"framework file name collision: {filename}")
        files[f"standards/{filename}"] = standard
        files[f"certifications/{filename}"] = {
            "name": str(registry.get(framework_id, {}).get("name", framework_id)),
            "standards": {framework_id: {control_id: {} for control_id in standard if control_id != "name"}},
        }

    components: list[str] = []
    for component in definition["component-definition"]["components"]:
        props = {item["name"]: item["value"] for item in component["props"]}
        satisfies = [
            _satisfies(requirement, controls)
            for implementation in component.get("control-implementations", [])
            for requirement in implementation["implemented-requirements"]
        ]
        if not satisfies:
            continue
        safeguard_id = str(props["trustops-safeguard-id"])
        path = f"components/{safeguard_id}"
        document: JsonObject = {
            "schema_version": COMPONENT_SCHEMA_VERSION,
            "name": component["title"],
            "key": safeguard_id,
            "satisfies": [
                {**item, "narrative": [{"text": component["description"]}]}
                for item in sorted(satisfies, key=lambda item: (item["standard_key"], item["control_key"]))
            ],
        }
        if props.get("owner"):
            document["responsible_role"] = props["owner"]
        files[f"{path}/component.yaml"] = document
        components.append(path)

    files["opencontrol.yaml"] = {
        "schema_version": PROJECT_SCHEMA_VERSION,
        "name": "GRC Lake Common Control Framework",
        "metadata": {
            "description": (
                "Reviewed mappings from GRC Lake safeguards to framework requirements. "
                "A mapping does not show that a control is implemented, assessed or certified."
            ),
            "maintainers": ["https://github.com/koda-ai-studio/grc-lake"],
        },
        "components": components,
        "standards": sorted(name for name in files if name.startswith("standards/")),
        "certifications": sorted(name for name in files if name.startswith("certifications/")),
    }
    return files


def _satisfies(requirement: JsonObject, controls: dict[str, JsonObject]) -> JsonObject:
    control_id = next(item["value"] for item in requirement["props"] if item["name"] == "trustops-control-id")
    return {"standard_key": str(controls[control_id]["framework_id"]), "control_key": control_id}


def write_opencontrol(directory: str | Path, files: dict[str, JsonObject]) -> None:
    """Write the documents under a new or empty directory."""
    root = Path(directory)
    for name in files:
        if "\\" in name or any(part in {"", ".", ".."} for part in name.split("/")):
            raise ValueError(f"unsafe export path: {name}")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError(f"{root} is not empty; choose a new directory")
    for name, document in sorted(files.items()):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(_yaml_lines(document)) + "\n", encoding="utf-8")


def _yaml_lines(value: Any) -> list[str]:
    """Block-style YAML. A JSON string is a valid double-quoted YAML scalar, so text needs little other escaping."""
    if isinstance(value, dict) and value:
        lines: list[str] = []
        for key, item in value.items():
            nested = _yaml_lines(item)
            if isinstance(item, dict | list) and item:
                lines += [f"{_scalar(key)}:", *(f"  {line}" for line in nested)]
            else:
                lines.append(f"{_scalar(key)}: {nested[0]}")
        return lines
    if isinstance(value, list) and value:
        return [
            f"{'- ' if index == 0 else '  '}{line}" for item in value for index, line in enumerate(_yaml_lines(item))
        ]
    return [_scalar(value)]


def _scalar(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return _NOT_PLAIN_IN_YAML.sub(lambda match: f"\\u{ord(match.group()):04x}", text)
