// Ported in spirit from the Loopwix dashboard's AI elements (components/ai/plan.tsx and
// queue.tsx) for the case agent's run trail (SPEC-33): the required items as a queue that ticks
// as code works out each item's state, and settles on the gate's verdict.
"use client";

import { CheckIcon, CircleDashedIcon, LoaderCircleIcon, XIcon } from "lucide-react";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

export type QueueState = "pending" | "active" | "done" | "problem";

export const Queue = ({ className, ...props }: ComponentProps<"ul">) => (
  <ul className={cn("flex flex-wrap gap-x-4 gap-y-1.5", className)} {...props} />
);

const ICONS = {
  pending: <CircleDashedIcon className="size-3.5 text-muted-foreground" />,
  active: <LoaderCircleIcon className="size-3.5 animate-spin text-primary" />,
  done: <CheckIcon className="size-3.5 text-emerald-600" />,
  problem: <XIcon className="size-3.5 text-destructive" />,
} as const;

export const QueueItem = ({
  state,
  label,
  className,
  ...props
}: ComponentProps<"li"> & { state: QueueState; label: string }) => (
  <li
    className={cn(
      "flex items-center gap-1.5 text-sm",
      state === "pending" && "text-muted-foreground",
      className,
    )}
    data-state={state}
    {...props}
  >
    {ICONS[state]}
    <span>{label}</span>
  </li>
);
