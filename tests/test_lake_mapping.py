"""Declarative lake mapping: spec validation, row mapping, and safe SQL compilation."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from security_lakehouse import lake_mapping
from security_lakehouse.lake_mapping import (
    MappingError,
    compile_select,
    json_safe_row,
    load_mapping_file,
    map_rows,
    parse_mapping,
    resolve_mappings,
)
from security_lakehouse.validation import validate_raw_events

COLLECTED = datetime(2026, 9, 1, tzinfo=UTC)


def _spec(**overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "spec_version": 1,
        "name": "okta_auth",
        "source": {"table": "security.okta_events"},
        "fields": {
            "id": {"column": "uuid"},
            "observed_at": {"column": "published", "format": "timestamp"},
            "source": {"const": "okta"},
            "event_type": {"column": "event_type", "prefix": "okta."},
            "asset_id": {"coalesce": [{"column": "target.id"}, {"const": "okta:org"}]},
            "asset_type": {"const": "identity"},
            "owner": {"column": "actor.alternate_id"},
            "severity": {"column": "outcome.result", "map": {"FAILURE": "medium"}, "default": "info"},
            "status": {"column": "outcome.result", "map": {"SUCCESS": "pass", "FAILURE": "open"}},
            "controls": {"const": ["SOC2-CC6.1"]},
        },
        "attributes": {"actor": {"column": "actor.alternate_id"}, "ip": {"column": "client.ip"}},
    }
    for key, value in overrides.items():
        spec[key] = value
    return spec


ROW = {
    "uuid": "evt-1",
    "published": "2026-08-30T10:00:00Z",
    "event_type": "user.session.start",
    "target": {"id": "00u1"},
    "actor": {"alternate_id": "alice@example.com"},
    "outcome": {"result": "FAILURE"},
    "client": {"ip": "203.0.113.9"},
}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (UUID(int=7), "00000000-0000-0000-0000-000000000007"),
        (ip_address("192.0.2.7"), "192.0.2.7"),
        (timedelta(hours=1), "1:00:00"),
        (Decimal("NaN"), None),
        (float("inf"), None),
        (Decimal("2.5"), 2.5),
        (True, True),
    ],
)
def test_driver_values_become_valid_json(value: Any, expected: Any) -> None:
    row = json_safe_row({"Value": value, "nested": [value]})
    assert row == {"value": expected, "nested": [expected]}
    json.dumps(row, allow_nan=False)


def test_valid_spec_maps_a_row_to_a_valid_raw_event() -> None:
    spec = parse_mapping(_spec())
    result = map_rows(spec, [ROW], collected_at=COLLECTED, tenant_id="acme")
    assert result.errors == []
    [event] = result.events
    assert validate_raw_events([event]) == []
    assert event["tenant_id"] == "acme"
    assert event["event_time"] == "2026-08-30T10:00:00Z"
    assert event["source"] == "okta"
    assert event["event_type"] == "okta.user.session.start"
    assert event["entity"]["asset_id"] == "00u1"
    assert event["entity"]["asset_type"] == "identity"
    assert event["entity"]["asset_owner"] == "alice@example.com"
    assert event["severity"] == "medium"
    assert event["status"] == "open"
    assert event["controls"] == ["SOC2-CC6.1"]
    assert event["attributes"]["actor"] == "alice@example.com"
    assert event["attributes"]["ip"] == "203.0.113.9"
    assert event["attributes"]["mapping"] == "okta_auth"
    assert event["attributes"]["source_table"] == "security.okta_events"
    # raw hash covers the whole source row, canonically serialized
    assert len(event["attributes"]["raw_sha256"]) == 64
    assert event["evidence"]["evidence_collected_at"] == "2026-09-01T00:00:00Z"


def test_event_id_is_stable_and_scoped_to_mapping_and_source() -> None:
    spec = parse_mapping(_spec())
    first = map_rows(spec, [ROW], collected_at=COLLECTED).events[0]["event_id"]
    again = map_rows(spec, [dict(ROW, client={"ip": "198.51.100.1"})], collected_at=COLLECTED).events[0]["event_id"]
    other = map_rows(parse_mapping(_spec(name="okta_other")), [ROW], collected_at=COLLECTED).events[0]["event_id"]
    assert first == again
    assert first != other
    assert first.startswith("okta-okta_auth-")


def test_raw_hash_changes_when_source_row_changes() -> None:
    spec = parse_mapping(_spec())
    a = map_rows(spec, [ROW]).events[0]["attributes"]["raw_sha256"]
    b = map_rows(spec, [dict(ROW, client={"ip": "198.51.100.1"})]).events[0]["attributes"]["raw_sha256"]
    assert a != b


def test_composite_id_uses_every_column() -> None:
    fields = dict(_spec()["fields"], id={"columns": ["uuid", "target.id"]})
    spec = parse_mapping(_spec(fields=fields))
    a = map_rows(spec, [ROW]).events[0]["event_id"]
    b = map_rows(spec, [dict(ROW, target={"id": "00u2"})]).events[0]["event_id"]
    assert a != b


def test_epoch_ms_observed_time_and_json_string_structs() -> None:
    fields = dict(_spec()["fields"], observed_at={"column": "time", "format": "epoch_ms"})
    spec = parse_mapping(_spec(fields=fields))
    # Snowflake VARIANT / Databricks STRUCT columns arrive as JSON text.
    row = dict(ROW, time=1756548000000, actor=json.dumps({"alternate_id": "bob@example.com"}))
    [event] = map_rows(spec, [row]).events
    assert event["event_time"] == "2025-08-30T10:00:00Z"
    assert event["entity"]["asset_owner"] == "bob@example.com"


def test_array_index_paths_and_case_insensitive_top_level_columns() -> None:
    fields = dict(_spec()["fields"], asset_id={"column": "resources[0].uid"})
    spec = parse_mapping(_spec(fields=fields))
    row = {k.upper(): v for k, v in ROW.items()}
    row["RESOURCES"] = [{"uid": "arn:aws:s3:::bucket"}]
    [event] = map_rows(spec, [row]).events
    assert event["entity"]["asset_id"] == "arn:aws:s3:::bucket"


def test_rows_missing_id_or_time_are_reported_not_fabricated() -> None:
    spec = parse_mapping(_spec())
    result = map_rows(spec, [ROW, {**ROW, "uuid": None}, {**ROW, "published": "not-a-time"}])
    assert len(result.events) == 1
    assert [error["row"] for error in result.errors] == [2, 3]
    assert "fields.id" in result.errors[0]["error"]
    assert "fields.observed_at" in result.errors[1]["error"]


def test_filters_are_applied_to_rows() -> None:
    spec = parse_mapping(_spec(filters=[{"column": "event_type", "op": "in", "value": ["user.session.start"]}]))
    result = map_rows(spec, [ROW, dict(ROW, uuid="evt-2", event_type="user.lifecycle.create")])
    assert [e["attributes"]["mapping"] for e in result.events] == ["okta_auth"]
    assert result.filtered == 1


def test_since_bound_is_applied_to_rows_with_lookback() -> None:
    spec = parse_mapping(_spec(source={"table": "security.okta_events", "lookback_minutes": 60}))
    old = dict(ROW, uuid="old", published="2026-08-30T08:00:00Z")
    inside_lookback = dict(ROW, uuid="late", published="2026-08-30T09:30:00Z")
    result = map_rows(spec, [old, inside_lookback, ROW], since="2026-08-30T10:00:00Z")
    assert sorted(e["attributes"]["source_id"] for e in result.events) == ["evt-1", "late"]


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda s: s.pop("fields"), "fields: required"),
        (lambda s: s.update(spec_version=2), "spec_version: must be 1"),
        (lambda s: s.update(name="bad name!"), "name:"),
        (lambda s: s.update(unknown=1), "unknown: unexpected key"),
        (lambda s: s["source"].update(table="security.okta; DROP TABLE x"), "source.table:"),
        (lambda s: s["source"].update(table="a.b.c.d"), "source.table:"),
        (lambda s: s["fields"].pop("id"), "fields.id: required"),
        (lambda s: s["fields"].pop("asset_id"), "fields.asset_id: required"),
        (lambda s: s["fields"].update(id={"column": "uuid || 'x'"}), "fields.id.column:"),
        (lambda s: s["fields"].update(id={"sql": "1"}), "fields.id.sql: unexpected key"),
        (lambda s: s["fields"].update(severity={"column": "x", "map": {"a": "urgent"}}), "fields.severity.map.a:"),
        (lambda s: s["fields"].update(status={"const": "done"}), "fields.status.const:"),
        (lambda s: s["fields"].update(observed_at={"column": "t", "format": "weird"}), "fields.observed_at.format:"),
        (lambda s: s["fields"].update(observed_at={"const": "2026-01-01"}), "fields.observed_at: must be"),
        (lambda s: s["fields"].update(asset_id={"column": "a", "const": "b"}), "fields.asset_id: exactly one of"),
        (lambda s: s.update(filters=[{"column": "a", "op": "like", "value": "%"}]), "filters[0].op:"),
        (lambda s: s.update(filters=[{"column": "a", "op": "eq", "value": {"x": 1}}]), "filters[0].value:"),
        (lambda s: s.update(filters=[{"column": "a.b", "op": "eq", "value": 1}]), "filters[0].column:"),
        (lambda s: s.update(attributes={"bad key": {"column": "a"}}), "attributes.bad key:"),
        (lambda s: s["source"].update(lookback_minutes=-1), "source.lookback_minutes:"),
    ],
)
def test_invalid_specs_fail_with_path_scoped_errors(mutate: Any, expected: str) -> None:
    spec = _spec()
    mutate(spec)
    with pytest.raises(MappingError) as info:
        parse_mapping(spec)
    assert any(expected in message for message in info.value.errors), info.value.errors


def test_all_errors_are_reported_together() -> None:
    spec = _spec(spec_version=9, name="")
    spec["fields"].pop("id")
    with pytest.raises(MappingError) as info:
        parse_mapping(spec)
    assert len(info.value.errors) >= 3
    assert "spec_version" in str(info.value)


# --- SQL compilation --------------------------------------------------------------


def test_snowflake_compile_selects_top_level_columns_and_binds_values() -> None:
    spec = parse_mapping(_spec(filters=[{"column": "event_type", "op": "in", "value": ["a", "b"]}]))
    query = compile_select(spec, "snowflake", since="2026-08-30T10:00:00Z", limit=10)
    assert query.sql.startswith("SELECT ")
    for column in ("uuid", "published", "event_type", "target", "actor", "outcome", "client"):
        assert column in query.sql
    assert "FROM security.okta_events" in query.sql
    assert "event_type IN (%(p0)s, %(p1)s)" in query.sql
    assert "published >= TO_TIMESTAMP_TZ(%(since)s)" in query.sql
    assert query.sql.endswith("ORDER BY published LIMIT 10")
    assert query.params == {"p0": "a", "p1": "b", "since": "2026-08-30T10:00:00Z"}
    # values never appear in the SQL text
    assert "'a'" not in query.sql and "2026-08-30" not in query.sql


def test_databricks_compile_uses_backticks_and_named_markers() -> None:
    spec = parse_mapping(_spec(filters=[{"column": "class_uid", "op": "eq", "value": 3002}]))
    query = compile_select(spec, "databricks", since="2026-08-30T10:00:00Z", default_namespace=("main", "sec"))
    assert "FROM `security`.`okta_events`" in query.sql
    assert "`class_uid` = :p0" in query.sql
    assert "`published` >= CAST(:since AS TIMESTAMP)" in query.sql
    assert query.databricks_parameters() == [
        {"name": "p0", "value": "3002", "type": "BIGINT"},
        {"name": "since", "value": "2026-08-30T10:00:00Z", "type": "STRING"},
    ]


def test_databricks_single_part_table_is_qualified_with_catalog_and_schema() -> None:
    spec = parse_mapping(_spec(source={"table": "okta_events"}))
    query = compile_select(spec, "databricks", default_namespace=("main", "sec"))
    assert "FROM `main`.`sec`.`okta_events`" in query.sql


def test_clickhouse_compile_uses_typed_placeholders() -> None:
    fields = dict(_spec()["fields"], observed_at={"column": "time", "format": "epoch_ms"})
    spec = parse_mapping(_spec(fields=fields, filters=[{"column": "class_uid", "op": "ne", "value": 1}]))
    query = compile_select(spec, "clickhouse", since="2026-08-30T10:00:00Z", default_namespace=("security",))
    assert "FROM security.okta_events" in query.sql
    assert "class_uid != {p0:Int64}" in query.sql
    assert "time >= {since:Int64}" in query.sql
    assert query.params == {"p0": 1, "since": 1788084000000}
    assert query.sql.endswith("FORMAT JSONEachRow")


def test_bigquery_compile_allows_project_hyphen_and_uses_at_params() -> None:
    spec = parse_mapping(_spec(source={"table": "my-proj.security.okta_events"}))
    query = compile_select(spec, "bigquery", since="2026-08-30T10:00:00Z", limit=5)
    assert "FROM `my-proj`.`security`.`okta_events`" in query.sql
    assert "`published` >= @since" in query.sql
    assert query.bigquery_parameters() == [("since", "TIMESTAMP", datetime(2026, 8, 30, 10, tzinfo=UTC))]


def test_hyphenated_table_is_rejected_outside_bigquery_project_position() -> None:
    spec = parse_mapping(_spec(source={"table": "my-proj.security.okta_events"}))
    with pytest.raises(MappingError):
        compile_select(spec, "snowflake")
    with pytest.raises(MappingError):
        compile_select(parse_mapping(_spec(source={"table": "sec.okta-events"})), "bigquery")


def test_incremental_false_never_binds_a_watermark() -> None:
    spec = parse_mapping(_spec(source={"table": "security.okta_events", "incremental": False}))
    query = compile_select(spec, "snowflake", since="2026-08-30T10:00:00Z")
    assert "since" not in query.params
    assert "WHERE" not in query.sql


def test_lookback_is_subtracted_from_the_bound_parameter() -> None:
    spec = parse_mapping(_spec(source={"table": "security.okta_events", "lookback_minutes": 30}))
    query = compile_select(spec, "snowflake", since="2026-08-30T10:00:00Z")
    assert query.params["since"] == "2026-08-30T09:30:00Z"


def test_malicious_since_is_bound_not_spliced() -> None:
    spec = parse_mapping(_spec())
    with pytest.raises(ValueError):
        compile_select(spec, "snowflake", since="2026-01-01'; DROP TABLE x; --")


# --- resolution ------------------------------------------------------------------


def test_resolve_accepts_inline_and_list_forms() -> None:
    inline = resolve_mappings({"mapping": _spec()})
    assert [m.name for m in inline] == ["okta_auth"]
    both = resolve_mappings({"mappings": [_spec(), _spec(name="okta_other")]})
    assert [m.name for m in both] == ["okta_auth", "okta_other"]
    assert resolve_mappings({}) == []


def test_resolve_rejects_file_paths_from_connector_options() -> None:
    with pytest.raises(MappingError):
        resolve_mappings({"mapping": "/etc/passwd"})


def test_resolve_rejects_unknown_preset_and_duplicate_names() -> None:
    with pytest.raises(MappingError, match="unknown preset"):
        resolve_mappings({"mapping": {"preset": "ocsf/nope", "source": {"table": "t"}}})
    with pytest.raises(MappingError, match="duplicate mapping name"):
        resolve_mappings({"mappings": [_spec(), _spec()]})


def test_load_mapping_file_reads_json_and_yaml(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(json.dumps(_spec()), encoding="utf-8")
    assert load_mapping_file(path).name == "okta_auth"
    yaml = pytest.importorskip("yaml")
    ypath = tmp_path / "m.yaml"
    ypath.write_text(yaml.safe_dump(_spec()), encoding="utf-8")
    assert load_mapping_file(ypath).name == "okta_auth"


def test_load_mapping_file_rejects_oversized_specs(tmp_path: Path) -> None:
    path = tmp_path / "big.json"
    path.write_text(" " * (lake_mapping.MAX_SPEC_BYTES + 1), encoding="utf-8")
    with pytest.raises(MappingError, match="larger than"):
        load_mapping_file(path)


def test_write_mode_is_append_when_every_mapping_is_incremental() -> None:
    assert lake_mapping.write_mode_for_options({"mapping": _spec()}) == "append"
    snapshot = _spec(source={"table": "t", "incremental": False})
    assert lake_mapping.write_mode_for_options({"mapping": snapshot}) == "snapshot"
    assert lake_mapping.write_mode_for_options({}) is None


# --------------------------------------------------------------------------------
# Event-level rules and safeguard bindings
# --------------------------------------------------------------------------------

RULED_ROWS = [
    {**ROW, "uuid": "mfa", "outcome": {"result": "SUCCESS"}, "mfa": True},
    {**ROW, "uuid": "no-mfa", "outcome": {"result": "SUCCESS"}, "mfa": "false"},
    {**ROW, "uuid": "unknown", "outcome": {"result": "SUCCESS"}},
    {**ROW, "uuid": "failed", "outcome": {"result": "FAILURE"}, "mfa": False},
]
RULES = [
    {
        "name": "mfa_sign_in",
        "when": [
            {"column": "outcome.result", "op": "eq", "value": "SUCCESS"},
            {"column": "mfa", "op": "eq", "value": True},
        ],
        "status": "pass",
        "controls": ["SOC2-CC6.1"],
        "safeguard_ids": ["SG-IDENTITY-001"],
    },
    {
        "name": "sign_in_without_mfa",
        "when": [
            {"column": "outcome.result", "op": "eq", "value": "SUCCESS"},
            {"column": "mfa", "op": "eq", "value": False},
        ],
        "status": "open",
        "severity": "medium",
        "controls": ["SOC2-CC6.1"],
        "safeguard_ids": ["SG-IDENTITY-001"],
    },
]


def _ruled_spec(**field_overrides: Any) -> dict[str, Any]:
    spec = _spec(rules=RULES)
    spec["fields"].pop("status")
    spec["fields"]["asset_type"] = {"const": "identity_user"}
    spec["fields"]["controls"] = {"const": ["SOC2-CC6.1", "SOC2-CC7.2"]}
    spec["fields"].update(field_overrides)
    return spec


def test_first_matching_rule_sets_status_controls_and_safeguards_together() -> None:
    result = map_rows(parse_mapping(_ruled_spec()), RULED_ROWS, collected_at=COLLECTED)
    assert result.errors == []
    assert validate_raw_events(result.events) == []
    by_id = {event["attributes"]["source_id"]: event for event in result.events}

    assert by_id["mfa"]["status"] == "pass"
    assert by_id["mfa"]["safeguard_ids"] == ["SG-IDENTITY-001"]
    assert by_id["mfa"]["controls"] == ["SOC2-CC6.1"]
    assert by_id["mfa"]["attributes"]["mapping_rule"] == "mfa_sign_in"
    # string booleans from VARIANT/JSON columns compare like real booleans
    assert by_id["no-mfa"]["status"] == "open"
    assert by_id["no-mfa"]["severity"] == "medium"
    assert by_id["no-mfa"]["attributes"]["mapping_rule"] == "sign_in_without_mfa"
    # no rule matched: field-level values apply and nothing is bound to a safeguard
    for key in ("unknown", "failed"):
        assert by_id[key]["status"] == "observed"
        assert "safeguard_ids" not in by_id[key]
        assert by_id[key]["controls"] == ["SOC2-CC6.1", "SOC2-CC7.2"]
        assert "mapping_rule" not in by_id[key]["attributes"]


def test_rules_keep_field_values_they_do_not_set() -> None:
    rules = [{"name": "flag", "when": [{"column": "mfa", "op": "is_null"}], "status": "not_evaluated"}]
    spec = parse_mapping(_ruled_spec(safeguard_ids={"const": ["SG-LOGGING-001"]}) | {"rules": rules})
    events = map_rows(spec, RULED_ROWS, collected_at=COLLECTED).events
    flagged = next(e for e in events if e["attributes"]["source_id"] == "unknown")
    assert flagged["status"] == "not_evaluated"
    assert flagged["controls"] == ["SOC2-CC6.1", "SOC2-CC7.2"]
    assert flagged["safeguard_ids"] == ["SG-LOGGING-001"]
    assert flagged["severity"] == "info"  # fields.severity: SUCCESS is not in the map
    failed = next(e for e in events if e["attributes"]["source_id"] == "failed")
    assert (failed["status"], failed["severity"]) == ("observed", "medium")


def test_column_sourced_safeguard_ids_outside_the_catalog_reject_the_row() -> None:
    spec = parse_mapping(_ruled_spec(safeguard_ids={"column": "bound", "split": ","}) | {"rules": []})
    rows = [{**ROW, "uuid": "ok", "bound": "SG-LOGGING-001"}, {**ROW, "uuid": "bad", "bound": "SG-LOGGING-001,SG-X"}]
    result = map_rows(spec, rows, collected_at=COLLECTED)
    assert [event["safeguard_ids"] for event in result.events] == [["SG-LOGGING-001"]]
    assert result.errors == [{"row": 2, "error": "fields.safeguard_ids: unknown safeguard 'SG-X'"}]


def test_rule_columns_are_selected_from_the_source_table() -> None:
    spec = parse_mapping(_ruled_spec())
    assert "mfa" in spec.top_level_columns()
    assert "`mfa`" in compile_select(spec, "databricks").sql


def test_mapping_without_rules_or_safeguards_emits_an_unchanged_event() -> None:
    [event] = map_rows(parse_mapping(_spec()), [ROW], collected_at=COLLECTED).events
    # existing specs keep byte-identical events, so bronze hashes do not churn
    assert "safeguard_ids" not in event
    assert "mapping_rule" not in event["attributes"]


def _with_rules(rules: Any) -> Any:
    return lambda s: s.update(rules=rules)


_WHEN = [{"column": "a", "op": "eq", "value": 1}]


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (_with_rules("nope"), "rules: must be a list of at most"),
        (_with_rules([{"name": "x", "when": [], "status": "pass"}]), "rules[0].when: must list 1-8"),
        (_with_rules([{"name": "x", "when": _WHEN}]), "rules[0]: must set at least one of"),
        (_with_rules([{"name": "x", "when": _WHEN, "status": "fixed"}]), "rules[0].status: 'fixed' is not one of"),
        (
            _with_rules([{"name": "x", "when": _WHEN, "severity": "urgent"}]),
            "rules[0].severity: 'urgent' is not one of",
        ),
        (
            _with_rules([{"name": "x", "when": _WHEN, "safeguard_ids": ["SG-NOPE-999"]}]),
            "rules[0].safeguard_ids: unknown safeguard 'SG-NOPE-999'",
        ),
        (
            _with_rules([{"name": "x", "when": _WHEN, "controls": "SOC2-CC6.1"}]),
            "rules[0].controls: must be a list of 1-64",
        ),
        (
            _with_rules([{"name": "x", "when": [{"column": "a;drop", "op": "eq", "value": 1}], "status": "pass"}]),
            "rules[0].when[0].column: must be a column path",
        ),
        (
            _with_rules([{"name": "x", "when": [{"column": "a", "op": "like", "value": 1}], "status": "pass"}]),
            "rules[0].when[0].op: must be one of",
        ),
        (
            _with_rules([{"name": "Bad Name", "when": _WHEN, "status": "pass"}]),
            "rules[0].name: must be 1-64 lowercase",
        ),
        (
            _with_rules(
                [
                    {"name": "x", "when": _WHEN, "status": "pass"},
                    {"name": "x", "when": _WHEN, "status": "open"},
                ]
            ),
            "rules[1].name: duplicate rule name 'x'",
        ),
        (
            _with_rules([{"name": "x", "when": _WHEN, "status": "pass", "extra": 1}]),
            "rules[0].extra: unexpected key",
        ),
        (
            lambda s: s["fields"].update(safeguard_ids={"const": ["SG-NOPE-999"]}),
            "fields.safeguard_ids: unknown safeguard 'SG-NOPE-999'",
        ),
    ],
)
def test_invalid_rules_fail_with_path_scoped_errors(mutate: Any, expected: str) -> None:
    spec = _spec()
    mutate(spec)
    with pytest.raises(MappingError) as caught:
        parse_mapping(spec)
    assert any(expected in error for error in caught.value.errors), caught.value.errors


def test_declared_source_account_is_required_and_part_of_event_identity():
    payload = _spec()
    payload["fields"]["source_account_id"] = {"column": "account"}
    spec = parse_mapping(payload)
    rows = [{**ROW, "account": scope} for scope in ("account-a", "account-b")]
    result = map_rows(spec, rows, collected_at=COLLECTED, tenant_id="platform")
    assert not result.errors
    assert {r["tenant_id"] for r in result.events} == {"account-a", "account-b"}
    assert len({r["event_id"] for r in result.events}) == 2
    assert map_rows(spec, [ROW], collected_at=COLLECTED).events == []
    assert map_rows(spec, [ROW], collected_at=COLLECTED).errors[0]["error"] == "fields.source_account_id: no value"
    assert "account" in spec.top_level_columns()


@pytest.mark.parametrize("account", [{}, {"uid": "nested"}, ["one"], True, False])
def test_source_scope_must_be_a_scalar_identifier(account):
    payload = _spec()
    payload["fields"]["source_account_id"] = {"column": "account"}
    result = map_rows(parse_mapping(payload), [{**ROW, "account": account}])
    assert result.events == []
    assert result.errors[0]["error"] == "fields.source_account_id: must be a string or integer identifier"


def test_partial_mapping_preserves_failures_and_preview_diagnostics():
    from security_lakehouse.lake_mapping import capture_mapping_stats, collect_mapped_evidence

    spec = parse_mapping(_spec())
    invalid = {**ROW, "uuid": None}

    def fetch(*_):
        return [ROW, invalid]

    events = collect_mapped_evidence(fetch, [spec], collected_at=COLLECTED)
    assert len(events) == 2
    [finding] = [event for event in events if not event["attributes"].get("collection_gap")]
    assert finding["status"] == "open"
    assert finding["attributes"]["mapping_partial"] is True
    with capture_mapping_stats() as stats:
        preview = collect_mapped_evidence(fetch, [spec], collected_at=COLLECTED)
    assert len(preview) == 1 and preview[0]["status"] == "open"
    assert stats[0]["mapped_count"] == 1 and len(stats[0]["errors"]) == 1
