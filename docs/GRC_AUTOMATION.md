# GRC Automation

GRC Lake runs the compliance loop on evidence you hold: it connects read-only
sources, evaluates controls on a schedule, opens remediation work, and freezes
proof for auditors.

## The closed loop

```mermaid
flowchart LR
  Connect[Connect sources] --> Ingest[Ingest on schedule]
  Ingest --> Evaluate[Evaluate controls]
  Evaluate --> Detect[Detect gaps]
  Detect --> Remediate[Remediate + POA&M]
  Remediate --> Prove[Prove + SPRS + audit room]
  Prove --> Connect
```

Every step is reachable via **API**, **MCP**, **scheduler**, and **console** — same contract,
no special surfaces.

## What ships today

| Capability                                                                              | Automation surface                                                         |
| --------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| Framework packs (counts in [Framework coverage](FRAMEWORK_COVERAGE.md))                 | `frameworks sync-packs`, eval engine                                       |
| **Continuous ingestion** (per-connector `sync_schedule`, lake eval every 6h by default) | Scheduler, connector runners, lake eval                                    |
| **Remediation + evidence requests**                                                     | API, UI, MCP write tools                                                   |
| **POA&M + SPRS** (CMMC / NIST 800-171)                                                  | `GET /api/v1/gov-compliance/sprs`, `POST /api/v1/gov-compliance/poam/sync` |
| **Audit readiness score**                                                               | Platform API + audit room                                                  |
| **Agent harness**                                                                       | MCP tools with approval gates                                              |
| **Executive PDF**                                                                       | Snapshot export                                                            |

## From finding to verified fix

The **Findings to fix tasks** workflow template runs each time a sync brings in new
evidence and controls are re-evaluated:

1. **Retest.** `check.task_retests` checks open fix tasks against the latest evidence and
   lists the ones ready to verify, with a reason for each one that is not. A task opened from
   a finding is ready only when the same record was collected again and passes.
2. **Find.** `check.open_findings` lists failing evidence records that have no open task and
   are not already awaiting approval. One record can fail several controls; it stays one item.
3. **Approve.** `gate.approval` pauses the run. In server mode, whoever started the run
   cannot approve it.
4. **Fix.** `action.create_task` opens one task per finding. A finding fixed in the meantime
   gets no task, and running it again does not create duplicates.

No step closes a task. A task closes only when an independent person verifies it against
evidence collected after the task was created.

Any action can repeat this way. Set `for_each` to the id of an upstream step that outputs a
list, and read fields as `{{item.asset_owner}}`:

```json
{
  "id": "task",
  "node_type": "action.create_task",
  "for_each": "find",
  "params": {
    "violation_id": "{{item.violation_id}}",
    "owner": "{{item.asset_owner}}",
    "due_in_days": 14
  }
}
```

A run handles up to 25 items by default and 100 at most, and says when more are waiting. If
one item fails, or its receiver refuses the message, the others still run and the step is marked failed. Rejected findings are
proposed again on the next run; dismiss a finding to stop that. Fix tasks need server mode.

## Headless agent verbs

Agents with `GRC_LAKE_API_URL` + `GRC_LAKE_API_KEY` can:

1. `get_sprs_score` — CMMC Level 2 SPRS from live control tests
2. `sync_poam_from_posture` — auto-create POA&M rows from failing practices
3. `list_poam_items` — milestone-tracked gov gaps
4. `create_remediation_task` / `create_evidence_request` — close the loop without console
5. `escalate_stale_evidence` — freshness → tasks (existing)

Example flow:

```text
escalate_stale_evidence → sync_poam_from_posture → create_remediation_task → create_evidence_request
```

## Known gaps

| Gap                                    | Status                                                                                       |
| -------------------------------------- | -------------------------------------------------------------------------------------------- |
| HRIS / MDM personnel connectors        | MDM: `intune-devices`. HRIS: `bamboohr-personnel`, `rippling-personnel`, `workday-personnel` |
| Pack-specific connector evidence hints | **Shipped** — framework drill-down shows recommended connectors per control                  |
| FedRAMP 323-selected overlay           | After Moderate baseline pack                                                                 |
| Scheduled executive narrative packs    | Snapshot PDF today                                                                           |
| Billing / SCIM self-serve              | Gated commercial features; see [Commercial hosted](COMMERCIAL_HOSTED.md)                     |

See [HEADLESS_GRC.md](HEADLESS_GRC.md), [FRAMEWORK_PACKS.md](FRAMEWORK_PACKS.md), and [ROADMAP.md](../ROADMAP.md).
