// Small pieces shared by the case page and the review screen (SPEC-17).
import type { CaseDetail, ItemStatus, Reason } from "@lanyard/ts-common/contracts";
import { AlertTriangle, Bot, FileText, Gavel, ShieldAlert, Shuffle } from "lucide-react";

import { ToneBadge } from "@/components/state-badge";
import { citationLabel, SYSTEM_CODES } from "@/lib/review";

export function Banner({
  tone,
  icon,
  title,
  children,
  testId,
}: {
  tone: "danger" | "warning" | "info";
  icon: React.ReactNode;
  title: string;
  children?: React.ReactNode;
  testId?: string;
}) {
  const classes = {
    danger:
      "border-rose-300 bg-rose-50 text-rose-950 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-100",
    warning:
      "border-amber-300 bg-amber-50 text-amber-950 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-100",
    info: "border-sky-300 bg-sky-50 text-sky-950 dark:border-sky-900 dark:bg-sky-950/40 dark:text-sky-100",
  }[tone];
  return (
    <div
      role="status"
      data-testid={testId}
      className={`flex gap-3 rounded-lg border px-4 py-3 text-sm ${classes}`}
    >
      <span className="mt-0.5 shrink-0 [&_svg]:size-4">{icon}</span>
      <div>
        <p className="font-medium">{title}</p>
        {children && <div className="mt-0.5 opacity-90">{children}</div>}
      </div>
    </div>
  );
}

export function CaseBanners({ detail }: { detail: CaseDetail }) {
  return (
    <div className="flex flex-col gap-2">
      {detail.security_flag && (
        <Banner
          tone="danger"
          icon={<ShieldAlert />}
          title="Security issue: outbound actions are frozen"
          testId="security-banner"
        >
          A document or email held text that tried to instruct the system. Only the compliance lead
          may decide this case.
        </Banner>
      )}
      {detail.degraded && (
        <Banner
          tone="warning"
          icon={<AlertTriangle />}
          title="The check ran in degraded mode"
          testId="degraded-banner"
        >
          A model, tool or retrieval step fell back or failed, so nothing here was approved
          automatically. Check each value against the document.
        </Banner>
      )}
      {detail.triage && (
        <Banner
          tone="info"
          icon={<Shuffle />}
          title="Triage: this email matched no single placement"
        >
          Choose the placement on the review screen before the case can be checked.
        </Banner>
      )}
    </div>
  );
}

const ITEM_TONE: Record<string, "success" | "danger" | "warning" | "neutral"> = {
  satisfied: "success",
  not_accepted: "danger",
  uncertain: "warning",
  missing: "neutral",
};
const ITEM_TEXT: Record<string, string> = {
  satisfied: "Verified",
  not_accepted: "Not accepted",
  uncertain: "Uncertain",
  missing: "Missing",
};

export function Checklist({ items }: { items: ItemStatus[] }) {
  if (!items.length) return <p className="text-sm text-muted-foreground">No required items yet.</p>;
  return (
    <ul className="divide-y rounded-lg border" data-testid="checklist">
      {items.map((item) => (
        <li
          key={item.requirement_id}
          className="flex items-start justify-between gap-3 px-3 py-2 text-sm"
        >
          <div>
            <p className="font-mono text-xs">{item.requirement_id}</p>
            {item.evidence?.slice(0, 2).map((e, i) => (
              <p key={i} className="mt-0.5 text-xs text-muted-foreground">
                “{e.quote.slice(0, 120)}”{e.page ? ` (page ${e.page})` : ""}
              </p>
            ))}
          </div>
          <ToneBadge tone={ITEM_TONE[item.status] ?? "neutral"}>
            {ITEM_TEXT[item.status] ?? item.status}
          </ToneBadge>
        </li>
      ))}
    </ul>
  );
}

export function Citations({
  reason,
  onDocument,
}: {
  reason: Reason;
  onDocument?: (id: string) => void;
}) {
  return (
    <div className="mt-1 flex flex-wrap gap-1">
      {reason.citations.map((citation) => {
        const { kind, label } = citationLabel(citation);
        const icon =
          kind === "rule" || kind === "policy" ? (
            <Gavel className="size-3" />
          ) : kind === "run" ? (
            <Bot className="size-3" />
          ) : (
            <FileText className="size-3" />
          );
        if (kind === "document" && onDocument) {
          return (
            <button
              key={citation}
              type="button"
              onClick={() => onDocument(citation.slice("document:".length))}
              className="inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs hover:bg-muted"
            >
              {icon} {label}
            </button>
          );
        }
        return (
          <span
            key={citation}
            title={citation}
            className="inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs text-muted-foreground"
          >
            {icon} {label}
          </span>
        );
      })}
    </div>
  );
}

export function ReasonList({
  reasons,
  onDocument,
}: {
  reasons: Reason[];
  onDocument?: (id: string) => void;
}) {
  if (!reasons.length) return <p className="text-sm text-muted-foreground">No open reasons.</p>;
  return (
    <ul className="flex flex-col gap-2" data-testid="reasons">
      {reasons.map((reason, i) => (
        <li key={`${i}:${reason.code}`} className="rounded-lg border px-3 py-2 text-sm">
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs">{reason.code}</span>
            {SYSTEM_CODES.has(reason.code) && <ToneBadge tone="warning">System issue</ToneBadge>}
          </div>
          <p className="mt-1">{reason.text}</p>
          <Citations reason={reason} onDocument={onDocument} />
        </li>
      ))}
    </ul>
  );
}

export function money(value: string | null | undefined): string {
  if (!value) return "$0.00";
  const n = Number(value);
  return Number.isFinite(n) ? `$${n.toFixed(n < 0.01 && n > 0 ? 4 : 2)}` : value;
}
