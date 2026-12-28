"use client";

import Link from "next/link";
import { FileSearch, Network } from "lucide-react";
import { QueryState } from "@/components/QueryState";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Drawer } from "@/components/ui/drawer";
import { PaginatedCollection } from "@/components/ui/paginated-collection";
import { useAssetResults, useViolations } from "@/lib/api/hooks";
import type { AssetRisk, Violation } from "@/lib/api/types";
import { displayLabel } from "@/lib/display";
import { findingHref } from "@/lib/finding-links";
import { assetLabel, formatDateTime } from "@/lib/format";
import { severityTone } from "@/lib/severity";

const SECTION_TITLE = "text-sm font-semibold text-ink";
const LIST = "divide-y divide-line rounded-lg border border-line text-sm";
const RESULT_TONE: Record<string, "ready" | "critical" | "attention"> = {
  pass: "ready",
  fail: "critical",
  stale: "attention",
};

interface Props {
  asset: AssetRisk | null;
  findings: Violation[];
  onClose: () => void;
}

export function AssetDrawer({ asset, findings, onClose }: Props) {
  const violations = useViolations();
  const results = useAssetResults(asset);
  const facts: [string, string][] = asset
    ? [
        ["Type", displayLabel(asset.asset_type) || "Not recorded"],
        ["Account", asset.source_account_id || "Not recorded"],
        ["Environment", asset.environment?.trim() || "Unknown"],
        ["Owner", asset.asset_owner?.trim() || "Unassigned"],
        ["Reported by", asset.sources?.join(", ") || "Not recorded"],
        [
          "Last seen",
          asset.latest_event_time
            ? formatDateTime(asset.latest_event_time)
            : "Not recorded",
        ],
      ]
    : [];

  return (
    <Drawer
      open={asset !== null}
      onOpenChange={(open) => !open && onClose()}
      title={asset ? assetLabel(asset) : "Asset"}
      description="Observed by connected sources"
    >
      {asset && (
        <div className="grid min-w-0 gap-6">
          <dl className="grid grid-cols-[7rem_minmax(0,1fr)] gap-x-3 gap-y-2 rounded-lg border border-line p-3 text-sm">
            <dt className="text-muted">Asset ID</dt>
            <dd>
              <code className="text-xs text-ink">{asset.asset_id}</code>
            </dd>
            {facts.map(([label, value]) => (
              <div key={label} className="contents">
                <dt className="text-muted">{label}</dt>
                <dd className="text-ink">{value}</dd>
              </div>
            ))}
          </dl>
          <div className="flex flex-wrap gap-2">
            {asset.graph_node_id && (
              <Button asChild size="sm">
                <Link
                  href={`/graph/?root=${encodeURIComponent(asset.graph_node_id)}`}
                >
                  <Network aria-hidden="true" className="h-4 w-4" />
                  Investigate in graph
                </Link>
              </Button>
            )}
            <Button asChild size="sm">
              <Link
                href={`/evidence/?asset=${encodeURIComponent(asset.asset_id)}`}
              >
                <FileSearch aria-hidden="true" className="h-4 w-4" />
                View evidence
              </Link>
            </Button>
          </div>

          <QueryState queries={violations} label="findings">
            <section
              aria-labelledby="asset-findings"
              className="grid min-w-0 gap-2"
            >
              <h3 id="asset-findings" className={SECTION_TITLE}>
                Open findings ({findings.length})
              </h3>
              {findings.length === 0 ? (
                <p className="text-sm text-muted">
                  No open findings. This is not a passing result.
                </p>
              ) : (
                <PaginatedCollection label="Asset findings">
                  {findings.map((finding) => (
                    <Link
                      key={finding.violation_id}
                      href={findingHref(finding.violation_id)}
                      className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2 text-sm text-ink hover:bg-info-bg"
                    >
                      <span className="min-w-0">
                        {finding.control_id}
                        <span className="block text-xs text-muted">
                          {finding.event_type}
                        </span>
                      </span>
                      <Badge tone={severityTone(finding.severity)}>
                        {displayLabel(finding.severity)}
                      </Badge>
                    </Link>
                  ))}
                </PaginatedCollection>
              )}
            </section>
          </QueryState>

          <QueryState queries={results} label="safeguard results">
            <section
              aria-labelledby="asset-safeguards"
              className="grid min-w-0 gap-2"
            >
              <h3 id="asset-safeguards" className={SECTION_TITLE}>
                Safeguard results ({results.data?.length ?? 0})
              </h3>
              {results.data?.length ? (
                <ul className={LIST}>
                  {results.data.map((result) => (
                    <li
                      key={result.safeguard_id}
                      className="flex items-center justify-between gap-3 px-3 py-2"
                    >
                      <span className="min-w-0 text-ink">
                        {result.safeguard_id}
                      </span>
                      <Badge tone={RESULT_TONE[result.status] ?? "default"}>
                        {displayLabel(result.status)}
                      </Badge>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-muted">
                  No safeguard has evaluated this asset.
                </p>
              )}
            </section>
          </QueryState>
        </div>
      )}
    </Drawer>
  );
}
