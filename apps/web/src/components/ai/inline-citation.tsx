"use client";

// After Loopwix's inline citation (loopwix-frontend/dashboard/src/components/ai/
// inline-citation.tsx), cut down for the case copilot (SPEC-35): one numbered chip per source,
// with a hover card showing what it is and the cited text. No carousel: each [n] in an answer
// points at exactly one source. Lanyard's Radix HoverCard instead of Base UI's PreviewCard.
import type { ReactNode } from "react";

import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";

export function InlineCitation({
  number,
  title,
  kind,
  detail,
  onOpen,
}: {
  number: number;
  title: string;
  kind?: ReactNode;
  detail?: string | null;
  onOpen?: () => void;
}) {
  return (
    <HoverCard>
      <HoverCardTrigger asChild>
        <button
          type="button"
          data-testid="copilot-cite"
          aria-label={`Source ${number}: ${title}`}
          className="mx-0.5 inline-flex h-5 min-w-5 items-center justify-center rounded bg-brand-tint px-1 align-baseline font-mono text-[11px] font-semibold text-primary hover:bg-primary hover:text-primary-foreground"
          onClick={onOpen}
        >
          {number}
        </button>
      </HoverCardTrigger>
      <HoverCardContent className="w-80 text-xs">
        <p className="flex items-center gap-1.5 font-medium">
          {kind}
          {title}
        </p>
        {detail && (
          <p className="mt-1.5 line-clamp-6 whitespace-pre-wrap text-muted-foreground">{detail}</p>
        )}
      </HoverCardContent>
    </HoverCard>
  );
}
