"use client";

// One copilot action card (SPEC-35 section 4), after Loopwix's action card
// (loopwix-frontend/dashboard/src/components/agent-builder/cards/action-card.tsx): while it waits
// for the person it shows the change, its effects (worked out by code) and Confirm and Cancel;
// once answered it folds into one line (Done, Cancelled, Timed out, Didn't work) that opens to
// what happened. A confirmed card that starts a run is followed by a run card.
//
// Confirm runs the action through the page's own API handler with the person's role. A
// decision card never decides: it fills its reason on the review form (`onApplyDecision`), and
// the person submits the form (ASI09).
import type {
  CaseActionProposal,
  CaseCitation,
  RtwMethod,
  RtwResult,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ExternalLink, Loader2, RotateCcw, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { ConfirmationRow } from "@/components/ai/confirmation-row";
import { InlineCitation } from "@/components/ai/inline-citation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import {
  Trace,
  TraceCollapsible,
  TraceCollapsibleContent,
  TraceCollapsibleTrigger,
  TraceIcon,
  TraceLine,
  TraceTitle,
} from "@/components/ui/trace";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { STATE_LABEL } from "@/lib/cases";

import {
  CITATION_KIND_LABEL,
  confirmLabel,
  editableText,
  KIND_LABEL,
  RUN_KINDS,
  withEdits,
} from "./model";

const ANSWERED: Record<Exclude<CaseActionProposal["status"], "proposed">, string> = {
  confirmed: "Done",
  applied: "Filled on the review form",
  cancelled: "Cancelled",
  stale: "Timed out",
  failed: "Didn't work",
};

function AnsweredLine({ card }: { card: CaseActionProposal }) {
  const status = card.status as Exclude<CaseActionProposal["status"], "proposed">;
  const ok = status === "confirmed" || status === "applied";
  return (
    <Trace aria-live="polite" data-testid={`card-${card.action_id}`} data-status={card.status}>
      <TraceCollapsible>
        <TraceCollapsibleTrigger>
          <TraceLine status={ok ? undefined : status === "cancelled" ? "pending" : "error"}>
            <TraceIcon>{ok ? <Check className="text-success" /> : <X />}</TraceIcon>
            <TraceTitle>
              {card.summary} · {ANSWERED[status]}
            </TraceTitle>
          </TraceLine>
        </TraceCollapsibleTrigger>
        <TraceCollapsibleContent className="text-xs">
          {card.outcome && <p>{card.outcome}</p>}
          {(card.effects ?? []).length > 0 && (
            <ul className="mt-1 list-disc pl-4">
              {(card.effects ?? []).map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          )}
        </TraceCollapsibleContent>
      </TraceCollapsible>
    </Trace>
  );
}

/** Follows the run a confirmed card started, from the case's own live updates. */
export function RunCard({
  caseId,
  card,
  onAsk,
}: {
  caseId: string;
  card: CaseActionProposal;
  onAsk: (question: string) => void;
}) {
  const query = useQuery({
    queryKey: ["case", caseId],
    queryFn: ({ signal }) => api.case(caseId, signal),
    // The stream refreshes this on every change; the poll covers a dropped stream.
    refetchInterval: (q) =>
      q.state.data && (q.state.data.state === "checking" || q.state.data.state === "received")
        ? 4000
        : false,
  });
  const detail = query.data;
  const moved = detail !== undefined && detail.version > card.case_version;
  const running =
    !moved || detail === undefined || detail.state === "checking" || detail.state === "received";
  return (
    <div
      className="flex flex-col gap-2 rounded-lg border bg-muted/30 p-3 text-sm"
      data-testid="copilot-run-card"
      data-running={running}
    >
      <div className="flex items-center gap-2">
        {running ? (
          <Loader2 className="size-4 text-primary motion-safe:animate-spin" />
        ) : (
          <Check className="size-4 text-success" />
        )}
        <span className="font-medium">
          {running
            ? "Checking the case…"
            : `Finished: the case is ${detail?.state ? STATE_LABEL[detail.state] : "updated"}`}
        </span>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" asChild>
          <Link href={`/cases/${encodeURIComponent(caseId)}?tab=agent`}>
            <ExternalLink /> Agent steps
          </Link>
        </Button>
        {!running && (
          <Button
            size="sm"
            data-testid="copilot-what-changed"
            onClick={() =>
              onAsk(
                "What changed between the previous agent run and the latest one? Compare the two runs.",
              )
            }
          >
            <RotateCcw /> What changed?
          </Button>
        )}
      </div>
    </div>
  );
}

const RTW_METHODS: { value: RtwMethod; label: string }[] = [
  { value: "online_share_code", label: "Online share code" },
  { value: "manual_document", label: "Manual document check" },
  { value: "employer_checking_service", label: "Employer Checking Service" },
];
const RTW_RESULTS: { value: RtwResult; label: string }[] = [
  { value: "permitted", label: "Permitted" },
  { value: "permitted_time_limited", label: "Permitted, time-limited" },
  { value: "not_permitted", label: "Not permitted" },
];

export function ActionCard({
  card,
  caseId,
  chatId,
  citations,
  onApplyDecision,
  onAsk,
}: {
  card: CaseActionProposal;
  caseId: string;
  chatId: string;
  citations: CaseCitation[];
  onApplyDecision?: (card: CaseActionProposal) => void;
  onAsk: (question: string) => void;
}) {
  const queryClient = useQueryClient();
  const action = card.action;
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [rtw, setRtw] = useState({
    method: "online_share_code" as RtwMethod,
    result: "permitted" as RtwResult,
    checkedOn: new Date().toISOString().slice(0, 10),
    reference: "",
    followUp: "",
  });
  const [busyWith, setBusyWith] = useState<null | "confirm" | "cancel">(null);
  const store = (data: Awaited<ReturnType<typeof api.cancelCard>>) => {
    queryClient.setQueryData(["case-chat", caseId, chatId], data);
    void queryClient.invalidateQueries({ queryKey: ["case-chats", caseId] });
  };
  const fail = (error: unknown) => {
    toast.error(problemText(error));
    void queryClient.invalidateQueries({ queryKey: ["case-chat", caseId, chatId] });
  };
  const confirm = useMutation({
    mutationFn: async () => {
      if (action.kind === "decide_reason") {
        return api.applyCard(caseId, chatId, card.action_id);
      }
      const edited = withEdits(action, edits);
      if (edited === null) throw new Error("Fill in every field on the card first.");
      return api.confirmCard(caseId, chatId, card.action_id, {
        action: edited,
        rtw_check:
          action.kind === "rtw_check"
            ? {
                method: rtw.method,
                result: rtw.result,
                checked_at: new Date(`${rtw.checkedOn}T12:00:00Z`).toISOString(),
                reference: rtw.reference.trim(),
                follow_up_date: rtw.followUp || null,
              }
            : null,
      });
    },
    onMutate: () => setBusyWith("confirm"),
    onSettled: () => setBusyWith(null),
    onSuccess: (data) => {
      store(data);
      if (action.kind === "decide_reason") {
        onApplyDecision?.(card);
        toast.success("Filled on the review form. Submit the form to decide.");
      } else {
        toast.success("Sent. The case updates in a moment.");
        void queryClient.invalidateQueries({ queryKey: ["case", caseId] });
      }
    },
    onError: fail,
  });
  const cancel = useMutation({
    mutationFn: () => api.cancelCard(caseId, chatId, card.action_id),
    onMutate: () => setBusyWith("cancel"),
    onSettled: () => setBusyWith(null),
    onSuccess: store,
    onError: fail,
  });

  if (card.status !== "proposed") {
    return (
      <div className="flex flex-col gap-2">
        <AnsweredLine card={card} />
        {card.status === "confirmed" && RUN_KINDS.has(action.kind) && (
          <RunCard caseId={caseId} card={card} onAsk={onAsk} />
        )}
      </div>
    );
  }

  const fields = editableText(action);
  const blocked =
    action.kind === "decide_reason" && !onApplyDecision
      ? "Open the review screen to use this suggestion."
      : action.kind === "rtw_check" && !rtw.reference.trim()
        ? "Type the check's reference first."
        : action.kind === "rtw_check" && rtw.result === "permitted_time_limited" && !rtw.followUp
          ? "A time-limited result needs a follow-up date."
          : null;

  return (
    <ConfirmationRow
      testId={`card-${card.action_id}`}
      question={card.summary}
      consequence={
        <>
          <span className="mb-1 block text-xs font-medium tracking-wide text-primary uppercase">
            {KIND_LABEL[action.kind]}
          </span>
          <span className="flex flex-col gap-0.5">
            {(card.effects ?? []).map((effect) => (
              <span key={effect}>{effect}</span>
            ))}
          </span>
          {(card.citations ?? []).length > 0 && (
            <span className="mt-1 block text-xs">
              Because of{" "}
              {(card.citations ?? []).map((n) => {
                const c = citations[n - 1];
                return c ? (
                  <InlineCitation
                    key={n}
                    number={n}
                    title={c.label}
                    kind={
                      <span className="text-muted-foreground">{CITATION_KIND_LABEL[c.kind]}:</span>
                    }
                    detail={c.detail}
                  />
                ) : null;
              })}
            </span>
          )}
        </>
      }
      confirmLabel={confirmLabel(action)}
      busy={busyWith}
      disabledReason={blocked}
      onConfirm={() => confirm.mutate()}
      onCancel={() => cancel.mutate()}
    >
      {action.kind === "decide_reason" && (
        <p className="text-xs text-muted-foreground">
          Suggests <strong>{action.decision}</strong>
          {action.reject_reason_code ? ` (${action.reject_reason_code})` : ""}
          {action.note ? `: ${action.note}` : ""}. You still decide and submit every reason.
        </p>
      )}
      {fields.length > 0 && (
        <div className="mt-1 flex flex-col gap-2">
          {fields.map((f) => (
            <div key={f.key} className="flex flex-col gap-1">
              <Label className="text-xs">{f.label}</Label>
              {f.multiline ? (
                <Textarea
                  rows={f.key === "body_text" ? 6 : 2}
                  defaultValue={f.value}
                  data-testid={`card-field-${f.key}`}
                  onChange={(e) => setEdits({ ...edits, [f.key]: e.target.value })}
                />
              ) : (
                <Input
                  defaultValue={f.value}
                  data-testid={`card-field-${f.key}`}
                  onChange={(e) => setEdits({ ...edits, [f.key]: e.target.value })}
                />
              )}
            </div>
          ))}
        </div>
      )}
      {action.kind === "rtw_check" && (
        <div className="mt-1 grid gap-2 sm:grid-cols-2" data-testid="card-rtw-form">
          <div className="flex flex-col gap-1">
            <Label className="text-xs">How you checked</Label>
            <Select
              value={rtw.method}
              onValueChange={(v) => setRtw({ ...rtw, method: v as RtwMethod })}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {RTW_METHODS.map((m) => (
                  <SelectItem key={m.value} value={m.value}>
                    {m.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs">Result</Label>
            <Select
              value={rtw.result}
              onValueChange={(v) => setRtw({ ...rtw, result: v as RtwResult })}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {RTW_RESULTS.map((r) => (
                  <SelectItem key={r.value} value={r.value}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs">Checked on</Label>
            <Input
              type="date"
              value={rtw.checkedOn}
              onChange={(e) => setRtw({ ...rtw, checkedOn: e.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs">Reference or share code</Label>
            <Input
              value={rtw.reference}
              data-testid="card-rtw-reference"
              onChange={(e) => setRtw({ ...rtw, reference: e.target.value })}
            />
          </div>
          {rtw.result === "permitted_time_limited" && (
            <div className="flex flex-col gap-1">
              <Label className="text-xs">Check again on</Label>
              <Input
                type="date"
                value={rtw.followUp}
                onChange={(e) => setRtw({ ...rtw, followUp: e.target.value })}
              />
            </div>
          )}
        </div>
      )}
    </ConfirmationRow>
  );
}
