// A client's rule drafts from policy (SPEC-36): the newest ready draft is the one to review;
// older ready drafts are marked superseded so they stop competing for attention. Each opens the
// review panel. Rendered by the Rules page's client view.
import type { RuleDraftSummary } from "@lanyard/ts-common/contracts";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, FileSearch, Sparkles } from "lucide-react";

import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { DRAFT_STATUS, isLive } from "@/lib/rule-drafts";

import { documentsOf, when } from "./draft-review";

export function useRuleDrafts(clientId: string | null) {
  return useQuery({
    queryKey: ["rule-drafts", clientId],
    queryFn: ({ signal }) => api.ruleDrafts(clientId!, signal),
    enabled: clientId !== null,
    refetchInterval: (q) => (q.state.data?.items.some((d) => isLive(d.status)) ? 8000 : false),
  });
}

/** The newest ready draft's ID (the one worth reviewing), if any. */
export function currentDraft(items: RuleDraftSummary[]): string | null {
  return items.find((d) => d.status === "ready")?.draft_id ?? null;
}

export function DraftsTab({
  clientId,
  onStart,
  onReview,
}: {
  clientId: string;
  onStart: () => void;
  onReview: (draftId: string) => void;
}) {
  const list = useRuleDrafts(clientId);
  const items = list.data?.items ?? [];
  const current = currentDraft(items);
  if (list.isError) return <p className="text-sm text-destructive">{problemText(list.error)}</p>;
  if (!list.data) return <Skeleton className="h-40 w-full" />;
  if (items.length === 0) {
    return (
      <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed bg-card px-6 py-10 text-center">
        <Sparkles className="size-6 text-primary" />
        <div>
          <p className="font-medium">No drafts yet</p>
          <p className="text-sm text-muted-foreground">
            Let an agent read this client&apos;s policy and draft its rules, each with the clause it
            comes from. You review and save it; nothing applies before that.
          </p>
        </div>
        <Button onClick={onStart} data-testid="draft-from-policies">
          <FileSearch /> Draft from policy
        </Button>
      </div>
    );
  }
  return (
    <ul className="flex flex-col gap-2" data-testid="rule-drafts">
      {items.map((item) => {
        const superseded = item.status === "ready" && item.draft_id !== current;
        const status = superseded
          ? { label: "Superseded", tone: "neutral" as const }
          : DRAFT_STATUS[item.status];
        return (
          <li key={item.draft_id}>
            <button
              type="button"
              onClick={() => onReview(item.draft_id)}
              className={`flex w-full items-center gap-3 rounded-xl border bg-card px-4 py-3 text-left text-sm hover:bg-muted/40 ${superseded ? "opacity-70" : ""}`}
              data-testid="rule-draft-row"
            >
              <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
              <span className="min-w-0 flex-1">
                <span className="block">
                  {item.status === "drafting"
                    ? "Reading the policy…"
                    : item.status === "failed"
                      ? (item.error ?? "The draft failed")
                      : `${item.requirements} requirement${item.requirements === 1 ? "" : "s"}, ${item.conflicts} conflict${item.conflicts === 1 ? "" : "s"}`}
                  {item.boundary_passed === false && (
                    <ToneBadge tone="danger" className="ml-2">
                      Check the backtest
                    </ToneBadge>
                  )}
                </span>
                <span className="block truncate text-xs text-muted-foreground">
                  {documentsOf(item)} ·{" "}
                  {item.requested_by_name ? `${item.requested_by_name}, ` : ""}
                  {when(item.created_at)}
                  {item.status === "saved" && item.saved_version
                    ? ` · saved as version ${item.saved_version}`
                    : ""}
                </span>
              </span>
              <ChevronRight className="size-4 text-muted-foreground" />
            </button>
          </li>
        );
      })}
    </ul>
  );
}
