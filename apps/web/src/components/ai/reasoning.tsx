// Ported from the Loopwix dashboard's AI elements (components/ai/reasoning.tsx) for the case
// agent's run trail (SPEC-33). Differences: the content is plain text, never Markdown (the
// agent's words may quote a document, rule 14), and "Thought briefly" replaces the timer.
"use client";

import { BrainIcon, ChevronDownIcon } from "lucide-react";
import type { ComponentProps } from "react";
import { memo, useEffect, useRef, useState } from "react";

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";

const AUTO_CLOSE_DELAY = 1000;

export type ReasoningProps = Omit<ComponentProps<typeof Collapsible>, "children"> & {
  /** The thought is still arriving (the run is running and this is its latest line). */
  isStreaming?: boolean;
  /** The thought, as plain text; null when the server hides thoughts. */
  text: string | null;
};

export const Reasoning = memo(
  ({ className, isStreaming = false, text, ...props }: ReasoningProps) => {
    const [open, setOpen] = useState(isStreaming);
    const wasStreaming = useRef(isStreaming);

    // Opens while it streams; closes itself once, a moment after it is done (Loopwix behaviour).
    useEffect(() => {
      if (isStreaming) {
        setOpen(true);
        wasStreaming.current = true;
        return;
      }
      if (!wasStreaming.current) return;
      wasStreaming.current = false;
      const timer = setTimeout(() => setOpen(false), AUTO_CLOSE_DELAY);
      return () => clearTimeout(timer);
    }, [isStreaming]);

    const hidden = text === null;
    return (
      <Collapsible
        className={cn("not-prose", className)}
        open={open && !hidden}
        onOpenChange={setOpen}
        {...props}
      >
        <CollapsibleTrigger
          disabled={hidden}
          className="group flex items-center gap-2 text-sm text-muted-foreground transition-colors hover:text-foreground disabled:cursor-default"
        >
          <BrainIcon className="size-4" />
          {isStreaming ? (
            <span className="animate-pulse">Thinking…</span>
          ) : (
            <span>{hidden ? "Thought" : "Thought briefly"}</span>
          )}
          {!hidden && (
            <ChevronDownIcon className="size-4 transition-transform group-data-[state=open]:rotate-180" />
          )}
        </CollapsibleTrigger>
        {!hidden && (
          <CollapsibleContent className="mt-2 border-l-2 border-muted pl-4 text-sm whitespace-pre-wrap text-muted-foreground">
            {text}
          </CollapsibleContent>
        )}
      </Collapsible>
    );
  },
);
Reasoning.displayName = "Reasoning";
