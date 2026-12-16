# Check a model deployment from an offline snapshot

Use one sanitized JSON object per deployment instance (64 KiB maximum). Record
the actual settings from the named snapshot. Keep credentials, URLs, prompts,
and inference output out of this file. For the synthetic example save this as
`snapshot.json`.

```json
{
  "account": "team1",
  "cluster": "east",
  "deployment": "chat",
  "model": "example-v1",
  "host": "node1",
  "container": "pod1",
  "observed_at": "2026-01-01T00:00:00Z",
  "source_ref": "snapshot-123",
  "synthetic": true,
  "authentication_required": true,
  "access_restricted": false,
  "public_endpoint": true,
  "tls_required": null
}
```

```sh
grc-lake ingestion import-model-config --report snapshot.json --tenant-id work --out model.jsonl
grc-lake ingestion normalize --raw model.jsonl --tenant-id work --out model-lake
```

Use a new output file. Supply all six identity fields and a source reference.
Use 1–64 ASCII letters, digits, dots, underscores or hyphens beginning with a
letter or digit for each identifier and the caller-selected tenant. Use a
timestamp with timezone. An optional `artifact_sha256` holds the 64 hex digits
of an operator-reported artifact digest. The raw event retains it separately
from the input file hash in each evidence reference. Keep the original snapshot
for inspection. The importer cannot verify the artifact or author.

| Setting                                 | Expected boolean | Example result |
| --------------------------------------- | ---------------- | -------------- |
| Authentication required                 | true             | pass           |
| Access restricted to authorized callers | true             | open           |
| Public endpoint configured              | false            | open           |
| TLS required                            | true             | not_evaluated  |

Each check stands alone. Omitted, null and non-boolean settings remain
`not_evaluated`. Invalid JSON, unknown fields and incomplete identity reject
the file. A pass only describes the reported setting. No controls or safeguards
are bound. Never treat this example as production evidence.

On the same lake, compare the four `model-config` events in
`silver/normalized_events.jsonl`, REST `GET /api/v1/evidence`, MCP
`list_evidence` and the console Evidence drawer. Check the account, asset,
observation time and reference. In the investigation graph open the deployment
instance to inspect the recorded cluster, host, container and model. These
relationships describe placement only. The importer makes no network calls
and cannot establish reachability, exploitability or runtime enforcement.

Secret handling, logging, retention, redaction, residency, egress, resource
limits, artifact vulnerabilities and tenant isolation remain unassessed.
