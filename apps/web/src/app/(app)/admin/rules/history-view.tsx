// A layer's versions over time (the Rules page): which one is in force, which are scheduled, what
// each changed, item by item and field by field, and where a client version came from when it was
// saved from a policy draft (SPEC-36). Rendered by the Rules page's client view.
import type { RuleSet, RuleSetProvenance } from "@lanyard/ts-common/contracts";
import { ChevronDown, Sparkles } from "lucide-react";

import { ToneBadge } from "@/components/state-badge";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { provenanceText } from "@/lib/rule-drafts";
import {
  changeSummary,
  changesBetween,
  statusOf,
  type VersionState,
  type VersionStatus,
} from "@/lib/rules";

import { RequirementLine } from "./checklist-view";

const STATUS: Record<VersionStatus, { label: string; tone: "success" | "info" | "neutral" }> = {
  in_force: { label: "In force", tone: "success" },
  scheduled: { label: "Scheduled", tone: "info" },
  replaced: { label: "Replaced", tone: "neutral" },
};

export function HistoryView({
  sets,
  state,
  provenance = [],
}: {
  sets: RuleSet[];
  state: VersionState;
  provenance?: RuleSetProvenance[];
}) {
  const sorted = [...sets].sort((a, b) => b.version - a.version);
  const sources = new Map(provenance.map((p) => [p.version, provenanceText(p)]));
  if (sorted.length === 0) {
    return (
      <p className="rounded-xl border bg-card px-4 py-6 text-center text-sm text-muted-foreground">
        No versions yet. The first save creates version 1.
      </p>
    );
  }
  return (
    <ol className="flex flex-col gap-2" data-testid="rules-history">
      {sorted.map((set, index) => {
        const previous = sorted[index + 1];
        const status = statusOf(set, state);
        const changes = changesBetween(previous?.requirements, set.requirements);
        return (
          <li key={set.version} className="overflow-hidden rounded-xl border bg-card">
            <Collapsible defaultOpen={index === 0}>
              <CollapsibleTrigger className="group flex w-full flex-wrap items-center gap-2 px-4 py-3 text-left text-sm">
                <ChevronDown className="size-4 transition-transform group-data-[state=closed]:-rotate-90" />
                <span className="font-medium">Version {set.version}</span>
                <ToneBadge tone={STATUS[status].tone}>{STATUS[status].label}</ToneBadge>
                <span className="text-xs text-muted-foreground">
                  {status === "scheduled" ? "starts" : "effective"} {set.effective_date}
                </span>
                {sources.get(set.version) && (
                  <span
                    className="flex items-center gap-1 text-xs text-muted-foreground"
                    data-testid="history-provenance"
                  >
                    <Sparkles className="size-3" /> {sources.get(set.version)}
                  </span>
                )}
                <span className="ml-auto text-xs text-muted-foreground" data-testid="history-diff">
                  {changeSummary(previous?.requirements, set.requirements)}
                </span>
              </CollapsibleTrigger>
              <CollapsibleContent className="border-t">
                {previous ? (
                  changes.length === 0 ? (
                    <p className="px-4 py-3 text-sm text-muted-foreground">
                      Same items as version {previous.version}.
                    </p>
                  ) : (
                    <ul className="divide-y">
                      {changes.map((c) => (
                        <li key={c.id} className="px-4 py-2.5 text-sm">
                          <div className="flex flex-wrap items-center gap-2">
                            <ToneBadge
                              tone={
                                c.kind === "added"
                                  ? "success"
                                  : c.kind === "removed"
                                    ? "danger"
                                    : "warning"
                              }
                            >
                              {c.kind === "added"
                                ? "Added"
                                : c.kind === "removed"
                                  ? "Removed"
                                  : "Changed"}
                            </ToneBadge>
                            <span className="font-medium">{c.title}</span>
                            <span className="font-mono text-[11px] text-muted-foreground">
                              {c.id}
                            </span>
                          </div>
                          {c.fields.map((f) => (
                            <p key={f.field} className="mt-1 text-xs text-muted-foreground">
                              {f.field}: <span className="line-through">{f.before}</span> →{" "}
                              <span className="text-foreground">{f.after}</span>
                            </p>
                          ))}
                        </li>
                      ))}
                    </ul>
                  )
                ) : (
                  <div className="divide-y">
                    {set.requirements.map((r) => (
                      <RequirementLine key={r.requirement_id} requirement={r} />
                    ))}
                  </div>
                )}
              </CollapsibleContent>
            </Collapsible>
          </li>
        );
      })}
    </ol>
  );
}
