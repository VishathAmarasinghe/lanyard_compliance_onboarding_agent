"use client";

// The case agent's run trail (SPEC-33, ADR-0052): the agent thinking and acting, drawn the same
// way on the case page's Agent steps tab and inside a Live card's Agent step. It follows
// Loopwix's build chat: thought bubbles ("Thinking…" / "Thought briefly"), tool calls from one
// model call grouped as "N steps at once", the required items as a queue, then the proposal and
// the gate's verdict.
//
// Read-only: nothing here looks like or acts as an approval. The agent's words are plain text
// (no Markdown, no links); they may quote a document.
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Loader2,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";

import { Queue, QueueItem } from "@/components/ai/queue";
import { Reasoning } from "@/components/ai/reasoning";
import { Task, TaskContent, TaskItem, TaskTrigger } from "@/components/ai/task";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { citationLabel } from "@/lib/review";
import { cn } from "@/lib/utils";

import {
  type AgentRunEvent,
  type AgentRunHeader,
  type TrailEntry,
  type VerifierEntry,
  ROUTE_LABEL,
  buildChecklist,
  buildTrail,
  checklistSummary,
  endingText,
  seconds,
  verifierOutcomeText,
} from "./trail-model";
import { useAgentRunEvents, useAgentRuns } from "./use-agent-run";

const OWN_WORDS = "The agent's own words. It may quote documents.";

function OutcomeIcon({ running, failed }: { running: boolean; failed: boolean }) {
  if (running) return <Loader2 className="size-3.5 animate-spin text-primary" />;
  if (failed) return <XCircle className="size-3.5 text-destructive" />;
  return <CheckCircle2 className="size-3.5 text-emerald-600" />;
}

function Entry({
  entry,
  traceUrl,
  titles,
}: {
  entry: TrailEntry;
  traceUrl?: string | null;
  titles?: ReadonlyMap<string, string>;
}) {
  switch (entry.kind) {
    case "plan":
    case "note":
      return (
        <p className="text-sm" title={OWN_WORDS}>
          <span className="mr-2 font-medium">{entry.kind === "plan" ? "Plan" : "Note"}</span>
          <span className="whitespace-pre-wrap text-muted-foreground">
            {entry.text ?? "(hidden)"}
          </span>
        </p>
      );
    case "thought":
      return <Reasoning text={entry.text} isStreaming={entry.streaming} title={OWN_WORDS} />;
    case "steps": {
      const single = entry.steps.length === 1 ? entry.steps[0] : undefined;
      // "Looking at the files and rules" is one line, however many calls it took.
      const setup = entry.title === "Looking at the files and rules";
      if (single || setup) {
        const verb = setup ? entry.title : (single?.verb ?? entry.title);
        const detail = setup ? "" : (single?.detail ?? "");
        return (
          <div className="flex items-center gap-2 text-sm">
            <span className="font-medium">{verb}</span>
            {detail && <span className="truncate text-muted-foreground">{detail}</span>}
            <span className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
              {seconds(entry.durationMs)}
              <OutcomeIcon running={entry.running} failed={entry.failed} />
            </span>
          </div>
        );
      }
      return (
        <Task>
          <TaskTrigger
            title={entry.title}
            trailing={
              <span className="flex items-center gap-2 text-xs">
                {seconds(entry.durationMs)}
                <OutcomeIcon running={entry.running} failed={entry.failed} />
              </span>
            }
          />
          <TaskContent>
            {entry.steps.map((step) => (
              <TaskItem key={step.seq} className="flex items-center gap-2">
                <span className="font-medium text-foreground">{step.verb}</span>
                {step.detail && <span className="truncate">{step.detail}</span>}
                <span className="ml-auto flex items-center gap-2 text-xs">
                  {seconds(step.durationMs)}
                  <OutcomeIcon
                    running={step.outcome === "running"}
                    failed={step.outcome === "failed"}
                  />
                </span>
              </TaskItem>
            ))}
          </TaskContent>
        </Task>
      );
    }
    case "warning":
      return (
        <div className="flex items-start gap-2 text-sm text-amber-700 dark:text-amber-400">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <div>
            <p>{entry.text}</p>
            {entry.problems.length > 0 && (
              <ul className="mt-1 list-disc pl-5 text-xs">
                {entry.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            )}
          </div>
        </div>
      );
    case "proposal": {
      const p = entry.proposal;
      const reasons = p.reasons ?? [];
      return (
        <p className="border-t pt-2 text-sm">
          <span className="mr-2 font-medium">Proposal</span>
          {ROUTE_LABEL[p.route] ?? p.route} · {reasons.length} reason
          {reasons.length === 1 ? "" : "s"}
          {(p.drafts ?? 0) > 0 ? " · draft ready" : ""}
        </p>
      );
    }
    case "gate": {
      const g = entry.gate;
      const conditions = g.conditions ?? [];
      return (
        <div className="text-sm">
          <p className="flex items-center gap-2">
            <ShieldCheck className="size-4 text-primary" />
            <span className="font-medium">Gate</span>
            {ROUTE_LABEL[g.final_route] ?? g.final_route}{" "}
            <span className="text-muted-foreground">
              (
              {g.changed
                ? `made safer from ${ROUTE_LABEL[g.proposed_route] ?? g.proposed_route}`
                : "kept"}
              )
            </span>
          </p>
          {g.changed && conditions.length > 0 && (
            <ul className="mt-1 list-disc pl-10 text-xs text-muted-foreground">
              {conditions.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
          )}
        </div>
      );
    }
    case "end": {
      const text = endingText(entry.end.outcome);
      if (!text) return null;
      return (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
          <p>{text}</p>
          {entry.end.budget_hit && (
            <p className="text-xs text-muted-foreground">Budget: {entry.end.budget_hit}</p>
          )}
          {traceUrl && (
            <a
              href={traceUrl}
              target="_blank"
              rel="noreferrer noopener"
              className="mt-1 inline-flex items-center gap-1 text-xs underline"
            >
              <ExternalLink className="size-3" /> Trace
            </a>
          )}
        </div>
      );
    }
    case "truncated":
      return <p className="text-xs text-muted-foreground">{entry.text}</p>;
    case "verifier":
      return <SecondCheck entry={entry} titles={titles} />;
  }
}

const MODEL_WORDS = "The model's own words. It may quote documents.";

/** The second check before Ready (SPEC-34): read-only, like the rest of the trail. */
function SecondCheck({
  entry,
  titles,
}: {
  entry: VerifierEntry;
  titles?: ReadonlyMap<string, string>;
}) {
  const end = entry.end;
  const objected = entry.verdicts.some((v) => v.objection);
  const cost = end ? Number(end.cost_usd) : 0;
  const meta = [
    end?.model ?? entry.model,
    end ? seconds(end.duration_ms) : null,
    cost > 0 ? "$" + cost.toFixed(3) : null,
  ].filter(Boolean);
  return (
    <div
      id="second-check"
      data-testid="second-check"
      className={cn(
        "flex flex-col gap-2 rounded-lg border p-3 text-sm",
        objected ? "border-amber-500/40 bg-amber-500/5" : "border-primary/30",
      )}
    >
      <p className="flex items-center gap-2">
        <ShieldCheck className="size-4 text-primary" />
        <span className="font-medium">Second check</span>
        <span className="text-muted-foreground">{verifierOutcomeText(entry)}</span>
        {entry.running && <Loader2 className="ml-auto size-3.5 animate-spin text-primary" />}
      </p>
      {entry.thoughts.map((text, i) => (
        <Reasoning
          key={i}
          text={text}
          isStreaming={entry.running && i === entry.thoughts.length - 1}
          title={MODEL_WORDS}
        />
      ))}
      {!entry.running && end && end.outcome !== "off" && entry.thoughts.length === 0 && (
        <p className="text-xs text-muted-foreground">This model does not report its reasoning.</p>
      )}
      {entry.verdicts.length > 0 && (
        <ul className="flex flex-col gap-1">
          {entry.verdicts.map((v) => (
            <li key={v.requirementId} className="flex items-start gap-2">
              {v.objection ? (
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-amber-600" />
              ) : (
                <CheckCircle2 className="mt-0.5 size-3.5 shrink-0 text-emerald-600" />
              )}
              <span>
                <span className="font-medium" title={v.requirementId}>
                  {titles?.get(v.requirementId) ?? v.requirementId}
                </span>
                <span className="text-muted-foreground">
                  {v.objection ? ": " + (v.problem ?? "objection") : ": no objection"}
                </span>
                {v.citations.length > 0 && (
                  <span className="ml-1 text-xs text-muted-foreground">
                    ({v.citations.map((c) => citationLabel(c).label).join(", ")})
                  </span>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
      {end && end.dropped > 0 && (
        <p className="text-xs text-muted-foreground">
          {end.dropped} objection{end.dropped === 1 ? "" : "s"} set aside: they cited something the
          evidence did not hold.
        </p>
      )}
      {(meta.length > 0 || end?.fallback) && (
        <p className="text-xs text-muted-foreground">
          {meta.join(" · ")}
          {end?.fallback ? " · Fallback model used" : ""}
        </p>
      )}
    </div>
  );
}

export function AgentRunTrail({
  run,
  events,
  limit,
  showChecklist = true,
}: {
  run: AgentRunHeader;
  events: AgentRunEvent[];
  /** Show only the latest entries (the Live card). */
  limit?: number;
  showChecklist?: boolean;
}) {
  const running = run.status === "running";
  const entries = useMemo(() => buildTrail(events, running), [events, running]);
  const checklist = useMemo(() => buildChecklist(events), [events]);
  // Item titles for the second check, which names items by ID (the checklist knows their titles).
  const titles = useMemo(
    () => new Map(checklist.map((row) => [row.requirementId, row.label])),
    [checklist],
  );
  const shown = limit ? entries.slice(-limit) : entries;
  return (
    <div className="flex flex-col gap-3" data-testid="agent-run-trail">
      {showChecklist && checklist.length > 0 && (
        <div className="flex flex-col gap-1.5 border-b pb-3">
          <p className="flex items-center justify-between text-xs text-muted-foreground">
            <span>Required items</span>
            <span>{checklistSummary(checklist)}</span>
          </p>
          <Queue>
            {checklist.map((row) => (
              <QueueItem key={row.requirementId} state={row.state} label={row.label} />
            ))}
          </Queue>
        </div>
      )}
      {limit && entries.length > limit && (
        <p className="text-xs text-muted-foreground">{entries.length - limit} earlier steps…</p>
      )}
      {shown.map((entry) => (
        <Entry
          key={`${entry.kind}-${entry.seq}`}
          entry={entry}
          traceUrl={run.trace_url}
          titles={titles}
        />
      ))}
      {running && entries.length === 0 && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" /> Starting…
        </p>
      )}
      {running && <p className="text-[11px] text-muted-foreground">{OWN_WORDS}</p>}
    </div>
  );
}

function runLine(run: AgentRunHeader): string {
  const parts = [run.pass_number ? `Pass ${run.pass_number}` : "Run"];
  parts.push(
    new Date(run.started_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }),
  );
  if (run.status === "running") parts.push("running");
  else if (run.duration_ms != null) parts.push(seconds(run.duration_ms));
  if (run.model_calls) parts.push(`${run.model_calls} model calls`);
  return parts.join(" · ");
}

/** The case page's Agent steps tab. */
export function AgentStepsTab({ caseId, ranAgent }: { caseId: string; ranAgent: boolean }) {
  const runs = useAgentRuns(caseId);
  const [picked, setPicked] = useState<string | null>(null);
  const list = runs.data?.runs ?? [];
  const run = list.find((r) => r.run_id === picked) ?? list[0];
  const events = useAgentRunEvents(run?.run_id, run?.status === "running");

  if (runs.isLoading) return <Skeleton className="h-40 w-full" />;
  if (runs.isError)
    return <p className="text-sm text-destructive">The agent steps could not be loaded.</p>;
  if (!run) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="agent-steps-empty">
        {ranAgent
          ? "This pass ran before agent steps were recorded."
          : "The agent has not run on this case."}
      </p>
    );
  }
  const current = events.data?.run ?? run;
  return (
    <div className="flex flex-col gap-3" data-testid="agent-steps">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{runLine(current)}</span>
        <span className="ml-auto flex items-center gap-2">
          {list.length > 1 && (
            <select
              aria-label="Pass"
              className="rounded-md border bg-background px-2 py-1 text-xs"
              value={run.run_id}
              onChange={(e) => setPicked(e.target.value)}
            >
              {list.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.pass_number ? `Pass ${r.pass_number}` : "Run"} ·{" "}
                  {new Date(r.started_at).toLocaleString(undefined, {
                    dateStyle: "short",
                    timeStyle: "short",
                  })}
                </option>
              ))}
            </select>
          )}
          {current.trace_url && (
            <Button variant="ghost" size="sm" asChild>
              <a href={current.trace_url} target="_blank" rel="noreferrer noopener">
                <ExternalLink /> Trace
              </a>
            </Button>
          )}
        </span>
      </div>
      {events.data ? (
        <AgentRunTrail run={current} events={events.data.events} />
      ) : (
        <Skeleton className="h-32 w-full" />
      )}
      {events.data && !events.data.show_thoughts && (
        <p className="text-xs text-muted-foreground">
          Thoughts are hidden by the agency&apos;s setting.
        </p>
      )}
    </div>
  );
}

/** Inside a Live card's Agent step: the latest few entries, live, with a link to the tab. */
export function LiveAgentTrail({ caseId, since }: { caseId: string; since: string }) {
  const runs = useAgentRuns(caseId);
  const sinceMs = Date.parse(since) - 60_000;
  const run = (runs.data?.runs ?? []).find((r) => Date.parse(r.started_at) >= sinceMs);
  const events = useAgentRunEvents(run?.run_id, run?.status === "running");
  if (!run || !events.data) return null;
  const checklist = buildChecklist(events.data.events);
  return (
    <div className={cn("mt-2 flex flex-col gap-2 rounded-md border bg-muted/30 p-2")}>
      {checklist.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Required items {checklistSummary(checklist)}
        </p>
      )}
      <AgentRunTrail
        run={events.data.run}
        events={events.data.events}
        limit={4}
        showChecklist={false}
      />
      <Link href={`/cases/${caseId}?tab=agent`} className="text-xs underline">
        Open agent steps
      </Link>
    </div>
  );
}
