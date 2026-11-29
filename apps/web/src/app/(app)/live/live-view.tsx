"use client";

// Live (SPEC-29, ADR-0046): every email and every piece of work Lanyard starts itself, as it
// happens, without choosing anything. A card moves from In progress to Done when Lanyard hands
// the work off, stays there for the retention window, then leaves. The board refreshes on each
// `activity.changed` from the stream (hooks/use-case-stream.ts), and every 30 seconds besides,
// so a card that stops moving shows Stalled even with no events.
import type {
  ActivityItem,
  ActivityKind,
  ActivityStep,
  ActivityStepStatus,
} from "@lanyard/ts-common/contracts";
import { useQuery } from "@tanstack/react-query";
import { cn } from "cn";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Circle,
  ExternalLink,
  Loader2,
  Mail,
  RotateCcw,
  Send,
  Timer,
  Upload,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { type ReactNode, useEffect, useState } from "react";

import { LiveAgentTrail } from "@/components/agent-run/agent-run-trail";
import { useAgentRuns } from "@/components/agent-run/use-agent-run";
import { PageHeader } from "@/components/common/page-header";
import { ToneBadge } from "@/components/state-badge";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api/client";
import {
  clockTime,
  elapsed,
  fileText,
  headline,
  KIND_LABEL,
  leavesIn,
  STATUS_LABEL,
  STATUS_TONE,
  subjectOf,
} from "@/lib/activity";

const KIND_ICON: Record<ActivityKind, LucideIcon> = {
  email: Mail,
  upload: Upload,
  timer: Timer,
  recheck: RotateCcw,
  send: Send,
};

function useNow(intervalMs = 1000): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}

function StepIcon({ status }: { status: ActivityStepStatus }) {
  const common = "size-4 shrink-0";
  if (status === "running")
    return <Loader2 className={cn(common, "animate-spin text-sky-600")} aria-hidden />;
  if (status === "done")
    return <CheckCircle2 className={cn(common, "text-emerald-600")} aria-hidden />;
  if (status === "warning")
    return <AlertTriangle className={cn(common, "text-amber-600")} aria-hidden />;
  return <XCircle className={cn(common, "text-rose-600")} aria-hidden />;
}

function Steps({
  steps: all,
  now,
  agentTrail,
}: {
  steps: ActivityStep[];
  now: Date;
  /** The agent's run trail (SPEC-33), shown inside the Agent step in place of its tool steps. */
  agentTrail?: ReactNode;
}) {
  const steps = agentTrail ? all.filter((step) => step.stage !== "tool") : all;
  if (steps.length === 0) {
    return <p className="text-sm text-muted-foreground">No steps yet.</p>;
  }
  return (
    <ol className="flex flex-col gap-2" aria-label="Steps">
      {steps.map((step) => (
        <li
          key={step.seq}
          className={cn("flex items-start gap-2 text-sm", step.stage === "tool" && "pl-6")}
        >
          <StepIcon status={step.status} />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3">
              <span className={cn(step.stage === "tool" ? "text-muted-foreground" : "font-medium")}>
                {step.label}
                {step.status === "running" && "…"}
              </span>
              <span className="text-xs tabular-nums text-muted-foreground">
                {elapsed(step.started_at, step.finished_at, now)}
              </span>
            </div>
            {step.detail && <p className="text-xs text-muted-foreground">{step.detail}</p>}
            {agentTrail && step.stage === "agent" && agentTrail}
          </div>
          <span className="sr-only">{step.status}</span>
        </li>
      ))}
    </ol>
  );
}

function ActivityCard({
  item,
  now,
  retentionHours,
  defaultOpen,
}: {
  item: ActivityItem;
  now: Date;
  retentionHours: number;
  defaultOpen: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const Icon = KIND_ICON[item.kind];
  const running = item.status === "running" || item.status === "stalled";
  const files = fileText(item.file_count);
  const leaves = leavesIn(item, retentionHours, now);
  // A card with an agent run shows the run's trail in its Agent step, live (SPEC-33).
  const agentCard =
    open &&
    item.case_id != null &&
    (["email", "upload", "recheck"] as string[]).includes(item.kind);
  const runs = useAgentRuns(agentCard ? item.case_id : null);
  const since = Date.parse(item.started_at) - 60_000;
  const hasTrail = (runs.data?.runs ?? []).some((r) => Date.parse(r.started_at) >= since);
  const agentTrail =
    agentCard && hasTrail && item.case_id ? (
      <LiveAgentTrail caseId={item.case_id} since={item.started_at} />
    ) : undefined;
  return (
    <li className="rounded-xl border bg-card">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="flex w-full items-start gap-3 px-4 py-3 text-left"
      >
        <ChevronRight
          className={cn(
            "mt-0.5 size-4 shrink-0 text-muted-foreground transition",
            open && "rotate-90",
          )}
          aria-hidden
        />
        <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="truncate font-medium">{subjectOf(item)}</span>
            <ToneBadge tone="neutral">{KIND_LABEL[item.kind]}</ToneBadge>
            <ToneBadge tone={STATUS_TONE[item.status]}>{STATUS_LABEL[item.status]}</ToneBadge>
          </div>
          <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
            <span className="tabular-nums">{clockTime(item.started_at)}</span>
            {item.sender && <span>{item.sender}</span>}
            {files && <span>{files}</span>}
            {item.client_name && <span>{item.client_name}</span>}
            <span className="tabular-nums">
              {running ? "running " : "took "}
              {elapsed(item.started_at, item.finished_at, now)}
            </span>
            {leaves && <span>{leaves}</span>}
          </div>
          <p
            className={cn(
              "mt-1 text-sm",
              item.status === "failed" && "text-destructive",
              item.status === "not_accepted" && "text-amber-700 dark:text-amber-300",
            )}
          >
            {headline(item)}
          </p>
        </div>
      </button>
      {open && (
        <div className="flex flex-col gap-3 border-t px-4 py-3 pl-14">
          <Steps steps={item.steps ?? []} now={now} agentTrail={agentTrail} />
          {(item.case_id || item.trace_url) && (
            <div className="flex flex-wrap gap-4 text-sm">
              {item.case_id && (
                <Link className="font-mono text-xs underline" href={`/cases/${item.case_id}`}>
                  {item.case_id}
                </Link>
              )}
              {item.trace_url && (
                <a
                  className="inline-flex items-center gap-1 text-xs underline"
                  href={item.trace_url}
                  target="_blank"
                  rel="noreferrer noopener"
                >
                  Trace <ExternalLink className="size-3" aria-hidden />
                </a>
              )}
            </div>
          )}
        </div>
      )}
    </li>
  );
}

function Section({
  title,
  items,
  empty,
  now,
  retentionHours,
  open,
}: {
  title: string;
  items: ActivityItem[];
  empty: string;
  now: Date;
  retentionHours: number;
  open: boolean;
}) {
  return (
    <section className="flex flex-col gap-2" aria-label={title}>
      <h2 className="text-sm font-semibold text-muted-foreground">
        {title} <span className="tabular-nums">({items.length})</span>
      </h2>
      {items.length === 0 ? (
        <p className="flex items-center gap-2 rounded-xl border border-dashed px-4 py-6 text-sm text-muted-foreground">
          <Circle className="size-3" aria-hidden />
          {empty}
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          {items.map((item) => (
            <ActivityCard
              key={item.id}
              item={item}
              now={now}
              retentionHours={retentionHours}
              defaultOpen={open}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

export function LiveView() {
  const now = useNow();
  const query = useQuery({
    queryKey: ["activity"],
    queryFn: ({ signal }) => api.activity(signal),
    refetchInterval: 30_000,
  });
  const data = query.data;
  const hours = data?.retention_hours ?? 3;

  return (
    <section className="flex flex-col gap-6">
      <PageHeader
        title="Live"
        description="Every email and every piece of work Lanyard starts itself, as it happens."
      />
      {query.isPending && (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-20 w-full" />
        </div>
      )}
      {query.isError && (
        <p className="text-sm text-destructive">
          The activity board could not be loaded. {query.error.message}
        </p>
      )}
      {data && (
        <>
          <Section
            title="In progress"
            items={data.in_progress}
            empty="Nothing is being processed right now."
            now={now}
            retentionHours={hours}
            open
          />
          <Section
            title={`Done (last ${hours} hour${hours === 1 ? "" : "s"})`}
            items={data.done}
            empty={`Nothing finished in the last ${hours} hour${hours === 1 ? "" : "s"}.`}
            now={now}
            retentionHours={hours}
            open={false}
          />
        </>
      )}
    </section>
  );
}
