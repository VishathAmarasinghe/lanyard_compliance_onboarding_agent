"use client";

// Copied from Loopwix (loopwix-frontend/dashboard/src/components/agent-builder/thread/
// step-lines.tsx) for the case copilot's "What I did" trail (SPEC-35), adapted: one line per
// step the workflow wrote, a spinner on the newest while the turn runs, and a finished turn
// folds into "N steps". Loopwix's knowledge-item variant is not needed here.
import { Check, Loader2 } from "lucide-react";

import {
  Trace,
  TraceCollapsible,
  TraceCollapsibleContent,
  TraceCollapsibleTrigger,
  TraceIcon,
  TraceLine,
  TraceTitle,
} from "@/components/ui/trace";

export interface StepLine {
  key: string | number;
  label: string;
  detail?: string | null;
  running: boolean;
}

function Line({ step }: { step: StepLine }) {
  return (
    <TraceLine status={step.running ? "running" : undefined}>
      <TraceIcon>
        {step.running ? (
          <Loader2 className="motion-safe:animate-spin" />
        ) : (
          <Check className="text-success" />
        )}
      </TraceIcon>
      <TraceTitle title={step.detail ?? undefined}>
        {step.label}
        {step.detail && (
          <span className="ml-1.5 font-normal text-muted-foreground/80"> · {step.detail}</span>
        )}
      </TraceTitle>
      <span className="sr-only">{step.running ? "in progress" : "done"}</span>
    </TraceLine>
  );
}

export function StepLines({ steps, live }: { steps: StepLine[]; live: boolean }) {
  if (!steps.length) return null;
  if (!live) {
    return (
      <Trace data-testid="copilot-trail">
        <TraceCollapsible>
          <TraceCollapsibleTrigger>
            <TraceLine>
              <TraceTitle>
                What I did ({steps.length} step{steps.length === 1 ? "" : "s"})
              </TraceTitle>
            </TraceLine>
          </TraceCollapsibleTrigger>
          <TraceCollapsibleContent>
            <div className="flex flex-col gap-1.5">
              {steps.map((step) => (
                <Line key={step.key} step={step} />
              ))}
            </div>
          </TraceCollapsibleContent>
        </TraceCollapsible>
      </Trace>
    );
  }
  return (
    <Trace aria-label="What the copilot is doing" data-testid="copilot-trail">
      {steps.map((step) => (
        <Line key={step.key} step={step} />
      ))}
    </Trace>
  );
}
