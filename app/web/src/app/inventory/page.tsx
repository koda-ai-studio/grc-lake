"use client";

import { Suspense, useCallback, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  createColumnHelper,
  useTable,
  type SortingState,
} from "@tanstack/react-table";
import { AssetDrawer } from "@/components/drawers/AssetDrawer";
import { PageHeader } from "@/components/PageHeader";
import { QueryState, QueryWarning } from "@/components/QueryState";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { DataTable } from "@/components/ui/data-table";
import { useAssets, useViolations } from "@/lib/api/hooks";
import type { AssetRisk, Violation } from "@/lib/api/types";
import { ROUTE_LABELS } from "@/lib/console-copy";
import { displayLabel } from "@/lib/display";
import {
  assetLabel,
  formatDateTime,
  formatRelative,
  plural,
} from "@/lib/format";
import { severityTone } from "@/lib/severity";
import {
  sortableTableFeatures,
  type SortableColumnDefs,
} from "@/lib/table-features";

const NOT_RECORDED = "Not recorded";
const NONE = "__none__";
const NO_FINDINGS: Violation[] = [];

type Row = AssetRisk & { findings: Violation[] | null };

const helper = createColumnHelper<typeof sortableTableFeatures, Row>();

/** An asset is one ID inside one source account; IDs repeat across accounts. */
const assetKey = (row: { asset_id: string; source_account_id?: string }) =>
  JSON.stringify([row.source_account_id ?? "", row.asset_id]);

const FACETS = [
  {
    param: "type",
    label: "Type",
    empty: NOT_RECORDED,
    values: (row: AssetRisk) => [row.asset_type],
  },
  {
    param: "source",
    label: "Source",
    empty: NOT_RECORDED,
    values: (row: AssetRisk) => row.sources ?? [],
  },
  {
    param: "account",
    label: "Account",
    empty: NOT_RECORDED,
    values: (row: AssetRisk) => [row.source_account_id ?? ""],
  },
  {
    param: "environment",
    label: "Environment",
    empty: "Unknown",
    values: (row: AssetRisk) => [row.environment],
  },
  {
    param: "owner",
    label: "Owner",
    empty: "Unassigned",
    values: (row: AssetRisk) => [row.asset_owner],
  },
] as const;

/** Trimmed facet values; a row with none of them matches the gap option. */
function facetValues(facet: (typeof FACETS)[number], row: AssetRisk): string[] {
  const values = facet
    .values(row)
    .map((value) => value?.trim())
    .filter((value): value is string => Boolean(value));
  return values.length ? values : [NONE];
}

function InventoryContent() {
  const assets = useAssets();
  const violations = useViolations();
  const router = useRouter();
  const searchParams = useSearchParams();
  const [query, setQuery] = useState("");
  const [sorting, setSorting] = useState<SortingState>([
    { id: "findings", desc: true },
  ]);

  const setParams = useCallback(
    (changes: Record<string, string | null>) => {
      const params = new URLSearchParams(searchParams.toString());
      for (const [key, value] of Object.entries(changes)) {
        if (value === null) params.delete(key);
        else params.set(key, value);
      }
      router.replace(`/inventory/${params.size ? `?${params}` : ""}`, {
        scroll: false,
      });
    },
    [router, searchParams],
  );

  const findings = violations.data;
  const rows = useMemo<Row[]>(() => {
    const byAsset = new Map<string, Violation[]>();
    for (const finding of findings ?? []) {
      const key = assetKey(finding);
      const group = byAsset.get(key);
      if (group) group.push(finding);
      else byAsset.set(key, [finding]);
    }
    return (assets.data ?? []).map((asset) => ({
      ...asset,
      findings: findings ? (byAsset.get(assetKey(asset)) ?? NO_FINDINGS) : null,
    }));
  }, [assets.data, findings]);

  const needle = query.trim().toLowerCase();
  const filtered = useMemo(
    () =>
      rows.filter((row) => {
        for (const facet of FACETS) {
          const wanted = searchParams.get(facet.param);
          if (wanted !== null && !facetValues(facet, row).includes(wanted))
            return false;
        }
        return [
          row.asset_id,
          row.asset_name,
          row.asset_type,
          row.asset_owner,
          row.source_account_id,
          ...(row.sources ?? []),
        ].some((value) => value?.toLowerCase().includes(needle));
      }),
    [rows, searchParams, needle],
  );

  const openKey = searchParams.get("asset");
  const selected = openKey
    ? (rows.find((row) => assetKey(row) === openKey) ?? null)
    : null;

  const columns = useMemo<SortableColumnDefs<Row>>(
    () => [
      helper.accessor((row) => assetLabel(row), {
        id: "asset",
        header: "Asset",
        meta: { mobile: "title" },
        cell: (info) => (
          <div className="max-w-[320px]" title={info.row.original.asset_id}>
            <div className="font-semibold leading-5 text-ink [overflow-wrap:anywhere]">
              {info.getValue()}
            </div>
            <div className="mt-0.5 text-xs text-muted">
              {displayLabel(info.row.original.asset_type) || NOT_RECORDED}
            </div>
          </div>
        ),
      }),
      helper.accessor((row) => row.findings?.length ?? -1, {
        id: "findings",
        header: "Open findings",
        meta: { mobile: "badge" },
        cell: (info) => {
          const own = info.row.original.findings;
          if (own === null)
            return <span className="text-xs text-muted">Unavailable</span>;
          if (own.length === 0)
            return <span className="text-xs text-muted">None open</span>;
          const worst = own.reduce((a, b) =>
            b.severity_score > a.severity_score ? b : a,
          );
          return (
            <Badge tone={severityTone(worst.severity)}>
              {own.length} · {displayLabel(worst.severity)}
            </Badge>
          );
        },
      }),
      helper.accessor((row) => row.asset_owner?.trim() ?? "", {
        id: "owner",
        header: "Owner",
        cell: (info) => (
          <span className="text-xs text-ink">
            {info.getValue() || "Unassigned"}
          </span>
        ),
      }),
      helper.accessor((row) => row.source_account_id ?? "", {
        id: "account",
        header: "Account & environment",
        cell: (info) => (
          <div className="max-w-[220px] text-xs leading-5 [overflow-wrap:anywhere]">
            <div className="text-ink">{info.getValue() || NOT_RECORDED}</div>
            <div className="text-muted">
              {info.row.original.environment?.trim() || "Unknown environment"}
            </div>
          </div>
        ),
      }),
      helper.accessor((row) => row.sources?.join(", ") ?? "", {
        id: "sources",
        header: "Reported by",
        cell: (info) => (
          <span className="text-xs text-ink [overflow-wrap:anywhere]">
            {info.getValue() || NOT_RECORDED}
          </span>
        ),
      }),
      helper.accessor((row) => Date.parse(row.latest_event_time ?? "") || 0, {
        id: "last_seen",
        header: "Last seen",
        cell: (info) => {
          const seen = info.row.original.latest_event_time;
          return (
            <span
              className="whitespace-nowrap text-xs text-ink"
              title={seen ? formatDateTime(seen) : undefined}
            >
              {seen ? formatRelative(seen) : NOT_RECORDED}
            </span>
          );
        },
      }),
    ],
    [],
  );

  const table = useTable({
    features: sortableTableFeatures,
    data: filtered,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
  });

  return (
    <div className="page-shell grid gap-5">
      <PageHeader
        title={ROUTE_LABELS["/inventory"]}
        description="Every asset your connected sources reported, with its owner, open findings and evidence."
      />
      <div className="grid grid-cols-2 gap-3 sm:flex sm:flex-wrap sm:items-end">
        <input
          type="search"
          aria-label="Search assets"
          placeholder="Search name, ID, owner, account…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          className="ui-input h-9 col-span-2 min-w-0 flex-[1_1_16rem] text-ink"
        />
        {FACETS.map((facet) => {
          const value = searchParams.get(facet.param) ?? "all";
          const options = [
            ...new Set(rows.flatMap((row) => facetValues(facet, row))),
          ].sort();
          if (value !== "all" && !options.includes(value)) options.push(value);
          return (
            <label
              key={facet.param}
              className="grid min-w-0 gap-1 text-xs font-medium text-muted"
            >
              {facet.label}
              <select
                aria-label={`Filter by ${facet.label.toLowerCase()}`}
                value={value}
                onChange={(event) =>
                  setParams({
                    [facet.param]:
                      event.target.value === "all" ? null : event.target.value,
                  })
                }
                className="ui-input h-9 w-full text-ink sm:w-auto sm:max-w-[11rem]"
              >
                <option value="all">All</option>
                {options.map((option) => (
                  <option key={option} value={option}>
                    {option === NONE
                      ? facet.empty
                      : facet.param === "type"
                        ? displayLabel(option)
                        : option}
                  </option>
                ))}
              </select>
            </label>
          );
        })}
      </div>
      <QueryState queries={assets} label="assets">
        {violations.isError ? (
          <QueryWarning
            query={violations}
            message="Couldn’t load findings. Finding counts are unavailable, not zero."
          />
        ) : null}
        <Card className="overflow-hidden">
          <CardHeader>
            <CardTitle>{plural(filtered.length, "asset")}</CardTitle>
            <p className="text-xs text-muted">
              Observed assets only. Completeness is not established: an asset no
              source reported does not appear here.
            </p>
          </CardHeader>
          <DataTable
            table={table}
            label="Asset inventory"
            emptyLabel={
              rows.length
                ? "No assets match the current filters."
                : "No assets yet. Connect a source and sync evidence."
            }
            onRowSelect={(row) => setParams({ asset: assetKey(row) })}
            rowLabel={(row) => `Open asset ${assetLabel(row)}`}
          />
        </Card>
      </QueryState>
      <AssetDrawer
        asset={selected}
        findings={selected?.findings ?? NO_FINDINGS}
        onClose={() => setParams({ asset: null })}
      />
    </div>
  );
}

export default function InventoryPage() {
  return (
    <Suspense
      fallback={
        <div className="px-4 py-5 text-sm text-muted">Loading assets…</div>
      }
    >
      <InventoryContent />
    </Suspense>
  );
}
