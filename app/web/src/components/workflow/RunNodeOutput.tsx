import { Badge } from "@/components/ui/badge";
import { displayLabel } from "@/lib/display";
import { plural } from "@/lib/format";
import { severityTone } from "@/lib/severity";

type Row = Record<string, unknown>;

const text = (value: unknown) =>
  value === null || value === undefined ? "" : String(value);
const rows = (value: unknown): Row[] =>
  Array.isArray(value) ? (value as Row[]) : [];

function OutputRow({
  title,
  detail,
  badge,
}: {
  title: string;
  detail: string;
  badge: React.ReactNode;
}) {
  return (
    <li className="flex items-start justify-between gap-3 px-3 py-2">
      <span className="min-w-0">
        <span className="block break-words font-medium text-ink">{title}</span>
        <span className="block break-words text-muted">{detail}</span>
      </span>
      <span className="shrink-0">{badge}</span>
    </li>
  );
}

function FindingRows({ output }: { output: Row }) {
  const skipped = [
    [output.already_handled_count, "already have a task"],
    [output.awaiting_approval_count, "already awaiting approval"],
    [output.dismissed_count, "dismissed"],
    [output.triaged_count, "already triaged"],
  ]
    .filter(([count]) => Number(count) > 0)
    .map(([count, label]) => `${count} ${label}`);
  return (
    <>
      <p className="text-ink">
        {output.truncated
          ? `Showing ${output.count} of ${output.new_count} new findings. The rest wait for the next run.`
          : plural(Number(output.new_count), "new finding")}
        {skipped.length > 0 ? ` · ${skipped.join(" · ")}` : ""}
      </p>
      {rows(output.items).length > 0 && (
        <ul className="divide-y divide-line rounded border border-line">
          {rows(output.items).map((item) => (
            <OutputRow
              key={`${text(item.source_account_id)}-${text(item.violation_id)}`}
              title={text(item.asset_name)}
              detail={`${text(item.event_type)} · ${text(item.asset_owner) || "No owner"} · fails ${text(item.controls)}`}
              badge={
                <Badge tone={severityTone(text(item.severity))}>
                  {displayLabel(text(item.severity))}
                </Badge>
              }
            />
          ))}
        </ul>
      )}
    </>
  );
}

function RetestRows({ output }: { output: Row }) {
  const tasks = [
    ...rows(output.items).map((task) => ({ task, ready: true })),
    ...rows(output.not_ready).map((task) => ({ task, ready: false })),
  ];
  return (
    <>
      <p className="text-ink">
        {plural(Number(output.ready_count), "task")} ready to verify ·{" "}
        {text(output.not_ready_count)} not ready
        {output.truncated
          ? ` · checked ${tasks.length} of ${text(output.open_task_count)}`
          : ""}
      </p>
      {tasks.length > 0 && (
        <ul className="divide-y divide-line rounded border border-line">
          {tasks.map(({ task, ready }) => (
            <OutputRow
              key={text(task.task_id)}
              title={text(task.title)}
              detail={
                ready
                  ? "Fresh evidence passes. An independent person can verify it."
                  : `Not ready: ${text(task.reason)}`
              }
              badge={
                <Badge tone={ready ? "ready" : "default"}>
                  {ready ? "Ready to verify" : "Not ready"}
                </Badge>
              }
            />
          ))}
        </ul>
      )}
    </>
  );
}

function LoopRows({ output }: { output: Row }) {
  return (
    <>
      <p className="text-ink">
        {text(output.ok_count)} of {plural(Number(output.count), "item")}{" "}
        succeeded
      </p>
      <ul className="divide-y divide-line rounded border border-line">
        {rows(output.results).map((entry, index) => {
          const result = (entry.output ?? {}) as Row;
          const failed = entry.result === "error";
          return (
            <OutputRow
              key={`${text(entry.item)}-${index}`}
              title={text(result.title) || text(entry.item)}
              detail={
                text(entry.error) || text(result.would) || text(result.reason)
              }
              badge={
                <Badge tone={failed ? "critical" : "default"}>
                  {failed
                    ? "Failed"
                    : result.dry_run
                      ? "Preview"
                      : result.created === false
                        ? "Not created"
                        : "Done"}
                </Badge>
              }
            />
          );
        })}
      </ul>
    </>
  );
}

/** A step's result in words, with the full record one click away. */
export function RunNodeOutput({ output }: { output: Row }) {
  const summary = Array.isArray(output.results) ? (
    <LoopRows output={output} />
  ) : Array.isArray(output.not_ready) ? (
    <RetestRows output={output} />
  ) : Array.isArray(output.items) ? (
    <FindingRows output={output} />
  ) : null;
  const raw = (
    <pre
      tabIndex={0}
      aria-label="Step output"
      className="overflow-x-auto rounded bg-surfaceMuted p-2 text-[11px] text-ink"
    >
      {JSON.stringify(output, null, 2)}
    </pre>
  );
  if (!summary) return raw;
  return (
    <div className="grid gap-2">
      {summary}
      <details>
        <summary className="cursor-pointer text-muted">Full record</summary>
        {raw}
      </details>
    </div>
  );
}
