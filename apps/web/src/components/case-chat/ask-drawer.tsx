"use client";

// The Ask drawer (SPEC-35): ask one case in plain words, on the case page and the review screen.
// After the Test knowledge drawer (SPEC-31) and Loopwix's builder thread: a chat whose answers
// cite their sources as [n] chips, a "What I did" trail, and action cards the person confirms
// one by one. Progress arrives as `case_chat.changed` frames on the app's EventSource
// (use-case-stream.ts); a slow poll covers a dropped stream.
//
// The copilot never acts: each card shows the exact change and its effects, and only the
// person's Confirm runs it, through the page's own API handler with their role. A decision card
// fills one reason on the review form (`onApplyDecision`, the review screen only).
import type {
  CaseActionProposal,
  CaseChatTurn,
  CaseCitation,
  UserRole,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Send, Sparkles, ThumbsDown, ThumbsUp } from "lucide-react";
import { Fragment, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { InlineCitation } from "@/components/ai/inline-citation";
import { Loader } from "@/components/ai/loader";
import { StepLines } from "@/components/ai/step-lines";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { ApiError, problemText } from "@/lib/api/errors";

import { ActionCard } from "./action-card";
import { answerBlocks, busy, CITATION_KIND_LABEL } from "./model";

const QUICK_PROMPTS = [
  "Why is this case where it is?",
  "What did the agent read, and what could it not verify?",
  "What should I do next?",
];

/** One line of an answer, with each [n] as a citation chip. */
function CitedText({ text, citations }: { text: string; citations: CaseCitation[] }) {
  return (
    <>
      {text.split(/(\[\d+\])/g).map((part, i) => {
        const match = /^\[(\d+)\]$/.exec(part);
        const citation = match ? citations[Number(match[1]) - 1] : undefined;
        if (!match || !citation) return <Fragment key={i}>{part}</Fragment>;
        return (
          <InlineCitation
            key={i}
            number={Number(match[1])}
            title={citation.label}
            kind={
              <span className="text-muted-foreground">{CITATION_KIND_LABEL[citation.kind]}:</span>
            }
            detail={citation.detail}
          />
        );
      })}
    </>
  );
}

/** The answer as paragraphs and real lists ("- " and "1. " lines from the model). */
function AnswerText({ text, citations }: { text: string; citations: CaseCitation[] }) {
  return (
    <div className="flex flex-col gap-2 text-sm leading-relaxed" data-testid="copilot-answer">
      {answerBlocks(text).map((block, i) => {
        if (block.kind === "paragraph") {
          return (
            <p key={i}>
              <CitedText text={block.text} citations={citations} />
            </p>
          );
        }
        const List = block.kind === "bullets" ? "ul" : "ol";
        return (
          <List
            key={i}
            className={`flex flex-col gap-1.5 pl-5 marker:text-muted-foreground ${
              block.kind === "bullets" ? "list-disc" : "list-decimal"
            }`}
          >
            {block.items.map((item, j) => (
              <li key={j} className="pl-0.5">
                <CitedText text={item} citations={citations} />
              </li>
            ))}
          </List>
        );
      })}
    </div>
  );
}

function Feedback({
  caseId,
  chatId,
  turn,
}: {
  caseId: string;
  chatId: string;
  turn: CaseChatTurn;
}) {
  const queryClient = useQueryClient();
  const send = useMutation({
    mutationFn: (value: "helpful" | "not_helpful") =>
      api.caseChatFeedback(caseId, turn.turn_id, { value, note: null }),
    onSuccess: (data) => {
      queryClient.setQueryData(["case-chat", caseId, chatId], data);
      toast.success("Thanks: feedback recorded.");
    },
    onError: (error) => toast.error(problemText(error)),
  });
  return (
    <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
      <span>
        {turn.model_calls ?? 0} model call{turn.model_calls === 1 ? "" : "s"}
        {turn.cost_usd != null ? ` · $${turn.cost_usd.toFixed(4)}` : ""}
      </span>
      <Button
        size="icon-xs"
        variant={turn.feedback === "helpful" ? "default" : "ghost"}
        aria-label="Helpful"
        data-testid="copilot-helpful"
        disabled={send.isPending}
        onClick={() => send.mutate("helpful")}
      >
        <ThumbsUp />
      </Button>
      <Button
        size="icon-xs"
        variant={turn.feedback === "not_helpful" ? "default" : "ghost"}
        aria-label="Not helpful"
        data-testid="copilot-not-helpful"
        disabled={send.isPending}
        onClick={() => send.mutate("not_helpful")}
      >
        <ThumbsDown />
      </Button>
    </div>
  );
}

function Turn({
  caseId,
  chatId,
  turn,
  onApplyDecision,
  onAsk,
}: {
  caseId: string;
  chatId: string;
  turn: CaseChatTurn;
  onApplyDecision?: (card: CaseActionProposal) => void;
  onAsk: (question: string) => void;
}) {
  const steps = turn.steps ?? [];
  const citations = turn.citations ?? [];
  const cards = turn.actions ?? [];
  const running = busy(turn);
  const last = steps.at(-1);
  return (
    <div className="flex flex-col gap-3" data-testid="copilot-turn" data-status={turn.status}>
      <div className="ml-auto max-w-[85%] rounded-2xl rounded-br-sm bg-primary px-4 py-2.5 text-sm text-primary-foreground">
        {turn.question}
      </div>
      <div className="mr-auto flex w-full max-w-[96%] flex-col gap-3 rounded-2xl rounded-bl-sm border bg-card px-4 py-3">
        <StepLines
          live={running}
          steps={steps.map((s) => ({
            key: s.seq,
            label: s.label,
            detail: s.detail,
            running: running && s.seq === last?.seq,
          }))}
        />
        {running && steps.length === 0 && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader /> {turn.status === "queued" ? "Waiting for the copilot…" : "Thinking…"}
          </div>
        )}
        {turn.status === "failed" && (
          <p className="text-sm text-destructive">
            {turn.answer ?? "The copilot could not answer."}
          </p>
        )}
        {(turn.status === "answered" || turn.status === "no_answer") && turn.answer && (
          <>
            {turn.status === "no_answer" ? (
              <p
                className="text-sm text-amber-700 dark:text-amber-400"
                data-testid="copilot-not-found"
              >
                {turn.answer}
              </p>
            ) : (
              <AnswerText text={turn.answer} citations={citations} />
            )}
          </>
        )}
        {cards.length > 0 && (
          <div className="flex flex-col gap-2" data-testid="copilot-cards">
            {cards.map((card) => (
              <ActionCard
                key={card.action_id}
                card={card}
                caseId={caseId}
                chatId={chatId}
                citations={citations}
                onApplyDecision={onApplyDecision}
                onAsk={onAsk}
              />
            ))}
          </div>
        )}
        {!running && turn.status !== "failed" && (
          <Feedback caseId={caseId} chatId={chatId} turn={turn} />
        )}
      </div>
    </div>
  );
}

export function AskDrawer({
  caseId,
  role,
  open,
  onOpenChange,
  prefill,
  onApplyDecision,
}: {
  caseId: string;
  role: UserRole;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** A question to put in the box when the drawer opens ("Explain reason 2: …"). */
  prefill?: { text: string; nonce: number } | null;
  /** The review screen: a decision card fills that reason on the form. */
  onApplyDecision?: (card: CaseActionProposal) => void;
}) {
  const queryClient = useQueryClient();
  const [chosen, setChosen] = useState<string | null | "new">(null);
  const [message, setMessage] = useState("");
  const bottom = useRef<HTMLDivElement>(null);

  // A new prefill ("Ask about this reason") replaces the box's text once.
  const [seenPrefill, setSeenPrefill] = useState<number | null>(null);
  if (prefill && prefill.nonce !== seenPrefill) {
    setSeenPrefill(prefill.nonce);
    setMessage(prefill.text);
  }

  const list = useQuery({
    queryKey: ["case-chats", caseId],
    queryFn: ({ signal }) => api.caseChats(caseId, signal),
    enabled: open,
  });
  // The newest conversation continues unless the person starts a new one.
  const chatId = chosen === "new" ? null : (chosen ?? list.data?.items[0]?.conversation_id ?? null);
  const chat = useQuery({
    queryKey: ["case-chat", caseId, chatId],
    queryFn: ({ signal }) => api.caseChat(caseId, chatId!, signal),
    enabled: open && chatId !== null,
    refetchInterval: (q) => (busy(q.state.data?.turns.at(-1)) ? 3000 : false),
  });
  const turns = chat.data?.turns ?? [];
  const waiting = busy(turns.at(-1));
  const progress = `${turns.length}:${turns.at(-1)?.status ?? ""}:${turns.at(-1)?.steps?.length ?? 0}:${turns.at(-1)?.actions?.length ?? 0}`;
  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [progress]);

  const ask = useMutation({
    mutationFn: (text: string) => api.askCase(caseId, { conversation_id: chatId, message: text }),
    onSuccess: (accepted) => {
      setMessage("");
      setChosen(accepted.conversation_id);
      void queryClient.invalidateQueries({
        queryKey: ["case-chat", caseId, accepted.conversation_id],
      });
      void queryClient.invalidateQueries({ queryKey: ["case-chats", caseId] });
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 404) {
        setChosen("new");
        toast.info("That conversation is gone; this starts a new one. Ask again.");
        return;
      }
      toast.error(problemText(error));
    },
  });
  const submit = (text: string) => {
    const question = text.trim();
    if (question.length < 2 || ask.isPending || waiting) return;
    ask.mutate(question);
  };

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        className="flex w-full flex-col gap-0 p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-2xl"
        data-testid="ask-drawer"
      >
        <SheetHeader className="border-b px-6 py-4">
          <SheetTitle className="flex items-center gap-2">
            <Sparkles className="size-4 text-primary" /> Ask {caseId}
          </SheetTitle>
          <SheetDescription>
            The copilot reads only this case and its policies, and cites every claim. It can prepare
            an action as a card; nothing happens until you confirm it
            {role === "admin" ? "" : " with your own permissions"}.
          </SheetDescription>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col">
          <div
            className="min-h-0 flex-1 space-y-5 overflow-y-auto px-6 py-5"
            data-testid="copilot-log"
          >
            {(chatId === null || turns.length === 0) && (
              <div className="flex flex-col items-center gap-3 py-10 text-center">
                <Sparkles className="size-8 text-primary" />
                <p className="text-sm font-medium">
                  Ask about this case, its policies, or what to do
                </p>
                <p className="max-w-md text-xs text-muted-foreground">
                  For example: “Read the passport again”, “What if the start date moves to 15
                  January?”, or “What does the policy say about reference letters?”
                </p>
                <div className="flex flex-wrap justify-center gap-2">
                  {QUICK_PROMPTS.map((prompt) => (
                    <Button
                      key={prompt}
                      size="sm"
                      variant="outline"
                      data-testid="copilot-quick-prompt"
                      disabled={ask.isPending}
                      onClick={() => submit(prompt)}
                    >
                      {prompt}
                    </Button>
                  ))}
                </div>
              </div>
            )}
            {chatId !== null &&
              turns.map((turn) => (
                <Turn
                  key={turn.turn_id}
                  caseId={caseId}
                  chatId={chatId}
                  turn={turn}
                  onApplyDecision={onApplyDecision}
                  onAsk={submit}
                />
              ))}
            <div ref={bottom} />
          </div>
          <form
            className="flex flex-col gap-2 border-t px-6 py-3"
            onSubmit={(e) => {
              e.preventDefault();
              submit(message);
            }}
          >
            <div className="flex items-end gap-2">
              <Textarea
                className="min-h-11 flex-1 resize-none"
                rows={2}
                placeholder="Ask in plain words, or ask it to do something on this case"
                data-testid="copilot-input"
                value={message}
                maxLength={2000}
                onChange={(e) => setMessage(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    submit(message);
                  }
                }}
              />
              <Button
                type="submit"
                data-testid="copilot-send"
                disabled={message.trim().length < 2 || ask.isPending || waiting}
              >
                <Send /> Ask
              </Button>
            </div>
            {chatId !== null && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="self-start"
                data-testid="copilot-new"
                onClick={() => setChosen("new")}
              >
                New conversation
              </Button>
            )}
          </form>
        </div>
      </SheetContent>
    </Sheet>
  );
}
