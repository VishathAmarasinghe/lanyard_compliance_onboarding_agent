"use client";

// The case's hand-off actions (SPEC-32 section 7): the client's mapped MCP actions, with Run now.
// The inputs come from the case, never from a person or a model; a run goes through the outbox
// and, unless the action runs on its own, waits for approval. What happened shows in History.
import type { UserRole } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { toast } from "sonner";

import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";

const DECIDERS: ReadonlySet<UserRole> = new Set(["coordinator", "compliance_lead", "admin"]);

const TRIGGER_WORDS: Record<string, string> = {
  ready: "on Ready",
  needs_review: "when the case needs review",
  closed: "when the case closes",
  manual: "only when run",
};

export function ClientActionsPanel({
  caseId,
  role,
  triage,
}: {
  caseId: string;
  role: UserRole;
  triage: boolean;
}) {
  const queryClient = useQueryClient();
  const actions = useQuery({
    queryKey: ["case", caseId, "client-actions"],
    queryFn: () => api.caseClientActions(caseId),
    enabled: DECIDERS.has(role),
  });
  const run = useMutation({
    mutationFn: (actionId: string) => api.runClientAction(caseId, actionId),
    onSuccess: () => {
      toast.success("Sent: the action is queued, or waits for approval. See History.");
      void queryClient.invalidateQueries({ queryKey: ["case", caseId] });
    },
    onError: (error) => toast.error(problemText(error)),
  });
  if (!DECIDERS.has(role)) {
    return (
      <p className="text-sm text-muted-foreground">Your account cannot run hand-off actions.</p>
    );
  }
  if (actions.isPending) return <Skeleton className="h-20 w-full" />;
  if (actions.error)
    return <p className="text-sm text-destructive">{problemText(actions.error)}</p>;
  const items = actions.data.items ?? [];
  if (items.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        The client has no system actions. An admin adds them in Clients → Hand-off.
      </p>
    );
  }
  return (
    <ul className="flex flex-col divide-y rounded-lg border" data-testid="client-actions">
      {items.map((action) => (
        <li key={action.action_id} className="flex flex-wrap items-center gap-3 px-3 py-2.5">
          <div className="flex min-w-0 flex-1 flex-col">
            <span className="text-sm font-medium">{action.label}</span>
            <span className="text-xs text-muted-foreground">
              {action.connection} · {action.tool} · runs{" "}
              {TRIGGER_WORDS[action.trigger] ?? action.trigger}
            </span>
          </div>
          <ToneBadge tone={action.approval === "automatic" ? "info" : "warning"}>
            {action.approval === "automatic" ? "runs on its own" : "needs approval"}
          </ToneBadge>
          <Button
            size="sm"
            variant="outline"
            data-testid={`run-client-action-${action.action_id}`}
            disabled={triage || run.isPending}
            title={triage ? "Choose the placement first." : undefined}
            onClick={() => run.mutate(action.action_id)}
          >
            <Play className="size-4" /> Run now
          </Button>
        </li>
      ))}
    </ul>
  );
}
