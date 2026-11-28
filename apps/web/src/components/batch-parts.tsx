// Shared pieces of the batch pages (SPEC-19 commit 2).
import type { BatchStatus, BatchSummary, CaseState } from "@lanyard/ts-common/contracts";

import { StateBadge, ToneBadge } from "@/components/state-badge";
import { STATES } from "@/lib/cases";

const STATUS_TONE: Record<BatchStatus, "info" | "success" | "danger"> = {
  processing: "info",
  completed: "success",
  failed: "danger",
};
const STATUS_TEXT: Record<BatchStatus, string> = {
  processing: "Processing",
  completed: "Imported",
  failed: "Failed",
};

export function BatchStatusBadge({ status }: { status: BatchStatus }) {
  return <ToneBadge tone={STATUS_TONE[status]}>{STATUS_TEXT[status]}</ToneBadge>;
}

/** The cases a batch created, counted by state, as a bar and badges. */
export function StateBreakdown({ batch }: { batch: BatchSummary }) {
  const byState = batch.by_state ?? {};
  const total = Object.values(byState).reduce((sum, n) => sum + (n ?? 0), 0);
  const present = STATES.filter((s) => (byState[s] ?? 0) > 0);
  const color: Record<CaseState, string> = {
    received: "bg-muted-foreground/40",
    checking: "bg-sky-500",
    waiting_on_candidate: "bg-amber-500",
    needs_review: "bg-rose-500",
    client_signoff: "bg-indigo-500",
    ready: "bg-emerald-500",
    closed: "bg-muted-foreground/70",
  };
  if (total === 0) return <span className="text-xs text-muted-foreground">No cases yet</span>;
  return (
    <div className="flex flex-col gap-1.5" data-testid="state-breakdown">
      <div className="flex h-2 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
        {present.map((s) => (
          <div
            key={s}
            className={color[s]}
            style={{ width: `${((byState[s] ?? 0) / total) * 100}%` }}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {present.map((s) => (
          <span key={s} className="flex items-center gap-1 text-xs">
            <StateBadge state={s} /> {byState[s]}
          </span>
        ))}
      </div>
    </div>
  );
}
