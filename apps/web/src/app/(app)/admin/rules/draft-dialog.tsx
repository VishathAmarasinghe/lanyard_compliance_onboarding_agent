// Starting a rule draft from policy (SPEC-36): a dialog to choose the client's active policy
// versions, then the agent's work live in the same dialog, then "Review the draft". Closing the
// dialog does not stop the draft; it stays in the Drafts tab. Rendered by the Rules page's view.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileSearch, Loader2, Sparkles } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";

import { StepLines } from "@/components/ai/step-lines";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { DRAFT_STATUS, isLive } from "@/lib/rule-drafts";

const STEPS = [
  "Reads the rules this client inherits and every section of the policies you choose.",
  "Drafts each requirement with the clause it rests on; code checks every quote, every number and that nothing is looser than an inherited rule.",
  "Tests the draft on synthetic documents at each rule's edges, and on this client's past cases.",
];

export function DraftDialog({
  clientId,
  clientName,
  open,
  onOpenChange,
  onReview,
}: {
  clientId: string;
  clientName: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onReview: (draftId: string) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-xl" data-testid="draft-dialog">
        {open && (
          <Body
            clientId={clientId}
            clientName={clientName}
            onClose={() => onOpenChange(false)}
            onReview={onReview}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function Body({
  clientId,
  clientName,
  onClose,
  onReview,
}: {
  clientId: string;
  clientName: string;
  onClose: () => void;
  onReview: (draftId: string) => void;
}) {
  const queryClient = useQueryClient();
  const [draftId, setDraftId] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const policies = useQuery({ queryKey: ["admin", "knowledge"], queryFn: () => api.knowledge() });
  const usable = useMemo(
    () =>
      (policies.data?.items ?? []).filter(
        (d) => d.scope === clientId && d.active && d.status === "ready",
      ),
    [policies.data, clientId],
  );
  const chosen = picked ?? new Set(usable.map((d) => d.document_id));
  const start = useMutation({
    mutationFn: () => api.startRuleDraft(clientId, [...chosen]),
    onSuccess: ({ draft_id }) => {
      setDraftId(draft_id);
      void queryClient.invalidateQueries({ queryKey: ["rule-drafts", clientId] });
    },
  });
  const progress = useQuery({
    queryKey: ["rule-draft", draftId],
    queryFn: ({ signal }) => api.ruleDraft(draftId!, signal),
    enabled: draftId !== null,
    refetchInterval: (q) => (!q.state.data || isLive(q.state.data.summary.status) ? 3000 : false),
  });

  if (draftId) {
    const view = progress.data;
    const status = view?.summary.status;
    const live = !view || isLive(status);
    return (
      <>
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="size-4 text-primary" />
            {live
              ? `Drafting ${clientName}'s rules…`
              : `Draft ${DRAFT_STATUS[status!].label.toLowerCase()}`}
          </DialogTitle>
          <DialogDescription>
            {live
              ? "This takes under a minute. You can close this; the draft keeps going and waits in the Drafts tab."
              : status === "ready"
                ? `${view?.draft?.requirements?.length ?? 0} requirements, ${view?.draft?.conflicts?.length ?? 0} conflicts, ${view?.draft?.policy_points?.length ?? 0} policy notes. Nothing applies until you save it.`
                : (view?.summary.error ?? "The draft did not finish.")}
          </DialogDescription>
        </DialogHeader>
        <div className="max-h-80 overflow-y-auto">
          {live && !view?.steps?.length && (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 motion-safe:animate-spin" /> Starting…
            </p>
          )}
          <StepLines
            live
            steps={(view?.steps ?? []).map((s, i, all) => ({
              key: s.seq,
              label: s.label,
              detail: null,
              running: live && i === all.length - 1,
            }))}
          />
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            Close
          </Button>
          {status === "failed" && (
            <Button variant="outline" onClick={() => setDraftId(null)}>
              Try again
            </Button>
          )}
          {status === "ready" && (
            <Button data-testid="draft-review" onClick={() => onReview(draftId)}>
              Review the draft
            </Button>
          )}
        </DialogFooter>
      </>
    );
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <Sparkles className="size-4 text-primary" /> Draft {clientName}&apos;s rules from policy
        </DialogTitle>
        <DialogDescription>
          An agent reads the policy and proposes this client&apos;s rules. You review the draft and
          save it through the editor; nothing applies before that.
        </DialogDescription>
      </DialogHeader>
      <ol className="flex flex-col gap-1.5 text-xs text-muted-foreground">
        {STEPS.map((step, i) => (
          <li key={step} className="flex gap-2">
            <span className="flex size-4 shrink-0 items-center justify-center rounded-full bg-muted text-[10px] font-medium text-foreground">
              {i + 1}
            </span>
            {step}
          </li>
        ))}
      </ol>
      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium">Policies to read</span>
        {policies.isError && (
          <p className="text-sm text-destructive">{problemText(policies.error)}</p>
        )}
        {!policies.data && !policies.isError && <Skeleton className="h-16 w-full" />}
        {policies.data && usable.length === 0 && (
          <p className="rounded-lg border border-dashed px-3 py-3 text-sm text-muted-foreground">
            {clientName} has no active, indexed policy yet.{" "}
            <Link
              className="text-primary underline-offset-2 hover:underline"
              href="/admin/knowledge"
            >
              Upload one on the Knowledge page
            </Link>
            .
          </p>
        )}
        {usable.map((d) => (
          <label
            key={d.document_id}
            className="flex items-center gap-3 rounded-lg border px-3 py-2 text-sm hover:bg-muted/40"
          >
            <input
              type="checkbox"
              checked={chosen.has(d.document_id)}
              onChange={(e) => {
                const next = new Set(chosen);
                if (e.target.checked) next.add(d.document_id);
                else next.delete(d.document_id);
                setPicked(next);
              }}
            />
            <span className="flex-1">
              {d.title}
              <span className="block text-xs text-muted-foreground">
                version {d.version} · effective {d.effective_date}
              </span>
            </span>
          </label>
        ))}
      </div>
      {start.isError && <p className="text-sm text-destructive">{problemText(start.error)}</p>}
      <DialogFooter>
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button
          data-testid="draft-start"
          disabled={chosen.size === 0 || start.isPending}
          onClick={() => start.mutate()}
        >
          <FileSearch /> Start the draft
        </Button>
      </DialogFooter>
    </>
  );
}
