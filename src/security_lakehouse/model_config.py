"""Read one bounded, operator-supplied model deployment snapshot offline."""

import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from security_lakehouse import strict_json
from security_lakehouse.generations import assert_mutable
from security_lakehouse.io import canonical_sha256
from security_lakehouse.validation import evidence_timestamp, validate_raw_events

SETTINGS = {"authentication_required": True, "access_restricted": True, "public_endpoint": False, "tls_required": True}
SCOPE = ("account", "cluster", "deployment", "model", "host", "container")
LIMIT = 65536


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", value):
        raise ValueError("expected a short deployment identifier")
    return value


def _events(data: bytes, tenant: str) -> list[dict[str, Any]]:
    report = strict_json.loads(data)
    allowed = {*SCOPE, *SETTINGS, "source_ref", "observed_at", "artifact_sha256", "synthetic"}
    if not isinstance(report, dict) or report.keys() - allowed or not isinstance(report.get("synthetic", False), bool):
        raise ValueError("invalid deployment snapshot")
    scope = {field: _identifier(report.get(field)) for field in SCOPE}
    ref = _identifier(report.get("source_ref"))
    stamp = report.get("observed_at")
    if evidence_timestamp(stamp) > datetime.now(UTC):
        raise ValueError("future snapshot")
    if "artifact_sha256" in report:
        digest = report["artifact_sha256"]
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest):
            raise ValueError("invalid artifact digest")
        scope["artifact_sha256"] = digest
    sha = hashlib.sha256(data).hexdigest()
    asset = "deployment:" + "/".join(scope[key] for key in SCOPE)
    rows: list[dict[str, Any]] = []
    for setting, expected in SETTINGS.items():
        value = report.get(setting)
        status = ("pass" if value is expected else "open") if isinstance(value, bool) else "not_evaluated"
        key = "model-config:" + canonical_sha256([tenant, sha, setting])
        rows.append(
            {
                "tenant_id": _identifier(tenant),
                "event_id": key,
                "event_time": stamp,
                "event_type": "model." + setting,
                "source": "model-config",
                "entity": {"asset_type": "model_deployment", "asset_id": asset},
                "controls": [],
                "status": status,
                "severity": "high" if status == "open" else "info",
                "attributes": {
                    **scope,
                    "synthetic": report.get("synthetic", False),
                    "configured": value if isinstance(value, bool) else None,
                },
                "evidence": {
                    "ref": f"urn:model-config:{ref}:{sha}#{setting}",
                    "evidence_id": key,
                    "collected_at": stamp,
                },
            }
        )
    if validate_raw_events(rows):
        raise ValueError("invalid model evidence")
    return rows


def import_model_config(source: Path, target: Path, tenant: str) -> None:
    with source.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("oversized snapshot")
    rows = _events(data, tenant)
    assert_mutable(target.resolve())
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent) as out:
        for row in rows:
            out.write(json.dumps(row, sort_keys=True) + "\n")
        out.flush()
        os.fsync(out.fileno())
        os.link(out.name, target)


def add_model_context(event, node, edge, identity):
    attrs = event.get("attributes")
    if not isinstance(attrs, dict):
        return
    try:
        scope = {field: _identifier(attrs.get(field)) for field in SCOPE}
    except ValueError:
        return
    tenant = event.get("tenant_id")
    asset = event["entity"]["asset_id"]
    if asset != "deployment:" + "/".join(scope.values()):
        return
    deployment = identity("asset", tenant, asset)

    def context(kind):
        return node(
            "asset",
            identity("model_context", tenant, asset, kind),
            f"{kind}: {scope[kind]}",
            source_account_id=tenant,
            asset_type=kind,
            basis="Operator-supplied deployment snapshot",
        )

    edge(context("cluster"), deployment, "contains")
    container = context("container")
    edge(context("host"), deployment, "contains")
    edge(deployment, container, "contains")
    edge(deployment, context("model"), "contains")
