import type { CaseState } from "@lanyard/ts-common/contracts";
import { cn } from "cn";

import { Badge } from "@/components/ui/badge";
import { STATE_LABEL, STATE_TONE, type Tone } from "@/lib/cases";

const TONE_CLASS: Record<Tone, string> = {
  neutral: "bg-muted text-muted-foreground",
  info: "bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200",
  warning: "bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200",
  danger: "bg-rose-100 text-rose-900 dark:bg-rose-950 dark:text-rose-200",
  success: "bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200",
};

export function ToneBadge({
  tone,
  children,
  className,
}: {
  tone: Tone;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <Badge className={cn("border-transparent", TONE_CLASS[tone], className)}>{children}</Badge>
  );
}

export function StateBadge({ state }: { state: CaseState }) {
  return (
    <ToneBadge tone={STATE_TONE[state]} className="font-medium">
      <span data-testid="state-badge">{STATE_LABEL[state]}</span>
    </ToneBadge>
  );
}
