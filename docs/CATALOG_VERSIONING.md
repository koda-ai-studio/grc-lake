# Catalog versioning & audit pinning

Frameworks and controls are living artifacts. Regulations get revised, mappings
get re-reviewed, controls are retired and superseded. An audit must be able to
state **exactly** which control text and which framework version were in force
during its window — and reproduce that view later. This is how compliance platforms pin
an audit to a control library version and how CSPM rule packs ship versioned,
checksummed content.

GRC Lake makes the control catalog **bivalent-temporal** without changing the
shape of the active set.

## The model

### Frameworks (`frameworks/registry.json`)

Each framework already declares `version`, `effective_date`, `superseded_by`,
plus provenance (`official_source_url`, `source_sha256`, `pulled_at`,
`sync_cadence_days`). The sync job re-fetches publisher pages and records their
body hashes in `frameworks/source-observations.json`, with an append-only ledger
in `frameworks/source-observation-history.jsonl`. These are fetched-page
observations, not reviewed normative sources. They never replace the registry's
`source_sha256` or `pulled_at`, approve mappings, or refresh the catalog lock.
The first observation of a URL is recorded even when its bytes match a reviewed
source pin. Re-fetching identical bytes at the same URL leaves both files
unchanged; fetch errors preserve the previous observation and are reported.
A human source/pack review is still required before changing reviewed pins.

Recognized AWS WAF and Cloudflare challenge responses are collection errors,
including challenges returned with a successful HTTP status. The fetcher checks
provider response headers and challenge-specific HTML scripts before hashing.
It does not execute scripts or attempt to solve challenges. These errors are
reported as transient publisher unavailability, with no immediate retry; other
sources continue and existing observations and history remain unchanged.
Ordinary Cloudflare background JavaScript detection is not a challenge page.
Detection covers known markers, not every possible interstitial.

See the [2026-12-08 source verification](qualification/framework-sources/2026-12-08.md)
for a bounded recheck of the observations merged in #1270. A changed page hash
does not establish a framework revision, and a blocked fetch does not verify an
older hash. Historical response bodies were not retained, so those hashes cannot
be retroactively classified from this recheck alone.

### Controls (`controls/catalog.json` + `controls/history.jsonl`)

`controls/catalog.json` stays the **current** set — one row per `control_id`.
Every control now carries version fields (schema `trustops.control.v2`):

| field              | meaning                                     |
| ------------------ | ------------------------------------------- |
| `version`          | semver of this control version (`1.0.0`)    |
| `valid_from`       | ISO date the version took force             |
| `valid_to`         | ISO date it was retired (`null` = in force) |
| `supersedes`       | `control_id@version` this version replaced  |
| `superseded_by`    | successor reference, set on retirement      |
| `change_reason`    | why this version exists                     |
| `lifecycle_status` | `active` \| `draft` \| `retired`            |

`controls/history.jsonl` is an **append-only** ledger of retired versions.
Retiring never deletes — it closes `valid_to`, stamps `lifecycle_status=retired`,
and appends the row to history. Past findings and snapshots keep referencing the
old version id, so historical audits stay reproducible while new evaluations use
the latest version.

```python
from security_lakehouse.catalog_versions import retire_control

# Retire SOC2-CC6.1 v1.0.0 and replace it with a revised body (auto v1.1.0).
retire_control(
    "SOC2-CC6.1",
    change_reason="AICPA 2025 points-of-focus revision",
    successor={**revised_control_body},
)
```

## Querying history & point-in-time

```bash
# Every version of a control (retired + active), oldest-first
grc-lake controls history --control-id SOC2-CC6.1

# The exact control versions in force on an audit date
grc-lake controls as-of --date 2026-03-15
```

`controls_as_of(date)` reconstructs the set of control versions where
`valid_from <= date` and (`valid_to` is null or `date < valid_to`). This is the
query an audit pins to.

## The catalog bundle (content-addressed lock)

A **catalog bundle** is the lockfile that ties an audit to a point in catalog
evolution: a deterministic sha256 over the framework registry + active controls

- reviewed crosswalk, with per-component digests.

```bash
grc-lake catalog bundle            # print the active bundle header
grc-lake catalog bundle --as-of 2026-03-15   # historical reconstruction
grc-lake catalog lock              # (re)write controls/bundle.lock.json
grc-lake catalog verify            # CI guard: catalog vs committed lock
```

`controls/bundle.lock.json` is committed. `make validate` runs `catalog verify`,
so any edit to a framework, control, or crosswalk entry that isn't reflected in
the lockfile fails CI and forces human ratification — the same drift-ratification
pattern the framework sync job uses.

Component digests cover **full bodies**, so even a title fix that skipped a
version bump drifts the lock.

## Audit pinning

`write_assessment_snapshot()` embeds the active catalog bundle under
`catalog_bundle`. Because the snapshot's `assessment_hash` covers every field,
the pin is tamper-evident along with the rest of the hash-chained snapshot
ledger. Re-running an assessment against a snapshot reproduces the exact controls
and framework versions it was evaluated with.

## API (headless / agent)

| route                                       | returns                             |
| ------------------------------------------- | ----------------------------------- |
| `GET /api/v1/catalog/bundle?as_of=&full=`   | bundle header (or full manifest)    |
| `GET /api/v1/controls/as-of?as_of=`         | control versions in force on a date |
| `GET /api/v1/controls/{control_id}/history` | every version of a control          |
