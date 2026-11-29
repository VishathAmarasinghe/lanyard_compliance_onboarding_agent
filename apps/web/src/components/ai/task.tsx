// Ported from the Loopwix dashboard's AI elements (components/ai/task.tsx) for the case agent's
// run trail (SPEC-33): one collapsible block per model call's batch of tool steps.
"use client";

import { ChevronDownIcon, ListChecksIcon } from "lucide-react";
import type { ComponentProps, ReactNode } from "react";

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";

export const Task = ({
  defaultOpen = false,
  className,
  ...props
}: ComponentProps<typeof Collapsible>) => (
  <Collapsible className={cn(className)} defaultOpen={defaultOpen} {...props} />
);

export const TaskTrigger = ({
  title,
  trailing,
  className,
  ...props
}: ComponentProps<typeof CollapsibleTrigger> & { title: ReactNode; trailing?: ReactNode }) => (
  <CollapsibleTrigger className={cn("group w-full", className)} {...props}>
    <div className="flex w-full cursor-pointer items-center gap-2 text-sm text-muted-foreground transition-colors hover:text-foreground">
      <ListChecksIcon className="size-4 shrink-0" />
      <span className="min-w-0 flex-1 truncate text-left">{title}</span>
      {trailing}
      <ChevronDownIcon className="size-4 shrink-0 transition-transform group-data-[state=open]:rotate-180" />
    </div>
  </CollapsibleTrigger>
);

export const TaskContent = ({
  children,
  className,
  ...props
}: ComponentProps<typeof CollapsibleContent>) => (
  <CollapsibleContent className={cn("outline-none", className)} {...props}>
    <div className="mt-2 space-y-1.5 border-l-2 border-muted pl-4">{children}</div>
  </CollapsibleContent>
);

export const TaskItem = ({ className, ...props }: ComponentProps<"div">) => (
  <div className={cn("text-sm text-muted-foreground", className)} {...props} />
);
