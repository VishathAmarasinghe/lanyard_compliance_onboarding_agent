// The Test knowledge drawer (SPEC-31 build 5, ADR-0048), after Loopwix's knowledge test panel:
// a context bar (client or shared only, country, contract type, "in effect on"), a source rail of
// the policy versions in that context, and a chat with the read-only knowledge agent. Answers cite
// passages as [n] (a click opens the passage), carry a collapsible "What I did" trail, retrieval
// details for admins, and feedback that can become an evaluation question. Changing the context or
// the selection starts a new conversation. Progress arrives as `knowledge_chat.changed` frames on
// the app's EventSource (use-case-stream.ts); a slow poll covers a dropped stream. Imported only by
// the client-side knowledge view.
import type {
  ContractType,
  Country,
  KnowledgeChatTurn,
  KnowledgeCitation,
  KnowledgeDocument,
  UserRole,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  CheckCircle2,
  FileSearch,
  ListChecks,
  MessageSquarePlus,
  Send,
  ShieldCheck,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  Wallet,
} from "lucide-react";
import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";

import {
  ChainOfThought,
  ChainOfThoughtContent,
  ChainOfThoughtHeader,
  ChainOfThoughtStep,
} from "@/components/ai/chain-of-thought";
import { Loader } from "@/components/ai/loader";
import { PolicyViewer } from "@/components/knowledge/policy-viewer";
import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { ApiError, problemText } from "@/lib/api/errors";

const SHARED = "__shared";
const ANY = "__any";
const QUICK_PROMPTS = [
  "What does this client require for a contractor?",
  "What is accepted as photo ID?",
  "How recent must a police clearance be?",
];
const STEP_ICON = {
  rules: ListChecks,
  search: FileSearch,
  read: BookOpen,
  model: Wallet,
  check: ShieldCheck,
} as const;

export interface ClientOption {
  client_id: string;
  name: string;
  country: Country;
}

const today = () => new Date().toISOString().slice(0, 10);
const busy = (turn: KnowledgeChatTurn | undefined) =>
  turn !== undefined && (turn.status === "queued" || turn.status === "running");

// ------------------------------------------------------------------------------- answer text

/** The answer with each [n] as a button that opens its citation. */
function AnswerText({
  text,
  citations,
  onCite,
}: {
  text: string;
  citations: KnowledgeCitation[];
  onCite: (c: KnowledgeCitation) => void;
}) {
  const parts = text.split(/(\[\d+\])/g);
  return (
    <p className="text-sm leading-relaxed whitespace-pre-wrap" data-testid="chat-answer">
      {parts.map((part, i) => {
        const match = /^\[(\d+)\]$/.exec(part);
        const citation = match ? citations[Number(match[1]) - 1] : undefined;
        if (!match || !citation) return <Fragment key={i}>{part}</Fragment>;
        return (
          <button
            key={i}
            type="button"
            data-testid="chat-cite"
            title={`${citation.document_title} ${citation.document_version}`}
            className="mx-0.5 inline-flex h-5 min-w-5 items-center justify-center rounded bg-brand-tint px-1 align-baseline font-mono text-[11px] font-semibold text-primary hover:bg-primary hover:text-primary-foreground"
            onClick={() => onCite(citation)}
          >
            {match[1]}
          </button>
        );
      })}
    </p>
  );
}

function citationPlace(c: KnowledgeCitation): string {
  return [
    (c.section_path ?? []).join(" › "),
    c.clause ? `clause ${c.clause}` : null,
    c.page ? `page ${c.page}` : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

// -------------------------------------------------------------------------------- one turn

function Feedback({ turn, conversationId }: { turn: KnowledgeChatTurn; conversationId: string }) {
  const queryClient = useQueryClient();
  const [value, setValue] = useState<"helpful" | "not_helpful" | null>(turn.feedback ?? null);
  const [note, setNote] = useState(turn.feedback_note ?? "");
  const [expected, setExpected] = useState("");
  const send = useMutation({
    mutationFn: (body: { value: "helpful" | "not_helpful"; save_as_eval: boolean }) =>
      api.knowledgeFeedback(turn.turn_id, {
        value: body.value,
        note: note.trim() || null,
        save_as_eval: body.save_as_eval,
        expected_source: expected.trim() || null,
      }),
    onSuccess: (data, body) => {
      queryClient.setQueryData(["knowledge-chat", conversationId], data);
      toast.success(
        body.save_as_eval ? "Saved as an evaluation question." : "Thanks: feedback recorded.",
      );
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const recorded = turn.feedback ?? null;
  return (
    <div className="flex flex-col gap-2" data-testid="chat-feedback">
      <div className="flex flex-wrap items-center gap-1.5">
        <Button
          size="sm"
          variant={value === "helpful" ? "default" : "outline"}
          data-testid="feedback-helpful"
          disabled={send.isPending}
          onClick={() => {
            setValue("helpful");
            send.mutate({ value: "helpful", save_as_eval: false });
          }}
        >
          <ThumbsUp /> Helpful
        </Button>
        <Button
          size="sm"
          variant={value === "not_helpful" ? "default" : "outline"}
          data-testid="feedback-not-helpful"
          disabled={send.isPending}
          onClick={() => setValue("not_helpful")}
        >
          <ThumbsDown /> Not helpful
        </Button>
        {recorded && (
          <span className="text-xs text-muted-foreground">
            recorded: {recorded === "helpful" ? "helpful" : "not helpful"}
          </span>
        )}
      </div>
      {value === "not_helpful" && recorded !== "not_helpful" && (
        <div className="flex flex-col gap-2 rounded-lg border bg-muted/30 p-3">
          <Textarea
            placeholder="What was wrong? (optional)"
            data-testid="feedback-note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <Input
            placeholder="Which document should have answered it? (optional)"
            data-testid="feedback-expected"
            value={expected}
            onChange={(e) => setExpected(e.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={send.isPending}
              onClick={() => send.mutate({ value: "not_helpful", save_as_eval: false })}
            >
              Send feedback
            </Button>
            <Button
              size="sm"
              data-testid="feedback-save-eval"
              disabled={send.isPending}
              onClick={() => send.mutate({ value: "not_helpful", save_as_eval: true })}
            >
              <MessageSquarePlus /> Save as an evaluation question
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function Turn({
  turn,
  conversationId,
  isAdmin,
  onCite,
}: {
  turn: KnowledgeChatTurn;
  conversationId: string;
  isAdmin: boolean;
  onCite: (c: KnowledgeCitation) => void;
}) {
  const steps = turn.steps ?? [];
  const citations = turn.citations ?? [];
  const running = busy(turn);
  const last = steps.at(-1);
  return (
    <div className="flex flex-col gap-3" data-testid="chat-turn" data-status={turn.status}>
      <div className="ml-auto max-w-[85%] rounded-2xl rounded-br-sm bg-primary px-4 py-2.5 text-sm text-primary-foreground">
        {turn.question}
      </div>
      <div className="mr-auto flex w-full max-w-[92%] flex-col gap-3 rounded-2xl rounded-bl-sm border bg-card px-4 py-3">
        {steps.length > 0 && (
          <ChainOfThought defaultOpen={false} data-testid="chat-trail">
            <ChainOfThoughtHeader>
              What I did ({steps.length} step{steps.length === 1 ? "" : "s"})
            </ChainOfThoughtHeader>
            <ChainOfThoughtContent>
              {steps.map((step) => (
                <ChainOfThoughtStep
                  key={step.seq}
                  icon={STEP_ICON[step.kind] ?? CheckCircle2}
                  label={step.label}
                  description={step.detail ?? undefined}
                  status={running && step.seq === last?.seq ? "active" : "complete"}
                />
              ))}
            </ChainOfThoughtContent>
          </ChainOfThought>
        )}
        {running && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader />
            {last?.label ?? (turn.status === "queued" ? "Waiting for the agent…" : "Thinking…")}
          </div>
        )}
        {turn.status === "failed" && (
          <p className="text-sm text-destructive">{turn.answer ?? "The agent could not answer."}</p>
        )}
        {(turn.status === "answered" || turn.status === "no_answer") && turn.answer && (
          <>
            {turn.status === "no_answer" ? (
              <p
                className="text-sm text-amber-700 dark:text-amber-400"
                data-testid="chat-not-found"
              >
                {turn.answer}
              </p>
            ) : (
              <AnswerText text={turn.answer} citations={citations} onCite={onCite} />
            )}
            {citations.length > 0 && (
              <Collapsible defaultOpen data-testid="chat-sources">
                <CollapsibleTrigger className="text-xs font-medium text-primary">
                  {citations.length} source{citations.length === 1 ? "" : "s"}
                </CollapsibleTrigger>
                <CollapsibleContent className="mt-2 flex flex-col gap-1.5">
                  {citations.map((c, i) => (
                    <button
                      key={c.chunk_id}
                      type="button"
                      className="flex items-start gap-2 rounded-md border px-2.5 py-1.5 text-left text-xs hover:bg-accent"
                      onClick={() => onCite(c)}
                    >
                      <span className="font-mono font-semibold text-primary">[{i + 1}]</span>
                      <span>
                        <span className="font-medium">
                          {c.document_title}
                          {c.document_id ? ` ${c.document_version}` : ""}
                        </span>
                        {citationPlace(c) && (
                          <span className="block text-muted-foreground">{citationPlace(c)}</span>
                        )}
                      </span>
                    </button>
                  ))}
                </CollapsibleContent>
              </Collapsible>
            )}
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
              <span>
                {turn.model_calls ?? 0} model call{turn.model_calls === 1 ? "" : "s"}
                {turn.cost_usd != null ? ` · $${turn.cost_usd.toFixed(4)}` : ""}
              </span>
            </div>
            {isAdmin && (turn.retrieval ?? []).length > 0 && (
              <Collapsible data-testid="chat-retrieval">
                <CollapsibleTrigger className="text-xs font-medium text-muted-foreground hover:text-foreground">
                  Retrieval details
                </CollapsibleTrigger>
                <CollapsibleContent className="mt-2 flex flex-col gap-2">
                  {(turn.retrieval ?? []).map((r, i) => (
                    <div key={i} className="rounded-md border bg-muted/30 p-2 text-xs">
                      <p>
                        <span className="font-medium">Query:</span> {r.query}
                      </p>
                      {Object.keys(r.collections ?? {}).length > 0 && (
                        <p className="text-muted-foreground">
                          Collections:{" "}
                          {Object.entries(r.collections ?? {})
                            .map(([k, v]) => `${k} → ${v}`)
                            .join(", ")}
                        </p>
                      )}
                      {r.no_rule_found && (
                        <p className="text-amber-700 dark:text-amber-400">
                          No rule found{r.abstain_reason ? `: ${r.abstain_reason}` : ""}
                        </p>
                      )}
                      <ul className="mt-1 space-y-0.5 font-mono">
                        {(r.hits ?? []).map((h) => (
                          <li key={h.chunk_id}>
                            {h.document_title} · {h.layer} · fused {h.fused_score.toFixed(3)}
                            {h.rerank_score != null ? ` · rerank ${h.rerank_score.toFixed(3)}` : ""}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </CollapsibleContent>
              </Collapsible>
            )}
            <Feedback turn={turn} conversationId={conversationId} />
          </>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------- the rail

function SourceRail({
  sources,
  selected,
  onChange,
  loading,
}: {
  sources: KnowledgeDocument[];
  selected: Set<string>;
  onChange: (next: Set<string>) => void;
  loading: boolean;
}) {
  const [filter, setFilter] = useState("");
  const shown = sources.filter((s) =>
    `${s.title} ${s.version} ${s.scope}`.toLowerCase().includes(filter.trim().toLowerCase()),
  );
  return (
    <aside
      className="flex min-h-0 flex-col gap-2 border-b p-4 md:border-r md:border-b-0"
      data-testid="source-rail"
    >
      <div className="flex items-center justify-between">
        <p className="text-sm font-semibold">Sources</p>
        <ToneBadge tone="neutral">
          <span data-testid="source-count">
            {selected.size}/{sources.length}
          </span>
        </ToneBadge>
      </div>
      <Input
        placeholder="Filter"
        value={filter}
        data-testid="source-filter"
        onChange={(e) => setFilter(e.target.value)}
      />
      <div className="flex gap-2">
        <Button
          size="sm"
          variant="outline"
          data-testid="source-select-all"
          onClick={() => onChange(new Set(sources.map((s) => s.document_id)))}
        >
          Select all
        </Button>
        <Button
          size="sm"
          variant="ghost"
          data-testid="source-clear"
          onClick={() => onChange(new Set())}
        >
          Clear
        </Button>
      </div>
      <div className="min-h-0 flex-1 space-y-1 overflow-y-auto">
        {loading && <Skeleton className="h-24 w-full" />}
        {!loading && sources.length === 0 && (
          <p className="text-xs text-muted-foreground">
            No active policy is in effect for this context. Upload one first.
          </p>
        )}
        {shown.map((s) => (
          <label
            key={s.document_id}
            className="flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 text-xs hover:bg-accent"
          >
            <input
              type="checkbox"
              className="mt-0.5 accent-[var(--primary)]"
              data-testid={`source-${s.document_id}`}
              checked={selected.has(s.document_id)}
              onChange={(e) => {
                const next = new Set(selected);
                if (e.target.checked) next.add(s.document_id);
                else next.delete(s.document_id);
                onChange(next);
              }}
            />
            <span>
              <span className="block font-medium">{s.title}</span>
              <span className="text-muted-foreground">
                v{s.version} · {s.scope === "shared" ? "shared" : s.scope} · from {s.effective_date}
              </span>
            </span>
          </label>
        ))}
      </div>
    </aside>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <Label className="text-xs">{label}</Label>
      {children}
    </div>
  );
}

// -------------------------------------------------------------------------------- the drawer

export function KnowledgeTestDrawer({
  open,
  onOpenChange,
  role,
  clients,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  role: UserRole;
  clients: ClientOption[];
}) {
  const queryClient = useQueryClient();
  const lead = role === "admin" || role === "compliance_lead";
  const [clientId, setClientId] = useState<string>(lead ? SHARED : (clients[0]?.client_id ?? ""));
  const client = clients.find((c) => c.client_id === clientId) ?? null;
  const [country, setCountry] = useState<string>(ANY);
  const [contract, setContract] = useState<string>(ANY);
  const [asOf, setAsOf] = useState(today());
  const [selected, setSelected] = useState<Set<string> | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [opened, setOpened] = useState<{ id: string; chunk: number | null } | null>(null);
  const [showAdmin, setShowAdmin] = useState(true);
  const bottom = useRef<HTMLDivElement>(null);

  const scope = clientId === SHARED ? null : clientId || null;
  const sourcesQuery = useQuery({
    queryKey: ["knowledge-chat-sources", scope, asOf],
    queryFn: () => api.knowledgeChatSources(scope, asOf),
    enabled: open && (scope !== null || lead),
  });
  const sources = useMemo(() => sourcesQuery.data?.items ?? [], [sourcesQuery.data]);
  // Every source is selected until the person changes the selection.
  const chosen = useMemo(
    () => selected ?? new Set(sources.map((s) => s.document_id)),
    [selected, sources],
  );
  const effectiveCountry = country === ANY ? (client?.country ?? null) : (country as Country);
  const contextKey = `${scope}|${effectiveCountry}|${contract}|${asOf}|${[...chosen].sort().join(",")}`;
  const previousKey = useRef(contextKey);
  useEffect(() => {
    // A new context or selection starts a new conversation (SPEC-31).
    if (previousKey.current !== contextKey) {
      previousKey.current = contextKey;
      setConversationId(null);
    }
  }, [contextKey]);

  const chat = useQuery({
    queryKey: ["knowledge-chat", conversationId],
    queryFn: ({ signal }) => api.knowledgeChat(conversationId!, signal),
    enabled: conversationId !== null,
    // The stream refreshes this on every step; the poll covers a dropped stream.
    refetchInterval: (q) => (busy(q.state.data?.turns.at(-1)) ? 3000 : false),
  });
  const turns = chat.data?.turns ?? [];
  const waiting = busy(turns.at(-1));

  const progress = `${turns.length}:${turns.at(-1)?.status ?? ""}:${turns.at(-1)?.steps?.length ?? 0}`;
  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [progress]);

  const ask = useMutation({
    mutationFn: (text: string) =>
      api.askKnowledge({
        conversation_id: conversationId,
        message: text,
        context: {
          client_id: scope,
          country: effectiveCountry,
          contract_type: contract === ANY ? null : (contract as ContractType),
          as_of: asOf,
        },
        document_ids: [...chosen],
      }),
    onSuccess: (accepted) => {
      setMessage("");
      setConversationId(accepted.conversation_id);
      void queryClient.invalidateQueries({
        queryKey: ["knowledge-chat", accepted.conversation_id],
      });
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setConversationId(null);
        toast.info("The context changed, so this starts a new conversation. Ask again.");
        return;
      }
      toast.error(problemText(error));
    },
  });
  const submit = (text: string) => {
    const question = text.trim();
    if (!question || chosen.size === 0 || ask.isPending || waiting) return;
    ask.mutate(question);
  };

  const onCite = (c: KnowledgeCitation) => {
    if (!c.document_id) {
      toast.info(`${c.document_title}: ${citationPlace(c) || "from the rule checklist"}`);
      return;
    }
    if (!lead) {
      toast.info(`${c.document_title} ${c.document_version}: ${citationPlace(c)}`);
      return;
    }
    setOpened({ id: c.document_id, chunk: c.chunk_index ?? null });
  };

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        className="flex w-full flex-col gap-0 p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-6xl"
        data-testid="knowledge-test-drawer"
      >
        <SheetHeader className="border-b px-6 py-4">
          <SheetTitle className="flex items-center gap-2">
            <Sparkles className="size-4 text-primary" /> Test knowledge
          </SheetTitle>
          <SheetDescription>
            Ask the knowledge agent what the selected policies and rules say. It answers only from
            them, cites every claim, and says so when nothing grounds an answer.
          </SheetDescription>
        </SheetHeader>

        <div
          className="flex flex-wrap items-end gap-3 border-b bg-muted/30 px-6 py-3"
          data-testid="context-bar"
        >
          <Field label="Client">
            <Select
              value={clientId}
              onValueChange={(v) => {
                setClientId(v);
                setCountry(ANY);
                setSelected(null);
              }}
            >
              <SelectTrigger className="w-52" data-testid="chat-client">
                <SelectValue placeholder="Choose a client" />
              </SelectTrigger>
              <SelectContent>
                {lead && <SelectItem value={SHARED}>Shared only</SelectItem>}
                {clients.map((c) => (
                  <SelectItem key={c.client_id} value={c.client_id}>
                    {c.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label="Country">
            <Select value={country} onValueChange={setCountry}>
              <SelectTrigger className="w-40" data-testid="chat-country">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ANY}>
                  {client ? `The client's (${client.country})` : "Any"}
                </SelectItem>
                <SelectItem value="LK">Sri Lanka</SelectItem>
                <SelectItem value="GB">United Kingdom</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="Contract type">
            <Select value={contract} onValueChange={setContract}>
              <SelectTrigger className="w-40" data-testid="chat-contract">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ANY}>Any</SelectItem>
                <SelectItem value="contractor">Contractor</SelectItem>
                <SelectItem value="fixed_term">Fixed term</SelectItem>
                <SelectItem value="permanent">Permanent</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="In effect on">
            <Input
              type="date"
              className="w-40"
              data-testid="chat-as-of"
              value={asOf}
              onChange={(e) => {
                setAsOf(e.target.value || today());
                setSelected(null);
              }}
            />
          </Field>
          {role === "admin" && (
            <label className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
              <Switch
                checked={showAdmin}
                onCheckedChange={setShowAdmin}
                aria-label="Retrieval details"
              />
              Retrieval details
            </label>
          )}
          {conversationId && (
            <Button
              size="sm"
              variant="ghost"
              className={role === "admin" ? "" : "ml-auto"}
              data-testid="chat-new"
              onClick={() => setConversationId(null)}
            >
              New conversation
            </Button>
          )}
        </div>

        <div className="grid min-h-0 flex-1 md:grid-cols-[18rem_1fr]">
          <SourceRail
            sources={sources}
            selected={chosen}
            onChange={setSelected}
            loading={sourcesQuery.isPending && sourcesQuery.fetchStatus !== "idle"}
          />
          <div className="flex min-h-0 flex-col">
            <div
              className="min-h-0 flex-1 space-y-5 overflow-y-auto px-6 py-5"
              data-testid="chat-log"
            >
              {sourcesQuery.isError && (
                <p className="text-sm text-destructive">{problemText(sourcesQuery.error)}</p>
              )}
              {turns.length === 0 && (
                <div className="flex flex-col items-center gap-3 py-10 text-center">
                  <Sparkles className="size-8 text-primary" />
                  <p className="text-sm font-medium">
                    Ask a question about this client&apos;s policies
                  </p>
                  <p className="max-w-md text-xs text-muted-foreground">
                    Only the {chosen.size} selected document{chosen.size === 1 ? "" : "s"} and the
                    rule checklist for this context are searched.
                  </p>
                  <div className="flex flex-wrap justify-center gap-2">
                    {QUICK_PROMPTS.map((prompt) => (
                      <Button
                        key={prompt}
                        size="sm"
                        variant="outline"
                        data-testid="quick-prompt"
                        disabled={chosen.size === 0 || ask.isPending}
                        onClick={() => submit(prompt)}
                      >
                        {prompt}
                      </Button>
                    ))}
                  </div>
                </div>
              )}
              {conversationId &&
                turns.map((turn) => (
                  <Turn
                    key={turn.turn_id}
                    turn={turn}
                    conversationId={conversationId}
                    isAdmin={role === "admin" && showAdmin}
                    onCite={onCite}
                  />
                ))}
              <div ref={bottom} />
            </div>
            <form
              className="flex items-end gap-2 border-t px-6 py-3"
              onSubmit={(e) => {
                e.preventDefault();
                submit(message);
              }}
            >
              <Textarea
                className="min-h-11 flex-1 resize-none"
                rows={2}
                placeholder={
                  chosen.size === 0
                    ? "Select at least one source to ask a question"
                    : "Ask in plain words, e.g. What is accepted as photo ID?"
                }
                data-testid="chat-input"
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
                data-testid="chat-send"
                disabled={!message.trim() || chosen.size === 0 || ask.isPending || waiting}
              >
                <Send /> Ask
              </Button>
            </form>
          </div>
        </div>
        <PolicyViewer
          documentId={opened?.id ?? null}
          focusChunk={opened?.chunk ?? null}
          onClose={() => setOpened(null)}
        />
      </SheetContent>
    </Sheet>
  );
}
