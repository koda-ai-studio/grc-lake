# Bring your own lake

Connect GRC Lake to the security lake you already run, read-only, without
creating GRC Lake-shaped views first. A **lake mapping** says which columns of an
existing table become GRC Lake evidence; the lake readers apply it with a
parameterized, read-only query and feed the rows into the normal pipeline
(raw → bronze/silver/gold → posture).

> **Status.** The mapping spec is **experimental (v1)**: its shape may change
> before it is declared stable. The `iceberg-parquet-lake` and
> `bigquery-evidence-lake` readers are **preview**: they are tested against local
> Iceberg tables, local Parquet datasets, and recorded query shapes. The Glue
> reader also has [one bounded live read](qualification/live/2026-12-28-iceberg-glue-ocsf.md)
> of a single-row table. Nothing here has been verified against a live Amazon
> Security Lake account, Iceberg REST catalog, S3 Parquet dataset, or BigQuery
> project. Mapping mode on the
> Snowflake, Databricks, and ClickHouse readers is tested with fixtures and fake
> drivers only.

The source lake can be self-managed or cloud-hosted, independently of where GRC
Lake runs. Selected evidence is materialized into GRC Lake's configured filesystem
or PostgreSQL/S3 assessment storage. Reading an existing lake does not make that
lake the application's database or execute control tests inside the warehouse.
See the [deployment and lake compatibility matrix](DEPLOYMENT.md#deployment-and-lake-compatibility).

## Modes

| Mode                               | Readers                           | What you provide                                                                                  |
| ---------------------------------- | --------------------------------- | ------------------------------------------------------------------------------------------------- |
| GRC Lake views (unchanged default) | Snowflake, Databricks, ClickHouse | The GRC Lake evidence views or table ([HERO_DATA_LAKES.md](HERO_DATA_LAKES.md))                   |
| Mapped tables                      | Snowflake, Databricks, ClickHouse | `options.mapping` (one spec or preset reference) or `options.mappings` (a list)                   |
| Iceberg / Parquet (preview)        | `iceberg-parquet-lake`            | A Glue or Iceberg REST catalog, or a Parquet location, plus mappings (optional for Security Lake) |
| BigQuery (preview)                 | `bigquery-evidence-lake`          | A query project, plus mappings                                                                    |
| PostgreSQL (preview)               | `postgres-evidence-db`            | A read-only role, plus mappings                                                                   |

Without `mapping`/`mappings`, the Snowflake, Databricks, and ClickHouse readers
behave exactly as before. With a mapping, they read only the mapped tables, and
for Snowflake and ClickHouse **Test connection** reads one row from each mapped table
instead of the GRC Lake views. For Databricks, BigQuery and Iceberg / Parquet it checks
only the configuration; the first sync is the first read.

## Quick start

Preview a built-in preset against sample rows. Nothing is written:

```bash
grc-lake lake presets
grc-lake lake map --dry-run \
  --preset ocsf/compliance_finding --table security_lake.sh_findings \
  --input sample_rows.jsonl --dialect snowflake
```

The report shows the compiled SQL and its parameters, how many rows were read,
mapped, and filtered out, per-row errors, and the first `--limit` mapped events.
Exit codes: `0` clean, `1` invalid spec, `2` partial (mapping errors or a connector
preview that exceeded its read budget). Connector previews report `partial` plus
per-mapping `truncated` and `row_limit`; `rows_read` includes the overflow probe.
A clean sample is not proof of full historical coverage.
`--input` accepts a `.json` list, `.jsonl`, or `.parquet` (needs the `parquet`
extra). `lake map` only previews in this version and always needs `--dry-run`.

Once a mapping is configured on a connector, preview it through that connector's
reader, live or with `--fixture-dir`, again without writing evidence or moving the
watermark:

```bash
grc-lake lake map --dry-run --lake build/lakehouse --connector-id snowflake-evidence-lake
```

Configure a reader with a mapping (API and console configure calls take the same
`options` object). Enabling requires a passing access test, so probe first:

```bash
CREDS='{"account":"acme-prod","user":"GRC_LAKE_READER_SVC","private_key_ref":"SNOWFLAKE_PRIVATE_KEY_FILE"}'
OPTS='{"warehouse":"GRC_LAKE_READ_WH","database":"SECURITY","schema":"OCSF",
       "mappings":[{"preset":"ocsf/api_activity","source":{"table":"CLOUDTRAIL_OCSF"}},
                   {"preset":"ocsf/authentication","source":{"table":"CLOUDTRAIL_OCSF"}}]}'
grc-lake connectors probe --lake build/lakehouse --connector-id snowflake-evidence-lake \
  --credentials-json "$CREDS" --options-json "$OPTS"
grc-lake connectors configure --lake build/lakehouse --connector-id snowflake-evidence-lake \
  --state enabled --credentials-json "$CREDS" --options-json "$OPTS"
grc-lake connectors sync --lake build/lakehouse --connector-id snowflake-evidence-lake
```

Invalid mappings are rejected when the connector is configured, with every
problem listed by path. Connector options accept only inline specs and preset
references, never file paths. The console forms cover the Amazon Security Lake
defaults; custom mappings are set through the API or CLI.

## Mapping spec reference (v1)

```json
{
  "spec_version": 1,
  "name": "okta_signins",
  "description": "Okta System Log sign-ins exported to the warehouse",
  "source": {
    "table": "security.okta_system_log",
    "incremental": true,
    "lookback_minutes": 60
  },
  "filters": [
    {
      "column": "event_type",
      "op": "in",
      "value": ["user.session.start", "user.authentication.sso"]
    }
  ],
  "fields": {
    "id": { "column": "uuid" },
    "observed_at": { "column": "published", "format": "timestamp" },
    "source": { "const": "okta" },
    "event_type": { "column": "event_type", "prefix": "okta." },
    "asset_id": {
      "coalesce": [{ "column": "actor.id" }, { "const": "okta:org" }]
    },
    "asset_type": { "const": "identity" },
    "owner": { "column": "actor.alternate_id" },
    "severity": {
      "column": "outcome.result",
      "map": { "FAILURE": "medium" },
      "default": "info"
    },
    "status": { "const": "observed" },
    "controls": { "const": ["SOC2-CC6.1", "ISO27001-A.8.5"] }
  },
  "attributes": {
    "ip": { "column": "client.ip_address" },
    "outcome": { "column": "outcome.result" }
  }
}
```

JSON is always accepted; `lake map --mapping` also reads `.yaml`/`.yml` when
PyYAML is installed. Specs are limited to 64 KiB.

### Top-level keys

| Key            | Required | Meaning                                                                                                                                                                                         |
| -------------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `spec_version` | yes      | Must be `1`.                                                                                                                                                                                    |
| `name`         | yes      | 1-64 lowercase letters, digits, `_`, `-`. Part of every event id, so keep it stable. Unique per connector.                                                                                      |
| `description`  | no       | Up to 500 characters.                                                                                                                                                                           |
| `source`       | yes      | `table` (1-3 dot-separated identifiers), `incremental` (default `true`), `lookback_minutes` (0-10080), `expand` (optional top-level list column: one evidence record per item, at most 100).    |
| `filters`      | no       | Up to 20 filters, all of which must match.                                                                                                                                                      |
| `fields`       | yes      | The evidence fields below.                                                                                                                                                                      |
| `rules`        | no       | Up to 32 [rules](#rules) that classify a row from its own values. The first match sets that row's outcome, control hints, and safeguard binding.                                                |
| `attributes`   | no       | Up to 64 extra values kept in `attributes` (keys are identifiers; names containing `secret`, `token`, `password`, `private_key`, or `api_key` are rejected because stored options redact them). |

### Fields

| Field               | Required | Becomes                                    | Notes                                                                                                                     |
| ------------------- | -------- | ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------- |
| `id`                | yes      | stable `event_id`                          | `{"column": ...}` or `{"columns": [...]}` (1-8). A row with every id column empty is an error.                            |
| `observed_at`       | yes      | `event_time` and the watermark             | One **top-level** column; `format` is `timestamp` (default), `epoch_ms`, or `epoch_s`.                                    |
| `asset_id`          | yes      | `entity.asset_id`                          | A row with no value is an error.                                                                                          |
| `source_account_id` | no       | Raw `tenant_id`, normalized source account | If declared, must resolve to a nonempty string or integer. Included in event identity; never changes the platform tenant. |
| `source`            | no       | `source`, `entity.org`                     | Defaults to the reader (`snowflake`, `databricks`, `clickhouse`, `iceberg`, `bigquery`).                                  |
| `event_type`        | no       | `event_type`                               | Defaults to `<source>.<name>`.                                                                                            |
| `asset_type`        | no       | `entity.asset_type`                        | Defaults to `lake_record`.                                                                                                |
| `owner`             | no       | `entity.asset_owner`                       | Defaults to `unassigned`.                                                                                                 |
| `environment`       | no       | `entity.environment`                       | Defaults to `unknown`.                                                                                                    |
| `severity`          | no       | `severity`                                 | Must resolve to `critical`, `high`, `medium`, `low`, `info`, or `none`; else `info`.                                      |
| `status`            | no       | `status`                                   | Must resolve to `pass`, `open`, `observed`, or `not_evaluated`; else `observed`.                                          |
| `controls`          | no       | `controls` (control hints)                 | A list constant, a list column, or a delimited string column with `split`.                                                |
| `safeguard_ids`     | no       | `safeguard_ids` (CCF binding)              | Same forms as `controls`. Every id must exist in `controls/safeguards.json`.                                              |
| `evidence_ref`      | no       | `evidence.evidence_ref`                    | Defaults to `lake://<table>/<id digest>`.                                                                                 |

Constants and map values for `severity` and `status` are checked against those
vocabularies when the spec loads. Constant safeguard ids are checked against the
CCF catalog when the spec loads. A row whose column-sourced safeguard id is not
in the catalog is reported as a mapping error and not emitted.

`not_evaluated` means the row needs review: it blocks a pass without asserting a
failure. `observed` carries no outcome at all. See
[CCF evaluation](COMMON_CONTROL_FRAMEWORK.md#review-and-evaluation-boundaries)
for how each outcome affects a safeguard.

Every event also carries `attributes.source_id` (the id value), `raw_sha256` (a
SHA-256 of the canonical JSON of the whole source row), `mapping`,
`mapping_spec_version`, `source_table`, `mapping_preset` when a preset was
used, and `mapping_rule` when a rule matched. `event_id` is `<source>-<name>-<hash of the id values>`, so re-reading a
row, or a newer version of the same finding, replaces the earlier event instead
of duplicating it. Declaring `source_account_id` also includes that account in
the hash, keeping identical source IDs from different accounts separate. Mappings
that omit the field retain their existing IDs and reader-provided source scope.

### Value expressions

Each field or attribute is an object with exactly one of:

- `column`: a column path. Identifiers are joined by `.`, with optional `[n]`
  array indexes, for example `actor.user.name` or `resources[0].uid`. Top-level
  column names match case-insensitively; JSON text (Snowflake `VARIANT`,
  Databricks `STRUCT` in `JSON_ARRAY` results) is decoded while resolving nested
  segments.
- `const`: a string, number, boolean, or list of strings.
- `coalesce`: a list of up to 8 `column`/`const` objects. The first non-empty
  value wins. Coalesce lists cannot be nested.

Optional modifiers: `map` (source value → output; numeric source values match
their integer text, so `severity_id` 4 matches `"4"`; without a `default`, an
unmapped value passes through unchanged), `default` (used when the value is
empty or not in `map`), `prefix`, and `split` (for `controls` and
`safeguard_ids` only).
There is no expression language: no functions, casts, or SQL fragments.

### Filters

`{"column": <top-level column>, "op": <op>, "value": <value>}` where `op` is
`eq`, `ne`, `in`, `not_in`, `is_null`, or `is_not_null`. Values are strings,
integers, or booleans (`in`/`not_in` take a list of up to 100). Filters are
pushed into the backend query as bound parameters and re-applied in Python to
every fetched row.

### Rules

A rule classifies one row from that row's own values:

```json
{
  "name": "sign_in_without_mfa",
  "when": [
    { "column": "status_id", "op": "eq", "value": 1 },
    { "column": "is_mfa", "op": "eq", "value": false }
  ],
  "status": "open",
  "severity": "medium",
  "controls": ["SOC2-CC6.1"],
  "safeguard_ids": ["SG-IDENTITY-001"]
}
```

- `name` follows the spec `name` rules and is unique within the spec. It is
  recorded in `attributes.mapping_rule`.
- `when` lists 1-8 conditions, and all of them must hold. Conditions use the
  filter operators, but `column` may be a nested path. Conditions are evaluated
  in Python only and never reach SQL; their top-level columns are added to the
  `SELECT`. A missing value fails every operator except `is_null`. Boolean and
  integer values match their text forms, so `"false"` from a JSON column matches
  `false`.
- A rule sets at least one of `status`, `severity`, `controls`, and
  `safeguard_ids`. Anything it does not set keeps the field-level value. An
  empty list clears it.
- Rules are tried in order, and the first match wins. A row that matches no rule
  keeps the field-level values.

Set the outcome and its safeguards in the same rule. An event's outcome applies
to every safeguard and control hint it carries. A rule that marks a row `open`
for MFA should not also tag a logging requirement.

## How a mapping becomes a query

For SQL backends the spec compiles to one statement:

```sql
SELECT <every top-level column the mapping reads>
FROM <table>
WHERE <filters> AND <observed_at column> >= <watermark bound>
ORDER BY <observed_at column>
LIMIT <max_rows_per_sync + 1>
```

- Only validated identifiers reach the SQL text. Snowflake and ClickHouse use
  strictly validated bare identifiers (Snowflake resolves them
  case-insensitively); Databricks and BigQuery quote them with backticks.
  PostgreSQL uses double quotes, so names must match the stored case.
- Values are bound by the driver: Snowflake `%(name)s` (pyformat, bound
  client-side by the connector), Databricks `:name` in the Statement Execution API
  `parameters` list, ClickHouse `{name:Type}` HTTP parameters on a `readonly=1`
  query, BigQuery `@name` query parameters (the watermark is a typed `TIMESTAMP`),
  PostgreSQL server-side parameters.
- Nested paths are never sent to the backend; the top-level column is fetched
  and the path is resolved in Python.
- A one-part table is qualified with the Databricks `catalog`.`schema`, the
  ClickHouse `database`, the BigQuery `dataset`, or the PostgreSQL `schema`
  (default `public`) from the connector settings.
  Snowflake resolves it against the connection's database and schema.

Iceberg and Parquet readers generate no SQL: filters and the bound become
pyiceberg row filters or pyarrow dataset expressions, so scans prune files and
partitions, and rows are then ordered by `observed_at` and cut to the per-sync
bound.

## Incremental reads and write mode

- An **incremental** mapping (`incremental: true`, the default) syncs in
  append mode: rows are upserted by `event_id` and history is kept. The
  connector's watermark is the newest `event_time` synced; the next sync reads
  rows with `observed_at >= watermark - lookback_minutes`. The bound is
  inclusive and ids are stable, so the overlap is re-read without duplicates.
- A **full re-read** mapping (`incremental: false`) syncs in snapshot mode: each
  sync replaces that connector's previous rows. All mappings on one connector
  must use the same mode.
- Each sync maps at most `options.max_rows_per_sync` rows per mapping (default
  50,000, oldest first). Readers request one additional row to detect overflow;
  that probe row is not published as evidence. Exactly reaching the limit is
  complete only when the probe finds no additional row. Iceberg and Parquet keep
  only the oldest rows within the limit while scanning; it does not bound the
  bytes scanned. With `source.expand`, the same limit also caps the evidence records a mapping produces.
- An incremental table with more rows than the limit is read **over several
  syncs**. Each sync continues at the first unread row, so scheduled syncs work
  through a backlog of any length. Until the end is reached, the run is partial,
  a `row_limit_exceeded` collection gap says where the next sync continues, and
  passes from that mapping are held at `not_evaluated`; known failures stay open.
  Once the whole table has been read, the held passes are released and the gap is
  removed from current evidence. The run history keeps each partial run.
- Reading continues only where nothing can be skipped. If more rows share one
  `observed_at` than the limit allows, one row expands past it, or the source
  returns times out of order, the position is held and the gap says to raise
  `max_rows_per_sync` or split the mapping.
- Choose a limit larger than the number of rows in one `lookback_minutes` window.
  With a smaller one, each round re-reads that window over several syncs and the
  runs in between are reported as partial.
- A **full re-read** mapping cannot be split across syncs. Over the limit it stays
  partial with its passes held: raise the limit within the
  [evaluation budget](AUDIT_SCALE.md), or split the mapping. Do not narrow a scope
  and claim that it covers the original population.
- `iceberg-parquet-lake` reads only the last `options.initial_window_days` days
  (default 30) on the first incremental sync, instead of the full history. Set it
  to `0` to read everything.
- Each mapping keeps its own read position, so a slow or large table neither
  holds back nor is skipped by the others. Rows that arrive later than
  `lookback_minutes` behind the newest row read from the same table are skipped.
  Raise `lookback_minutes` for sources with long delivery lag. Changing the
  connector's settings starts the read again.
- A mapping whose every fetched row fails to map fails the sync (the spec almost
  certainly does not match the table). Mixed valid and invalid rows produce a
  `not_evaluated` collection-gap row and mark the run partial. Positive outcomes
  from that mapping are held at `not_evaluated`, with the original outcome in
  `attributes.mapping_original_status`; known failures remain open. The gap has
  no safeguard binding. The same rows are read again on each sync, so repairing the
  rows clears the gap. `lake map --dry-run` lists the errors.

## OCSF presets

Presets are complete specs you reference as
`{"preset": "<name>", "source": {"table": "<table>"}}`. Any other keys you add
are merged on top (lists such as `filters` are replaced). All presets filter on
`class_uid`, so one table holding several OCSF classes splits cleanly. They use a
60-minute lookback.

Every OCSF preset requires source account scope from `cloud.account.uid` (legacy
Security Finding uses `cloud.account_uid`). The [OCSF 1.1 cloud schema](https://github.com/ocsf/ocsf-schema/blob/v1.1.0/objects/cloud.json)
makes account context optional; these presets require it to disambiguate cross-account IDs. For an
on-premises or other source, override `fields.source_account_id.column` with a
trusted account/organization identifier in the input. For a verified single-scope
table, an expanded spec may use a constant instead. Never substitute a shared
`unknown` scope. Missing scope is a mapping error.

The published [CloudTrail to OCSF 1.1.0 mapping](https://github.com/ocsf/examples/tree/main/mappings/markdown/AWS/v1.1.0/CloudTrail)
lists no `cloud.account.uid`. For sign-ins, `ocsf/authentication` then uses
`user.account.uid`, or `actor.user.account.uid`, which that mapping does fill.
API Activity and Account Change have no such fallback, because the actor can
belong to a different account than the one that changed. If your table lacks
`cloud.account.uid`, those rows are mapping errors until you override
`fields.source_account_id` with the account that recorded the event.

Assessed users, groups and resources must have their own identifiers. A cloud
account is not a fallback user or resource. Missing subjects are mapping errors,
which cannot produce a passing result through partial collection.

**Upgrade:** source account scoping changes the experimental OCSF preset event
IDs. Preserve existing evidence and re-ingest source history into a fresh lake. Replaying stored raw
rows alone does not rewrite their IDs. Avoid mixing old unscoped and new scoped
records in one assessment; generic mappings without the new field keep their IDs.

| Preset                           | OCSF class                             | OCSF version | Watermark         | Status                                              | Control hints                                                                     |
| -------------------------------- | -------------------------------------- | ------------ | ----------------- | --------------------------------------------------- | --------------------------------------------------------------------------------- |
| `ocsf/authentication`            | Authentication (3002)                  | 1.1.0        | `time_dt`         | Rules (see below); otherwise `observed`             | SOC2-CC6.1, ISO27001-A.8.5, ISO27001-A.8.15, NIST-800-53-IA-2, NIST-800-53-AU-2   |
| `ocsf/account_change`            | Account Change (3001)                  | 1.1.0        | `time_dt`         | Rules (see below); otherwise `observed`             | SOC2-CC6.2, SOC2-CC6.3, ISO27001-A.5.16, ISO27001-A.5.18, NIST-800-53-AC-2        |
| `ocsf/group_management`          | Group Management (3006)                | 1.1.0–1.10.0 | `time_dt`         | Rules (see below); otherwise `observed`             | SOC2-CC6.2, SOC2-CC6.3, ISO27001-A.5.16, ISO27001-A.5.18, NIST-800-53-AC-2        |
| `ocsf/user_management`           | User Management (3007)                 | 1.9.0–1.10.0 | `time_dt`         | Rules (see below); otherwise `observed`             | SOC2-CC6.2, SOC2-CC6.3, ISO27001-A.5.16, ISO27001-A.5.18, NIST-800-53-AC-2        |
| `ocsf/role_management`           | Role Management (3008)                 | 1.9.0–1.10.0 | `time_dt`         | Rules (see below); otherwise `observed`             | SOC2-CC6.2, SOC2-CC6.3, ISO27001-A.5.16, ISO27001-A.5.18, NIST-800-53-AC-2        |
| `ocsf/api_activity`              | API Activity (6003)                    | 1.1.0        | `time_dt`         | `observed`                                          | SOC2-CC7.2, ISO27001-A.8.15, ISO27001-A.8.16, NIST-800-53-AU-2, NIST-800-53-AU-12 |
| `ocsf/detection_finding`         | Detection Finding (2004)               | 1.1.0        | `time_dt`         | `status_id` New/In Progress → open, Resolved → pass | SOC2-CC7.2, SOC2-CC7.3, ISO27001-A.8.16, NIST-800-53-SI-4                         |
| `ocsf/vulnerability_finding`     | Vulnerability Finding (2002)           | 1.1.0        | `time_dt`         | `status_id` as above                                | SOC2-CC7.1, ISO27001-A.8.8, NIST-800-53-RA-5, NIST-800-53-SI-2                    |
| `ocsf/compliance_finding`        | Compliance Finding (2003)              | 1.1.0        | `time_dt`         | `compliance.status_id` Pass → pass, Fail → open     | SOC2-CC7.1, ISO27001-A.8.9, NIST-800-53-CM-6, NIST-800-53-CA-7                    |
| `ocsf/vulnerability_finding_1_3` | Vulnerability Finding (2002)           | 1.3.0–1.10.0 | `time_dt`         | As `ocsf/vulnerability_finding`, per resource       | SOC2-CC7.1, ISO27001-A.8.8, NIST-800-53-RA-5, NIST-800-53-SI-2                    |
| `ocsf/compliance_finding_1_3`    | Compliance Finding (2003)              | 1.3.0–1.10.0 | `time_dt`         | As `ocsf/compliance_finding`, per resource          | SOC2-CC7.1, ISO27001-A.8.9, NIST-800-53-CM-6, NIST-800-53-CA-7                    |
| `ocsf/security_finding`          | Security Finding (2001, legacy)        | 1.0.0-rc.2   | `time` (epoch ms) | `state_id` New/In Progress → open, Resolved → pass  | SOC2-CC7.2, ISO27001-A.8.16, NIST-800-53-SI-4                                     |
| `ocsf/device_inventory`          | Device Inventory Info (5001)           | 1.5.0        | `time` (epoch ms) | `observed`                                          | ISO27001-A.5.9, NIST-800-53-CM-8                                                  |
| `ocsf/config_state`              | Device Config State (5002, deprecated) | 1.5.0        | `time` (epoch ms) | `observed`                                          | ISO27001-A.8.9, NIST-800-53-CM-6                                                  |
| `ocsf/data_security_finding`     | Data Security Finding (2006)           | 1.5.0        | `time` (epoch ms) | `observed`                                          | SOC2-C1.1, ISO27001-A.8.12                                                        |
| `ocsf/incident_finding`          | Incident Finding (2005)                | 1.5.0        | `time` (epoch ms) | `observed`                                          | SOC2-CC7.3, SOC2-CC7.4, ISO27001-A.5.26, NIST-800-53-IR-4                         |

OCSF 1.3.0 deprecated `resource` on findings in favor of the `resources` list, and
1.9.0 deprecated Account Change in favor of User Management. For data in the newer
form, use the `_1_3` finding presets, `ocsf/user_management` and
`ocsf/role_management`. Use one finding preset per table: a row without the
list it reads is a mapping error, never a silent skip. The `_1_3` presets set
`source.expand` to `resources`, so a finding that names several resources is
evidence for each one. A resource without a `uid`, or a list of more than 100, is a
mapping error. If a later version of a finding drops a resource, the earlier record
for that resource stays until it goes stale.

An Update event that shows a grant only in `updated_user` or `updated_group`, or a
group Update that lists only `policies` or `iam_roles`, stays `observed`. Class and activity numbers follow the
[1.10.0 schema](https://schema.ocsf.io/1.10.0/).

Any other finding state is `not_evaluated`: suppressed, archived, deleted, unknown or
missing, and a compliance `Warning`. None of these shows that the problem was fixed,
so each blocks a pass that another finding on the same asset would support.

Severity comes from OCSF `severity_id` (1 Informational → info, 2 → low,
3 → medium, 4 → high, 5 Critical and 6 Fatal → critical; 0 and 99 → info). Control
hints are ids from `controls/catalog.json`. Security Hub `compliance.control`
values (for example `IAM.6`) are kept in `attributes`, not treated as GRC Lake
controls.

Amazon Security Lake's native CloudTrail source does not write Group Management
(3006) events. Its source version 2 mapping covers Authentication, Account
Change, and API Activity
([OCSF CloudTrail mappings](https://github.com/ocsf/examples/tree/main/mappings/markdown/AWS/v1.1.0/CloudTrail)).
Use `ocsf/group_management` for directory or identity-provider logs that you
normalize to OCSF yourself or receive through a Security Lake custom source.

### Discovery, data-security and incident observations

The four 1.5.0 presets target the upstream
[release tag `1.5.0`](https://github.com/ocsf/ocsf-schema/tree/78bf68a24b38c0d6441ddd13b9028c1b1eb53f07),
pinned to `78bf68a24b38c0d6441ddd13b9028c1b1eb53f07`. That tag's
`version.json` contains `1.6.0-dev`; the provenance label here identifies the
release tag, not that internal file. Input `metadata.version` is retained
separately from the preset's source release and revision.

The source contracts are
[Device Inventory Info](https://github.com/ocsf/ocsf-schema/blob/78bf68a24b38c0d6441ddd13b9028c1b1eb53f07/events/discovery/inventory_info.json),
[Device Config State](https://github.com/ocsf/ocsf-schema/blob/78bf68a24b38c0d6441ddd13b9028c1b1eb53f07/events/discovery/config_state.json),
[Data Security Finding](https://github.com/ocsf/ocsf-schema/blob/78bf68a24b38c0d6441ddd13b9028c1b1eb53f07/events/findings/data_security_finding.json), and
[Incident Finding](https://github.com/ocsf/ocsf-schema/blob/78bf68a24b38c0d6441ddd13b9028c1b1eb53f07/events/findings/incident_finding.json).
Config State is deprecated upstream since 1.5.0; prefer Compliance Finding for
new producers. It remains available for existing source tables.

These presets require `metadata.uid`, `cloud.account.uid` and epoch-millisecond
`time`. OCSF permits producers to omit some of these identifiers; this bounded
mapping profile requires them for replay and source-account separation. Device
rows additionally require `device.uid`; data-security rows require
`finding_info.uid`. Missing identifiers or invalid timestamps produce mapping
errors and partial-collection gaps through the reader. The mapper is not a full
OCSF schema validator, and does not enforce the input's declared schema version.

Device rows describe a host. Data-security rows describe a finding record and
incident rows describe an event instance (`lake_record`), not a selected affected
resource. Full resource/finding lists remain in attributes; no first-resource
selection silently narrows the claimed population. The original workflow status,
product version, source schema version, preset revision, raw content hash and
source-account scope remain available for review.

All four presets emit `observed` with no safeguard binding. Inventory presence,
a configuration snapshot, an alert, suppression, resolution or incident closure
cannot establish control effectiveness. Unknown or absent posture fields never
become passes; control hints are navigation context only. Assess specific controls
using separately qualified, explicitly bound evidence. These synthetic
interchange tests do not qualify a live lake provider or approve framework mappings.

### OCSF events in the Common Control Framework

Some presets bind specific events to
[CCF safeguards](COMMON_CONTROL_FRAMEWORK.md). Framework requirements then come
from each safeguard's reviewed crosswalk, not from the preset's control hints.
The binding asserts only what the event shows:

> **Two kinds of safeguard:** the broad safeguards below declare no
> `required_evidence_types`, so the CCF evaluator reports `not_evaluated` for
> them whatever the event outcome
> ([#1181](https://github.com/koda-ai-studio/grc-lake/issues/1181)). Sign-ins,
> vulnerability findings and compliance checks also bind to a narrow safeguard
> that does declare its evidence type and reaches `pass` or `fail`:
> `SG-MFASIGNIN-001`, `SG-VULNFINDINGS-001` and `SG-CONFIGCHECK-001`. Their
> framework mappings are `supporting`, so they report operating results but
> [never count toward a requirement](reviews/OCSF_MAPPING_REVIEW.md).
> `lake map --dry-run` lists the bindings that cannot be evaluated in
> `unevaluable_safeguards`.

| Preset                       | Rule                           | When                                                                                                                            | Outcome                            | Safeguard                                               |
| ---------------------------- | ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------- | ------------------------------------------------------- |
| `ocsf/authentication`        | `mfa_sign_in`                  | `activity_id` 1 Logon, `status_id` 1 Success, `is_mfa` true                                                                     | `pass`                             | `SG-IDENTITY-001`, `SG-MFASIGNIN-001`                   |
| `ocsf/authentication`        | `sign_in_without_mfa`          | `activity_id` 1 Logon, `status_id` 1 Success, `is_mfa` false                                                                    | `open` (medium)                    | `SG-IDENTITY-001`, `SG-MFASIGNIN-001`                   |
| `ocsf/authentication`        | `sign_in_with_unknown_mfa`     | `activity_id` 1 Logon, `status_id` 1 Success, no `is_mfa` value                                                                 | `not_evaluated`                    | `SG-IDENTITY-001`, `SG-MFASIGNIN-001`                   |
| `ocsf/account_change`        | `privilege_grant`              | `activity_id` 7 Attach Policy, `status_id` 1 Success                                                                            | `not_evaluated`                    | `SG-IDENTITY-002`                                       |
| `ocsf/group_management`      | `group_privilege_grant`        | `activity_id` 1, 3, 7, 10 or 12 (assign privileges, add user or subgroup, attach policies, assign roles), `status_id` 1 Success | `not_evaluated`                    | `SG-IDENTITY-002`                                       |
| `ocsf/group_management`      | `group_update_with_privileges` | `activity_id` 9 Update that lists `privileges`, `status_id` 1 Success                                                           | `not_evaluated`                    | `SG-IDENTITY-002`                                       |
| `ocsf/user_management`       | `user_privilege_grant`         | `activity_id` 10, 14 or 16 (attach policies, assign privileges or roles), `status_id` 1 Success                                 | `not_evaluated`                    | `SG-IDENTITY-002`                                       |
| `ocsf/user_management`       | `user_update_with_*`           | `activity_id` 2 Update that lists `privileges`, `policies` or `iam_roles`, `status_id` 1 Success                                | `not_evaluated`                    | `SG-IDENTITY-002`                                       |
| `ocsf/role_management`       | `role_privilege_grant`         | `activity_id` 4, 6 or 8 (assign privileges or resources, attach policies), `status_id` 1 Success                                | `not_evaluated`                    | `SG-IDENTITY-002`                                       |
| `ocsf/role_management`       | `role_update_with_*`           | `activity_id` 2 Update whose `updated_role` lists `privileges` or `policies`, `status_id` 1 Success                             | `not_evaluated`                    | `SG-IDENTITY-002`                                       |
| `ocsf/vulnerability_finding` | `vulnerability_management`     | `resource.type` `AwsEc2Instance`, `AWS::EC2::Instance` or `AwsEcrContainerImage`                                                | unchanged (`status_id`)            | `SG-VULNERABILITYMANAGEMENT-001`, `SG-VULNFINDINGS-001` |
| `ocsf/compliance_finding`    | `configuration_baseline`       | `resource.type` `AwsEc2Instance` or `AWS::EC2::Instance`                                                                        | unchanged (`compliance.status_id`) | `SG-CONFIGBASELINE-001`, `SG-CONFIGCHECK-001`           |

The `_1_3` finding presets apply the same rules to each entry in `resources`.

All other rows remain `observed` or keep their finding status, carry the
preset's control hints, and bind no safeguard. That includes failed sign-ins,
logoffs, failed grants, other account lifecycle
changes, group removals and creations, all API activity, all detection findings,
and findings on resource types the rules do not list.
When a sign-in or grant has no `status_id`, as in the published CloudTrail mapping, the
`*_status_text` rules apply the same outcomes to `status` `Success`. A `status_id` that is present always decides.
A failed sign-in records an attempt, not a failed control. Once the evidence
contract is reviewed, a user passes only when every retained successful logon for that user used MFA. That does not show
MFA is enforced on paths the source never recorded. One successful logon
without MFA fails the user. A privilege grant shows that
access changed. It does not show whether the change was authorized, so it
blocks a pass on access review until someone reviews it. It is not reported as
a failure. Adding a user to a group and assigning privileges to a group are
privilege grants in the same sense; the group is the asset under review. Rows
that match a rule keep only the control hints that rule concerns. For example,
an MFA verdict does not tag the logging requirements.

The authentication and account-change presets use the `identity_user` asset
type, and the group-management preset uses `identity_group`. The safeguards
they bind accept both. The CCF assessment counts every identity it observes. A
user who appears only in account-change events, or a group, therefore stays
unassessed for MFA rather than passing.
Proposed crosswalk mappings, such as SG-IDENTITY-001 to ISO27001-A.8.5, are
never attested. Review them through [mapping review](MAPPING_REVIEW.md).

Some sources report `is_mfa: false` for federated sign-ins whose MFA happened
at the identity provider. Before relying on `open` results, check how your
source populates `is_mfa`. Replace the rules if your source needs different
ones. Add `"rules": []` to return to presence-only mapping:

```json
{
  "preset": "ocsf/authentication",
  "source": { "table": "sec.ocsf_auth" },
  "rules": []
}
```

#### Resource types in finding and API activity presets

A safeguard applies only to the asset types it lists, and vendor resource types
such as `AwsEc2Instance` appear in none of them. The finding presets
(detection, vulnerability, compliance, and security findings) and
`ocsf/api_activity` therefore translate the vendor type to a catalog asset type
when there is a clear equivalent:

| Security Hub type (findings) | CloudTrail type (API activity) | Asset type        |
| ---------------------------- | ------------------------------ | ----------------- |
| `AwsEc2Instance`             | `AWS::EC2::Instance`           | `host`            |
| `AwsEcrContainerImage`       | (none)                         | `container_image` |
| `AwsS3Bucket`                | `AWS::S3::Bucket`              | `s3_bucket`       |
| `AwsIamRole`                 | `AWS::IAM::Role`               | `iam_role`        |
| `AwsIamUser`                 | `AWS::IAM::User`               | `identity_user`   |
| `AwsIamGroup`                | `AWS::IAM::Group`              | `identity_group`  |

All five presets share this table. The assessment treats an asset seen under two
types as ambiguous and evaluates none of its bindings. One EC2 instance named in
an Inspector finding, a Security Hub check, a GuardDuty detection, and a
CloudTrail call keeps the single type `host`. The `iam_role` translation also
matches the type the `aws-posture` connector gives the same role ARN. Any other
type, such as `AwsAccount`, `AwsLambdaFunction`, or `AwsIamPolicy`, passes
through unchanged. Such an asset is not counted for any safeguard and binds
none. The original value is kept in `attributes.resource_type`.

Only two finding rules bind a safeguard, and they keep the finding's own status:

- A vulnerability finding on an EC2 instance or ECR container image is evidence
  for `SG-VULNERABILITYMANAGEMENT-001`. New and In Progress findings are open,
  Resolved findings pass, and any other state, such as Suppressed, is
  `not_evaluated`.
- A compliance check on an EC2 instance is evidence for `SG-CONFIGBASELINE-001`.
  The preset treats the source's checks, such as AWS Foundational Security Best
  Practices, as the configuration baseline. Confirm that they match the baseline
  you define before you rely on a pass. Warning results are
  `not_evaluated`.

Translated types also count toward each safeguard's observed population. An EC2
instance that appears only in a detection finding is applicable to the
vulnerability safeguard and stays unassessed there. It does not pass. Detection
findings bind nothing because an open detection is not a monitoring failure.
Legacy security findings (OCSF 1.0.0-rc.2) bind nothing because they mix
detections, vulnerabilities, and checks. `SG-CONFIGBASELINE-001` lists
`cloud_policy`, `cloud_resource`, `host`, and `service`, so a check on an S3
bucket or IAM role does not bind it. The vulnerability safeguard's crosswalk
maps reviewed requirements such as SOC 2 CC7.1 and ISO 27001 A.8.8. The baseline
safeguard's reviewed requirements are NIST CSF PR.PS-01 and NIST 800-171
configuration requirements. Its mappings to ISO 27001 A.8.9 and NIST 800-53 CM-6
are proposed and are not attested.

To bind other resource types, override `fields.asset_type` with a map that
covers them and replace `rules`, keeping each bound type in the safeguard's
`asset_types`.

Amazon Security Lake source version 2 writes OCSF 1.1.0 and source version 1
writes OCSF 1.0.0-rc.2
([AWS: OCSF in Security Lake](https://docs.aws.amazon.com/security-lake/latest/userguide/open-cybersecurity-schema-framework.html)).
The 1.1.0 presets use 1.1.0 paths such as `cloud.account.uid` and
`finding_info.uid`. For OCSF 1.0.0-rc.2 tables other than Security Hub findings,
override the paths that changed: `cloud.account_uid`, API Activity `class_uid`
3005 instead of 6003, and `time`/`epoch_ms` if `time_dt` is absent. For example:

```json
{
  "preset": "ocsf/api_activity",
  "source": { "table": "ocsf.cloudtrail_v1" },
  "filters": [{ "column": "class_uid", "op": "eq", "value": 3005 }],
  "fields": { "observed_at": { "column": "time", "format": "epoch_ms" } },
  "attributes": { "cloud_account": { "column": "cloud.account_uid" } }
}
```

Class and attribute names follow the OCSF schema browser for
[1.1.0](https://schema.ocsf.io/1.1.0/) and
[1.0.0-rc.2](https://schema.ocsf.io/1.0.0-rc.2/).

## Per-backend setup (least privilege)

Every reader only issues reads. Nothing is created, altered, or deleted in the
customer lake. Credentials are references (environment variable names or the
runtime's cloud identity) and are never stored.

### Snowflake

Grant a dedicated role `USAGE` on the warehouse, database, and schema, and
`SELECT` on each mapped table or view. Nothing else is needed; the GRC Lake views
are not required in mapping mode. Authentication is unchanged: key-pair or OAuth
service user, see [CONNECTORS.md](CONNECTORS.md#connector-runner) and
[LIVE_CLOUD_POC.md](LIVE_CLOUD_POC.md).

### Databricks

`CAN USE` on one SQL warehouse, plus `USE CATALOG`, `USE SCHEMA`, and `SELECT` on
each mapped table. The service principal, OAuth M2M flow, and required
connection fields (`host`, `warehouse_id`, `catalog`, `schema`, `client_id`,
`client_secret_ref`) are the same as for the views
([CONNECTORS.md](CONNECTORS.md#databricks-evidence-lake-preview)).

### ClickHouse

A user with `SELECT` on each mapped table. Every query is sent with `readonly=1`,
and the host must resolve to a public address.

### Iceberg with AWS Glue, including Amazon Security Lake (`iceberg-parquet-lake`, preview)

Credentials: `catalog_type: "glue"`, `region`, and optionally `role_arn`,
`external_id`, and `catalog_id` (the 12-digit account that owns the catalog).
Without `role_arn`, the runtime's AWS identity is used through the standard
provider chain.

The role needs `glue:GetDatabase` and `glue:GetTable` on the lake database and
tables, `s3:GetObject` and `s3:ListBucket` on the table data and metadata
prefixes, and `kms:Decrypt` when the data uses a customer-managed key. If Lake
Formation governs the database, grant the role `DESCRIBE` and `SELECT` there as
well. For Amazon Security Lake, a subscriber with **data access** fits.

pyiceberg reads Iceberg metadata and data files straight from S3; it does not
use Lake Formation credential vending. This has not been verified against a
Lake Formation-governed Security Lake account.

Security Lake collects CloudTrail management events, which include sign-ins, only
in an AWS Organization, with an organization trail and a delegated administrator
other than the management account
([AWS: multiple accounts](https://docs.aws.amazon.com/security-lake/latest/userguide/multi-account-management.html)).
On 2026-12-28 AWS refused that source for a standalone account and for a
one-account organization.

Without a mapping, a Glue catalog defaults to the Security Lake source version 2
tables for the region, `amazon_security_lake_glue_db_<region>.amazon_security_lake_table_<region>_<source>_2_0`:

- `cloud_trail_mgmt` → `ocsf/authentication`, `ocsf/account_change`, `ocsf/api_activity`
- `sh_findings` → `ocsf/detection_finding`, `ocsf/vulnerability_finding`, `ocsf/compliance_finding`

`options.security_lake_sources` narrows the set (a list, or a comma-separated
string from the console). Security Lake source version 1 tables are Hive-style
Parquet rather than Iceberg; read them with `catalog_type: "parquet"` and the
`ocsf/security_finding` preset.

Glue and S3 calls go to the AWS regional endpoints; no endpoint override is
accepted, and the reader ignores storage settings (endpoint, proxy, signer,
FileIO class) carried in table metadata. Every metadata, manifest, and data
location must be an `s3://` (or `s3a://`, `s3n://`) URI; HTTP and other schemes
are refused. A local `file:` location or bare path is accepted only in local and
CLI mode, where the operator owns the disk, and refused in hosted server mode.
In hosted server mode `role_arn` and `external_id` are required (see
[Hosted connector credentials](SERVER_AUTH.md#hosted-connector-credentials)).

### Iceberg REST catalog

Credentials: `catalog_type: "rest"`, `uri` (HTTPS, resolving to a public
address), `warehouse`, and `credential_ref`, the name of an environment variable
holding a short-lived bearer token (default `GRC_LAKE_ICEBERG_TOKEN`). The client
is the hardened one used by [Iceberg publication](ICEBERG_REST.md): no redirects,
no endpoint relocation, no refresh credentials. The token needs read access
(load table and scan) to the mapped namespaces only. From the catalog's config
and table responses the reader keeps only vended storage credentials, their
expiry, and the region (`s3.access-key-id`, `s3.secret-access-key`,
`s3.session-token`, `s3.region`, their `client.*` forms, and
`gcs.oauth2.token`/`gcs.oauth2.token-expires-at`); endpoint, proxy, signer,
role, retry, and FileIO settings are dropped. Storage locations must be `s3://`,
or `gs://` when `warehouse` itself is a `gs://` location; HTTP and other schemes
are refused, and local `file:` warehouses (such as a loopback test catalog) work
only in local and CLI mode. The catalog must still scope vended credentials to read.
In hosted server mode `credential_ref` is required and must pass the
[secret-reference policy](SERVER_AUTH.md#hosted-connector-credentials).

### Parquet on S3 or local disk

Credentials: `catalog_type: "parquet"`, `path` (`s3://bucket/prefix`) or
`options.parquet_paths` (`{"<table>": "s3://..."}` for several tables), and
optionally `region`, `role_arn`, and `external_id`. The role needs `s3:ListBucket`
on the prefix and `s3:GetObject` on its objects. Hive-style partition
directories (`region=us-east-1/...`) become filterable columns.

Local paths are refused unless `GRC_LAKE_LAKE_LOCAL_ROOT` names the directory
they may read, and resolved paths cannot escape it. In hosted server mode each
tenant may read only `$GRC_LAKE_LAKE_LOCAL_ROOT/<tenant_id>`, and S3 paths need
`role_arn` plus `external_id`. Anything other than `s3://` or an absolute local
path is rejected.

### BigQuery (`bigquery-evidence-lake`, preview)

Install the `bigquery` extra (`pip install 'grc-lake[bigquery]'`).
Credentials: `project_id` (the project that runs the queries), and optionally
`dataset` (qualifies one-part table names) and `location`. Authentication is
Application Default Credentials: workload identity, an attached service
account, or `gcloud auth application-default login` for a trial. No key file is
configured in GRC Lake. Set `impersonate_service_account` to have that identity
impersonate a service account in your project; hosted server mode requires it,
and there a fully qualified table in another project than `project_id` needs
`options.allow_cross_project: true`.

Grant `roles/bigquery.jobUser` on the query project and
`roles/bigquery.dataViewer` on the source dataset or tables. Views also need
read access to their underlying tables unless they are authorized views. Each
query sets `maximum_bytes_billed` (`options.maximum_bytes_billed`, default
10 GiB), so a scan above the cap fails instead of running.

### PostgreSQL (`postgres-evidence-db`, preview)

Install the `server` extra (`pip install 'grc-lake[server]'`), which includes the
driver. Credentials: `host`, `database`, `user`, and `credential_ref` (the name of
the variable that holds the role's password), and optionally `port`, `schema`
(qualifies one-part table names), and `ca_file_ref`. Create a dedicated role:

```sql
CREATE ROLE grc_lake_reader LOGIN PASSWORD '...';
GRANT CONNECT ON DATABASE security TO grc_lake_reader;
GRANT USAGE ON SCHEMA evidence TO grc_lake_reader;
GRANT SELECT ON evidence.mfa_accounts TO grc_lake_reader;
```

Map `observed_at` to a `timestamptz` or `timestamp` column, or to an epoch number
with `format`. A `timestamp` without a zone is read as UTC. To join tables or
convert text dates, create a view and map that. An index on the time column keeps
incremental reads cheap.

- **Read-only.** Each mapping runs in a read-only transaction with a statement
  timeout (`options.statement_timeout_seconds`, default 300, maximum 3600). Point
  the connector at a replica if the primary is busy.
- **Verified TLS.** The server certificate and host name are always checked,
  against the operating system's CA bundle or the file named by `ca_file_ref`.
  Managed databases that use their own CA, such as Amazon RDS, need `ca_file_ref`.
  `sslmode: disable` is accepted only for a loopback server outside hosted mode.
  `PG*` environment variables do not redirect or weaken the connection.
- **Row-level security.** If a policy would hide rows from the role, PostgreSQL
  refuses the query and the sync fails, instead of a partial table looking
  complete. A view that runs with its owner's rights can still hide rows, so check
  the filters of any view you map.
- **Hosted mode.** The host must resolve to public addresses, and the connection
  is pinned to them. An operator who runs the server beside a private database can
  list exact host names in `GRC_LAKE_POSTGRES_PRIVATE_HOSTS` (comma-separated).
  Every organization on that server can then connect to them with its own
  credentials. References must use the organization's own prefix, because names
  that start with `PG` or `POSTGRES` are reserved for the server.

The reader is tested against a local PostgreSQL 16 server. MySQL, SQL Server, and
Redshift are not supported.

## Limits and follow-ups

- Mapping mode is not yet verified against live Snowflake, Databricks, or
  ClickHouse accounts, and the two new readers are preview until they are
  verified against live Security Lake, REST, S3 Parquet, and BigQuery sources, and
  against more than one bounded Glue read.
- One watermark per connector (see [Incremental reads](#incremental-reads-and-write-mode)).
- **Test connection** reads at most one row from each mapped table. For BigQuery
  it is a dry run instead, which checks the query and access, reads no rows, and
  is not billed. The probe record includes the estimated bytes and whether a full
  read would exceed `maximum_bytes_billed`. These probes are tested with local
  tables and fake provider responses, not live accounts.
- Iceberg and Parquet reads scan the matching files in small groups and keep only
  the oldest rows up to the row limit in memory. Every matching file is still
  read, so filters and partitions still decide how long a sync takes.
- There is no console editor for custom mapping JSON yet. Use `lake map --dry-run`
  and the API/CLI `options`.
