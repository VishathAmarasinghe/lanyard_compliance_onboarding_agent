"use client";

// Copied from Loopwix (loopwix-frontend/dashboard/src/components/agent-builder/cards/
// confirmation-row.tsx) for the case copilot's action cards (SPEC-35), adapted:
// - the row never takes focus when it appears. Loopwix focuses its Approve button; here a
//   focused button would let Enter in the question box confirm a card, and a card is confirmed
//   by a click only (SPEC-35 section 4, ASI09);
// - Confirm and Cancel instead of Approve and Deny; the consequence line is the card's effects,
//   worked out by code;
// - Lanyard's Radix primitives and `cn`.
import { Check, Loader2, Sparkles, X } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemMedia,
  ItemTitle,
} from "@/components/ui/item";

export function ConfirmationRow({
  question,
  consequence,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  busy,
  disabledReason,
  onConfirm,
  onCancel,
  icon,
  children,
  testId,
}: {
  question: string;
  consequence?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  busy: null | "confirm" | "cancel";
  disabledReason?: string | null;
  onConfirm: () => void;
  onCancel: () => void;
  icon?: ReactNode;
  children?: ReactNode;
  testId?: string;
}) {
  const off = busy !== null || Boolean(disabledReason);
  return (
    <Item
      variant="outline"
      size="sm"
      role="group"
      aria-label={question}
      aria-live="polite"
      className="flex-wrap bg-background"
      data-testid={testId}
    >
      <ItemMedia variant="icon">
        {icon ?? <Sparkles className="text-primary" aria-hidden />}
      </ItemMedia>
      <ItemContent>
        <ItemTitle>{question}</ItemTitle>
        {consequence && <ItemDescription>{consequence}</ItemDescription>}
        {disabledReason && <p className="text-xs text-warning">{disabledReason}</p>}
      </ItemContent>
      {children && <div className="w-full">{children}</div>}
      <ItemActions className="w-full justify-end">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy !== null}
          onClick={onCancel}
          data-testid={testId ? `${testId}-cancel` : undefined}
        >
          {busy === "cancel" ? <Loader2 className="motion-safe:animate-spin" /> : <X />}
          {cancelLabel}
        </Button>
        <Button
          type="button"
          size="sm"
          disabled={off}
          onClick={onConfirm}
          onKeyDown={(event) => {
            // A card is confirmed by a deliberate click, never by Enter or Space.
            if (event.key === "Enter" || event.key === " ") event.preventDefault();
          }}
          data-testid={testId ? `${testId}-confirm` : undefined}
        >
          {busy === "confirm" ? <Loader2 className="motion-safe:animate-spin" /> : <Check />}
          {confirmLabel}
        </Button>
      </ItemActions>
    </Item>
  );
}
