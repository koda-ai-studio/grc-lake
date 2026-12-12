"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ClipboardCheck,
  ExternalLink,
  ListChecks,
  Plug,
  ShieldCheck,
  X,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FrameworkBadge } from "@/components/framework/FrameworkBadge";
import type {
  ComplianceGraph,
  GraphNode,
  GraphNodeKind,
} from "@/lib/api/types";
import { ConnectorMark } from "@/components/connectors/ConnectorMark";
import {
  SOURCE_CONNECTOR,
  sourceDetailHref,
} from "@/lib/evidence-source-links";
import {
  graphCheckGuidance,
  graphEvidenceState,
  graphHasOutcome,
  graphRecordLabel,
} from "@/lib/graph-evidence";
import { plural } from "@/lib/format";
import { displayLabel } from "@/lib/display";
import { frameworkVisual } from "@/lib/framework-visuals";
import { EvidenceLifecycle } from "./EvidenceLifecycle";
import { PaginatedCollection } from "@/components/ui/paginated-collection";

const KIND_TONE: Record<
  GraphNodeKind,
  "info" | "ready" | "attention" | "critical"
> = {
  canonical_entity: "info",
  entity_alias: "attention",
  framework: "info",
  ccf_category: "info",
  ccf_family: "info",
  safeguard: "info",
  environment: "info",
  account: "info",
  source: "info",
  vendor: "attention",
  finding: "critical",

  control: "info",
  evidence_type: "attention",
  asset: "critical",
  repository: "info",
  directory: "ready",
  language: "ready",
  evidence_signal: "attention",
  governance_signal: "info",
  signal_gap: "critical",
  workflow: "attention",
  dependency_manifest: "attention",
  ownership_file: "ready",
  security_file: "ready",
  file: "info",
  principal: "critical",
  team: "info",
  review_rule: "ready",
  status_check: "ready",
  workflow_permission: "attention",
  evidence: "info",
};

interface Props {
  node: GraphNode | null;
  graphMode: "compliance" | "repository" | "investigation";
  onClose: () => void;
  onFocusPath?: () => void;
  graph?: ComplianceGraph;
  onInspectNode?: (node: GraphNode) => void;
}

function recordHref(path: string, id?: string): string {
  return id ? `${path}?id=${encodeURIComponent(id)}` : path;
}

function primaryHref(node: GraphNode): { href: string; label: string } | null {
  if (node.kind === "finding")
    return {
      href: recordHref("/violations", node.violation_id),
      label: "Review finding and remediation",
    };
  if (node.kind === "vendor")
    return { href: "/vendor-risk", label: "Review vendor assessment" };
  if (node.kind === "source")
    return {
      href: sourceDetailHref(node.provider ?? node.label),
      label: "Review source connection",
    };
  if (node.kind === "control") {
    return {
      href: recordHref(
        "/controls",
        node.id.startsWith("control:") ? node.id.slice(8) : undefined,
      ),
      label: "Open controls workbench",
    };
  }
  if (node.kind === "evidence" || node.kind === "evidence_type") {
    const id = node.kind === "evidence" ? node.event_id : node.evidence_id;
    const params = new URLSearchParams();
    if (id) {
      params.set("id", id);
      if (node.source_account_id !== undefined)
        params.set("account", node.source_account_id);
      if (node.asset_id !== undefined) params.set("asset", node.asset_id);
    }
    return {
      href: `/evidence${params.size ? `?${params}` : ""}`,
      label: "Open evidence room",
    };
  }
  if (node.kind === "signal_gap") {
    return {
      href: node.provider ? sourceDetailHref(node.provider) : "/connectors",
      label: "Configure governance connector",
    };
  }
  if (node.kind === "governance_signal") {
    return { href: "/connectors", label: "Review connector sync" };
  }
  if (node.kind === "repository") {
    return {
      href: node.provider ? sourceDetailHref(node.provider) : "/connectors",
      label: "Review repository source",
    };
  }
  return null;
}

export function GraphNodeDrawer({
  node,
  graphMode,
  onClose,
  onFocusPath,
  graph,
  onInspectNode,
}: Props) {
  const inspectorRef = useRef<HTMLElement>(null);
  useEffect(() => {
    // Stacked layouts put details below the tall canvas; reveal the selection.
    if (node?.id && window.matchMedia("(max-width: 1279px)").matches) {
      inspectorRef.current?.scrollIntoView({ block: "start" });
    }
  }, [node?.id]);
  const action = node ? primaryHref(node) : null;
  const isPublicGap =
    node?.kind === "signal_gap" &&
    (node.label === "not_available_public_mode" ||
      node.subtitle?.includes("authenticated"));

  if (!node) return null;
  const isEvidence = ["evidence", "evidence_type", "signal_gap"].includes(
    node.kind,
  );
  const outcome = graphEvidenceState(node);
  const hasOutcome = graphHasOutcome(node.kind);
  const hasFrameworkResult =
    node.kind === "control" &&
    (node.ccf_status !== undefined ||
      node.reviewed_safeguard_count !== undefined ||
      node.proposed_safeguard_count !== undefined);
  const hasPostureResult =
    node.kind === "control" &&
    (node.posture_status !== undefined ||
      node.evaluation_rule ||
      node.open_event_count !== undefined ||
      (node.rule_reasons?.length ?? 0) > 0);
  const relatedIds = new Set(
    graph?.edges.flatMap((edge) =>
      edge.target === node.id && edge.kind === "evidence_covers_asset"
        ? [edge.source]
        : edge.source === node.id &&
            ["has_finding", "has_signal", "has_governance_signal"].includes(
              edge.kind,
            )
          ? [edge.target]
          : [],
    ),
  );
  const related = graph?.nodes.filter((item) => relatedIds.has(item.id)) ?? [];
  const safeguardBindings =
    node.kind === "safeguard"
      ? (graph?.edges ?? [])
          .filter(
            (edge) => edge.source === node.id && edge.kind === "has_evidence",
          )
          .flatMap((edge) => {
            const target = graph?.nodes.find(
              (item) => item.id === edge.target && item.kind === "evidence",
            );
            return target ? [{ edge, target }] : [];
          })
      : [];

  const mappedRequirements =
    node.kind === "safeguard"
      ? (graph?.edges ?? [])
          .filter((edge) => edge.target === node.id && edge.kind === "maps_to")
          .flatMap((edge) => {
            const target = graph?.nodes.find(
              (item) => item.id === edge.source && item.kind === "control",
            );
            return target ? [{ edge, target }] : [];
          })
      : [];
  return (
    <aside
      key={node.id}
      ref={inspectorRef}
      tabIndex={0}
      aria-label="Selected graph node"
      data-testid="graph-node-inspector"
      className="min-w-0 scroll-mt-20 self-start rounded-xl border border-line bg-surface max-h-[clamp(400px,calc(100dvh-300px),650px)] overflow-y-auto"
    >
      <div className="sticky top-0 z-10 flex items-start gap-3 border-b border-line bg-surface p-4">
        <div className="min-w-0 flex-1">
          <p className="mb-1 text-xs font-semibold text-muted">
            {displayLabel(node.kind)} details
          </p>
          <h2 className="break-words text-lg font-semibold leading-6">
            {graphRecordLabel(node)}
          </h2>
          {graphRecordLabel(node) !== node.label && (
            <p className="mt-2 break-all text-xs text-muted">{node.label}</p>
          )}
          {node.subtitle && (
            <p className="mt-2 break-words text-sm leading-6 text-muted">
              {node.subtitle}
            </p>
          )}
        </div>
        <Button size="icon" aria-label="Close node details" onClick={onClose}>
          <X className="h-4 w-4" />
        </Button>
      </div>
      <div className="grid gap-4 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={KIND_TONE[node.kind]}>{displayLabel(node.kind)}</Badge>
          {node.framework_id && (
            <FrameworkBadge frameworkId={node.framework_id} />
          )}
          {node.provider && (
            <Link
              href={sourceDetailHref(node.provider)}
              className="rounded-lg hover:bg-surface-2"
              aria-label="Review observed provider"
            >
              <ConnectorMark
                connectorId={SOURCE_CONNECTOR[node.provider] ?? node.provider}
                showVendor
                size="sm"
              />
            </Link>
          )}
        </div>

        {action && (
          <Button variant="primary" asChild>
            <Link href={action.href}>
              {action.label}
              <ArrowRight className="h-4 w-4" />
            </Link>
          </Button>
        )}
        {onFocusPath && (
          <Button onClick={onFocusPath}>Focus this evidence path</Button>
        )}
        {node.source_account_id && (
          <p className="break-all text-xs text-muted">
            Source account: {node.source_account_id}
          </p>
        )}
        {node.basis && (
          <details className="text-sm text-muted">
            <summary className="cursor-pointer font-medium">
              Assessment context
            </summary>
            <p className="mt-2">{node.basis}</p>
          </details>
        )}
        {(node.control_ids?.length ?? 0) > 0 && (
          <details className="rounded-lg border border-line p-3">
            <summary className="cursor-pointer text-xs font-semibold">
              {node.kind === "finding"
                ? "Impacted controls"
                : "Linked controls"}{" "}
              ({node.control_ids!.length})
            </summary>
            <div className="mt-3 flex flex-wrap gap-1.5">
              <PaginatedCollection label="Linked controls" pageSize={6}>
                {node.control_ids!.map((controlId) => (
                  <Link
                    key={controlId}
                    href={recordHref("/controls", controlId)}
                    className="inline-flex items-center gap-1 rounded-full border border-line bg-surface px-2.5 py-1 text-xs font-semibold hover:border-brand"
                  >
                    <ShieldCheck className="h-3 w-3" />
                    {controlId}
                  </Link>
                ))}
              </PaginatedCollection>
            </div>
          </details>
        )}

        {(isEvidence || ["control", "safeguard"].includes(node.kind)) && (
          <div className="rounded-lg border border-line bg-surface-2 p-3 text-sm">
            <Badge tone={outcome.tone}>{outcome.label}</Badge>
            <p className="mt-2 text-xs leading-5 text-muted">
              {outcome.action}
            </p>
          </div>
        )}
        {node.kind === "evidence_type" && graphMode === "investigation" && (
          <details className="rounded-lg border border-line p-3">
            <summary className="cursor-pointer text-sm font-medium">
              Evidence timeline
            </summary>
            <div className="mt-3">
              <EvidenceLifecycle node={node} />
            </div>
          </details>
        )}
        {node.kind === "safeguard" && (
          <section
            aria-label="Safeguard evidence coverage"
            className="grid gap-3 rounded-lg border border-line p-3 text-sm"
          >
            <h3 className="font-semibold">Safeguard evidence coverage</h3>
            <dl className="grid gap-2">
              {(
                [
                  ["applicable_asset_count", "Applicable assets"],
                  ["assessed_asset_count", "Assessed assets"],
                  ["unassessed_asset_count", "Unassessed assets"],
                  ["invalid_binding_count", "Invalid bindings"],
                ] as const
              ).map(([field, label]) => (
                <div
                  key={field}
                  className="flex flex-wrap justify-between gap-x-3"
                >
                  <dt className="text-muted">{label}</dt>
                  <dd data-testid={field} className="font-semibold">
                    {node[field] ?? "Not recorded"}
                  </dd>
                </div>
              ))}
            </dl>
            <div className="grid gap-2">
              <h4 className="text-xs font-semibold">Required evidence types</h4>
              {(node.required_evidence_types?.length ?? 0) > 0 ? (
                <ul className="grid list-disc gap-1 pl-4 text-xs">
                  {node.required_evidence_types!.map((type) => (
                    <li key={type} className="break-all">
                      {type}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-xs text-muted">
                  No required evidence types declared. A missing contract cannot
                  establish a pass.
                </p>
              )}
            </div>
            <p className="text-xs leading-5 text-muted">
              Assessed does not mean passing. Unassessed assets lack applicable
              bound evidence; invalid bindings cannot establish coverage. Follow
              the recorded evidence links to investigate. Proposed mappings
              remain unattestable.
            </p>
          </section>
        )}
        {hasFrameworkResult && (
          <section
            aria-label="Framework result"
            className="grid gap-2 rounded-lg border border-line p-3 text-sm"
          >
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">
              Framework result
            </h3>
            <dl className="grid grid-cols-[110px_minmax(0,1fr)] gap-x-3 gap-y-1">
              {node.ccf_status && (
                <>
                  <dt className="text-muted">CCF result</dt>
                  <dd className="font-semibold">
                    {displayLabel(node.ccf_status)}
                  </dd>
                </>
              )}
              {(node.reviewed_safeguard_count !== undefined ||
                node.proposed_safeguard_count !== undefined) && (
                <>
                  <dt className="text-muted">Safeguards</dt>
                  <dd>
                    {node.reviewed_safeguard_count ?? "Not recorded"} reviewed ·{" "}
                    {node.proposed_safeguard_count ?? "Not recorded"} proposed
                  </dd>
                </>
              )}
            </dl>
            <p className="text-xs leading-5 text-muted">
              Proposed safeguard mappings are never attestable; only reviewed
              mappings count toward the framework result. A reviewed mapping
              alone does not establish sufficient evidence or a passing result.
            </p>
          </section>
        )}
        {hasPostureResult && (
          <section
            aria-label="Evidence posture"
            className="grid gap-2 rounded-lg border border-line p-3 text-sm"
          >
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">
              Evidence posture
            </h3>
            <dl className="grid grid-cols-[110px_minmax(0,1fr)] gap-x-3 gap-y-1">
              <dt className="text-muted">Posture result</dt>
              <dd className="font-semibold">
                {node.posture_status
                  ? displayLabel(node.posture_status)
                  : "Not recorded"}
              </dd>
              {node.evaluation_rule && (
                <>
                  <dt className="text-muted">Rule</dt>
                  <dd className="break-words">
                    {displayLabel(node.evaluation_rule)}
                  </dd>
                </>
              )}
              {node.open_event_count !== undefined && (
                <>
                  <dt className="text-muted">Open events</dt>
                  <dd>{plural(node.open_event_count, "open event")}</dd>
                </>
              )}
            </dl>
            {(node.rule_reasons?.length ?? 0) > 0 && (
              <details>
                <summary className="cursor-pointer text-xs font-medium">
                  Posture rule details
                </summary>
                <ul className="grid list-disc gap-1 pl-4 text-xs leading-5 text-muted">
                  {node.rule_reasons!.map((reason) => (
                    <li key={reason}>{reason}</li>
                  ))}
                </ul>
              </details>
            )}
            <p className="text-xs leading-5 text-muted">
              This rule evaluates evidence tagged to the control; it does not
              establish the CCF framework result.
            </p>
          </section>
        )}
        {node.kind === "control" && (node.finding_count ?? 0) > 0 && (
          <section aria-label="Findings on this control" className="grid gap-2">
            <h3 className="text-sm font-semibold">
              {plural(node.finding_count!, "finding")}
            </h3>
            <PaginatedCollection label="Control findings" pageSize={3}>
              {node.findings?.map((item) => (
                <button
                  key={item.id}
                  className="grid gap-1 rounded-lg border border-line p-2 text-left hover:border-brand"
                  onClick={() => onInspectNode?.(item)}
                >
                  <span className="text-xs font-semibold">{item.label}</span>
                  <span className="text-xs text-muted">
                    {[displayLabel(item.severity), displayLabel(item.status)]
                      .filter(Boolean)
                      .join(" · ")}
                    {item.owner ? ` · Owner ${item.owner}` : ""}
                  </span>
                </button>
              ))}
            </PaginatedCollection>
            {node.finding_count! > (node.findings?.length ?? 0) && (
              <p className="text-xs text-muted">
                Showing the {node.findings?.length ?? 0} most severe of{" "}
                {node.finding_count}. Review the rest in Findings.
              </p>
            )}
          </section>
        )}
        {node.kind === "safeguard" && graph && (
          <section
            aria-label="Mapped framework requirements"
            className="grid gap-2"
          >
            <h3 className="text-sm font-semibold">
              Mapped framework requirements
            </h3>
            <p className="text-xs leading-5 text-muted">
              Loaded graph only — {mappedRequirements.length} requirement
              mappings. A reviewed mapping does not establish an assessed pass.
            </p>
            <PaginatedCollection label="Mapped requirements" pageSize={3}>
              {mappedRequirements.map(({ edge, target }) => (
                <button
                  key={edge.id}
                  disabled={!onInspectNode}
                  className="grid min-w-0 gap-1 rounded-lg border border-line p-2 text-left hover:border-brand disabled:opacity-60"
                  onClick={() => onInspectNode?.(target)}
                >
                  <span className="break-words text-sm font-semibold">
                    {target.label}
                  </span>
                  {target.framework_id && (
                    <span className="text-xs text-muted">
                      {frameworkVisual(target.framework_id).label}
                    </span>
                  )}
                  <span className="text-xs font-semibold text-muted">
                    {edge.review_state === "reviewed"
                      ? "Reviewed mapping"
                      : edge.review_state === "proposed"
                        ? "Proposed — not attestable"
                        : edge.review_state
                          ? "Unrecognized review state — not attestable"
                          : "Review state not recorded"}
                  </span>
                </button>
              ))}
            </PaginatedCollection>
            {mappedRequirements.length === 0 && (
              <p className="text-xs leading-5 text-muted">
                No requirement mappings loaded in this view. Increase depth or
                change the view; absence here does not establish that no mapping
                exists.
              </p>
            )}
          </section>
        )}
        {node.kind === "safeguard" && graph && (
          <section
            aria-label="Safeguard evidence bindings"
            className="grid gap-2"
          >
            <h3 className="text-sm font-semibold">
              Recorded evidence bindings
            </h3>
            <p className="text-xs leading-5 text-muted">
              Loaded graph only — {safeguardBindings.length} linked records.
              This list is not the full assessment coverage. Select a record to
              inspect its provenance and outcome.
            </p>
            <PaginatedCollection label="Safeguard bindings" pageSize={3}>
              {safeguardBindings.map(({ edge, target }) => (
                <div
                  key={edge.id}
                  className="min-w-0 rounded-lg border border-line p-2"
                >
                  <button
                    disabled={!onInspectNode}
                    className="grid w-full min-w-0 gap-1 rounded-md text-left hover:text-brand disabled:opacity-60"
                    onClick={() => onInspectNode?.(target)}
                  >
                    <span className="break-words text-sm font-semibold">
                      {graphRecordLabel(target)}
                    </span>
                    <span className="break-all text-xs text-muted">
                      Source account:{" "}
                      {target.source_account_id ?? "Not recorded"}
                    </span>
                    <span className="break-all text-xs text-muted">
                      Record: {target.event_id ?? target.id}
                    </span>
                    {edge.binding ? (
                      <span className="text-xs font-semibold text-warning-fg">
                        Invalid binding — excluded from assessed coverage
                      </span>
                    ) : (
                      <span className="text-xs text-muted">
                        {graphEvidenceState(target).label} · Recorded binding
                        does not establish a pass
                      </span>
                    )}
                  </button>
                  {edge.binding && (
                    <details className="mt-2 text-xs leading-5 text-muted">
                      <summary className="cursor-pointer font-semibold text-warning-fg">
                        Why this binding is excluded
                      </summary>
                      <div className="mt-2 grid gap-2 break-words">
                        <p>
                          {edge.binding_reason ||
                            "The exclusion reason was not recorded in this graph."}
                        </p>
                        <p>
                          Recorded asset types:{" "}
                          {edge.recorded_asset_types?.length
                            ? edge.recorded_asset_types.join(", ")
                            : "Not recorded"}
                        </p>
                        <p>
                          Accepted asset types:{" "}
                          {node.accepted_asset_types?.length
                            ? node.accepted_asset_types.join(", ")
                            : "Not recorded"}
                        </p>
                        <p>
                          Review the source classification and choose an
                          applicable safeguard binding, then recollect and
                          reevaluate. This view does not change the evidence or
                          assessment.
                        </p>
                      </div>
                    </details>
                  )}
                </div>
              ))}
            </PaginatedCollection>
            {safeguardBindings.length === 0 && (
              <p className="text-xs leading-5 text-muted">
                No evidence bindings loaded in this view. Increase depth or
                explore this safeguard; absence here does not establish missing
                evidence.
              </p>
            )}
          </section>
        )}
        {node.kind === "repository" && graph && (
          <section
            aria-label="Visible repository evidence"
            className="grid gap-2"
          >
            <h3 className="text-sm font-semibold">
              Visible evidence and findings
            </h3>
            <p className="text-xs text-muted">
              Recorded links in this view. An absent record does not establish a
              missing setting.
            </p>
            <PaginatedCollection label="Related records" pageSize={3}>
              {related.map((item) => (
                <button
                  key={item.id}
                  className="grid gap-1 rounded-lg border border-line p-2 text-left hover:border-brand"
                  onClick={() => onInspectNode?.(item)}
                >
                  <span className="text-xs font-semibold">
                    {graphRecordLabel(item)}
                  </span>
                  <span className="text-xs text-muted">
                    {item.kind === "finding"
                      ? `${displayLabel(item.severity)} · ${displayLabel(item.status)}`
                      : graphEvidenceState(item).label}
                  </span>
                </button>
              ))}
            </PaginatedCollection>
            {related.length === 0 && (
              <p className="text-xs text-muted">
                Explore this repository or increase depth to inspect its
                recorded connections.
              </p>
            )}
          </section>
        )}
        {(isEvidence || node.kind === "finding") &&
          graphCheckGuidance(node) && (
            <p className="text-xs leading-5 text-muted">
              {graphCheckGuidance(node)}
            </p>
          )}
        {node.next_action && (
          <p className="text-sm">
            <b>Next action:</b> {node.next_action}
          </p>
        )}
        {isPublicGap && (
          <div className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning-bg p-3 text-sm text-warning-fg">
            <AlertTriangle className="mt-0.5 h-4 w-4 flex-none" />
            <p>
              This signal is not available in public audit mode. Run an
              authenticated GitHub or GitLab governance sync to populate private
              branch rules, collaborators, and security settings.
            </p>
          </div>
        )}

        <details className="rounded-lg border border-line p-3">
          <summary className="cursor-pointer text-sm font-medium">
            Record provenance
          </summary>
          <dl className="mt-3 grid grid-cols-[100px_minmax(0,1fr)] gap-x-3 gap-y-2 text-sm">
            {(
              [
                [
                  "Status",
                  node.status && !hasOutcome
                    ? displayLabel(node.status)
                    : undefined,
                ],
                ["Observed", node.observed_at],
                ["Asserted by", node.asserted_by],
                ["Asserted at", node.asserted_at],
                ["Reason", node.assertion_reason],
                ["Revision", node.binding_revision?.toString()],
                ["Evidence hash", node.evidence_sha256],
                ["Revision hash", node.binding_record_hash],
              ] as const
            )
              .filter(([, value]) => value)
              .map(([label, value]) => (
                <div key={label} className="contents">
                  <dt className="text-muted">{label}</dt>
                  <dd className="break-all">{value}</dd>
                </div>
              ))}
            {node.owner && (
              <>
                <dt className="text-muted">Owner</dt>
                <dd className="break-words font-semibold">{node.owner}</dd>
              </>
            )}
            {node.environment && (
              <>
                <dt className="text-muted">Environment</dt>
                <dd className="font-semibold">{node.environment}</dd>
              </>
            )}
            {node.evidence_id && (
              <>
                <dt className="text-muted">Evidence id</dt>
                <dd className="break-all font-semibold">{node.evidence_id}</dd>
              </>
            )}
            {node.evidence_ref && (
              <>
                <dt className="text-muted">Evidence ref</dt>
                <dd className="break-all text-xs">{node.evidence_ref}</dd>
              </>
            )}
            {node.event_type && (
              <>
                <dt className="text-muted">Event type</dt>
                <dd className="break-all font-semibold">{node.event_type}</dd>
              </>
            )}
            {node.freshness_status && (
              <>
                <dt className="text-muted">Freshness</dt>
                <dd className="font-semibold">
                  {displayLabel(node.freshness_status)}
                </dd>
              </>
            )}
            {node.severity && (
              <>
                <dt className="text-muted">Severity</dt>
                <dd className="font-semibold">{displayLabel(node.severity)}</dd>
              </>
            )}
          </dl>
        </details>

        <details className="rounded-lg border border-line p-3 text-xs">
          <summary className="cursor-pointer font-semibold">
            Technical identifiers
          </summary>
          <dl className="mt-2 grid gap-1">
            <dt className="text-muted">Node id</dt>
            <dd className="break-all">{node.id}</dd>
            {node.raw_sha256 && (
              <>
                <dt className="text-muted">Evidence hash</dt>
                <dd className="break-all">{node.raw_sha256}</dd>
              </>
            )}
          </dl>
        </details>
        <div className="flex flex-wrap gap-2 border-t border-line pt-4">
          {graphMode === "repository" && (
            <>
              <Button variant="default" asChild>
                <Link href="/remediation">
                  <ListChecks className="h-4 w-4" />
                  Remediation tasks
                </Link>
              </Button>
              <Button variant="default" asChild>
                <Link href="/violations">
                  <ClipboardCheck className="h-4 w-4" />
                  Violations queue
                </Link>
              </Button>
            </>
          )}
          {node.evidence_ref?.startsWith("http") && (
            <Button variant="default" asChild>
              <a href={node.evidence_ref} target="_blank" rel="noreferrer">
                <ExternalLink className="h-4 w-4" />
                Source API
              </a>
            </Button>
          )}
          {isPublicGap && (
            <Button variant="default" asChild>
              <Link href="/connectors">
                <Plug className="h-4 w-4" />
                Connectors
              </Link>
            </Button>
          )}
        </div>
      </div>
      {/* Overlay scrollbars hide the cap on desktop; fade the bottom edge so the
          panel reads as scrollable rather than cut off. */}
      <div
        aria-hidden="true"
        data-testid="inspector-more-below"
        className="pointer-events-none sticky bottom-0 -mt-10 h-10 rounded-b-xl bg-gradient-to-t from-surface to-transparent"
      />
    </aside>
  );
}
