// The checklist in force today, grouped by layer (the Rules page). The contract-type buttons show
// how many items a placement of each type must provide; an item limited to some contract types
// says so, and when no item is limited the page says the choice changes nothing. An inherited item
// a client makes stricter shows once under each layer: muted where it is replaced, marked where it
// tightens. Rendered by the Rules page's client view.
import type { ContractType, Requirement } from "@lanyard/ts-common/contracts";
import { ArrowDownRight, Lock } from "lucide-react";
import { useState, type ReactNode } from "react";

import { ToneBadge } from "@/components/state-badge";
import {
  CONTRACT_LABEL,
  CONTRACT_TYPES,
  LAYER_LABEL,
  LAYER_TONE,
  appliesTo,
  conditionWords,
  contractCounts,
  documentLabel,
  everyItemAppliesToAll,
  type ChecklistGroup,
  type LayerName,
} from "@/lib/rules";
import { cn } from "@/lib/utils";

/** One requirement as a line: name, document, conditions, contract types. */
export function RequirementLine({
  requirement: r,
  muted = false,
  badges,
  actions,
}: {
  requirement: Requirement;
  muted?: boolean;
  badges?: ReactNode;
  actions?: ReactNode;
}) {
  const words = conditionWords(r);
  return (
    <div
      className={cn("flex items-start gap-3 px-4 py-3", muted && "opacity-55")}
      data-testid="requirement-row"
    >
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={cn("font-medium", muted && "line-through decoration-muted-foreground/60")}
          >
            {r.title}
          </span>
          {(r.contract_types?.length ?? 0) > 0 && (
            <ToneBadge tone="neutral">
              {(r.contract_types ?? []).map((t) => CONTRACT_LABEL[t]).join(", ")} only
            </ToneBadge>
          )}
          {badges}
        </div>
        <p className="mt-0.5 text-xs text-muted-foreground">
          {[
            documentLabel(r.document_type).toLowerCase() === r.title.toLowerCase()
              ? null
              : documentLabel(r.document_type),
            ...words,
          ]
            .filter(Boolean)
            .join(" · ") || "No extra conditions"}
        </p>
        <p className="mt-0.5 font-mono text-[11px] text-muted-foreground/70">{r.requirement_id}</p>
      </div>
      {actions && <div className="flex shrink-0 items-center gap-1">{actions}</div>}
    </div>
  );
}

export function GroupHeader({
  layer,
  title,
  version,
  effective,
  note,
}: {
  layer: LayerName;
  title: string;
  version: number | undefined;
  effective: string | undefined;
  note?: string;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 border-b bg-muted/40 px-4 py-2">
      <ToneBadge tone={LAYER_TONE[layer]}>{LAYER_LABEL[layer]}</ToneBadge>
      <span className="text-sm font-medium">{title}</span>
      <span className="text-xs text-muted-foreground">
        {version ? `version ${version} · in force since ${effective}` : "no version yet"}
      </span>
      {note && <span className="ml-auto text-xs text-muted-foreground">{note}</span>}
    </div>
  );
}

export function ChecklistView({
  groups,
  titles,
  notes = {},
}: {
  groups: ChecklistGroup[];
  titles: Record<LayerName, string>;
  notes?: Partial<Record<LayerName, string>>;
}) {
  const [type, setType] = useState<ContractType | "all">("all");
  const counts = contractCounts(groups);
  const uniform = everyItemAppliesToAll(groups);
  const showFilter = groups.some((g) => g.layer === "client") || !uniform;
  return (
    <div className="flex flex-col gap-3">
      {showFilter && (
        <div className="flex flex-wrap items-center gap-2" data-testid="contract-filter">
          <span className="text-xs text-muted-foreground">A placement on</span>
          <div className="inline-flex rounded-lg border bg-muted/40 p-0.5">
            {([{ value: "all", label: "Any contract" }, ...CONTRACT_TYPES] as const).map((t) => (
              <button
                key={t.value}
                type="button"
                aria-pressed={type === t.value}
                data-testid={`contract-${t.value}`}
                onClick={() => setType(t.value)}
                className={cn(
                  "rounded-md px-2.5 py-1 text-xs transition-colors",
                  type === t.value
                    ? "bg-background font-medium shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {t.label}
                <span className="ml-1.5 tabular-nums text-muted-foreground">{counts[t.value]}</span>
              </button>
            ))}
          </div>
          <span className="text-xs text-muted-foreground" data-testid="contract-note">
            {uniform
              ? "Every item applies to every contract type."
              : type === "all"
                ? "Some items apply only to some contract types."
                : `${counts[type]} item${counts[type] === 1 ? "" : "s"} for a ${CONTRACT_LABEL[type].toLowerCase()} placement.`}
          </span>
        </div>
      )}
      <div className="overflow-hidden rounded-xl border bg-card" data-testid="rules-checklist">
        {groups.map((group) => {
          const shown = group.rows.filter((row) => appliesTo(row.requirement, type));
          const hidden = group.rows.length - shown.length;
          return (
            <div key={group.layer} className="border-b last:border-b-0">
              <GroupHeader
                layer={group.layer}
                title={titles[group.layer]}
                version={group.version}
                effective={group.effective}
                note={notes[group.layer]}
              />
              {group.rows.length === 0 && (
                <p className="px-4 py-3 text-sm text-muted-foreground">
                  {group.layer === "client"
                    ? "No items of its own: this client uses the country and agency layers as they are."
                    : "No items."}
                </p>
              )}
              <div className="divide-y">
                {shown.map((row) => (
                  <RequirementLine
                    key={row.requirement.requirement_id}
                    requirement={row.requirement}
                    muted={Boolean(row.replacedBy)}
                    badges={
                      <>
                        {row.replacedBy && (
                          <ToneBadge tone="neutral">
                            <ArrowDownRight className="size-3" /> replaced by the{" "}
                            {LAYER_LABEL[row.replacedBy].toLowerCase()} item below
                          </ToneBadge>
                        )}
                        {row.tightens && (
                          <ToneBadge tone="info">
                            <Lock className="size-3" /> stricter than the{" "}
                            {LAYER_LABEL[row.tightens].toLowerCase()} item
                          </ToneBadge>
                        )}
                      </>
                    }
                  />
                ))}
              </div>
              {hidden > 0 && (
                <p className="border-t px-4 py-2 text-xs text-muted-foreground">
                  {hidden} item{hidden === 1 ? "" : "s"} not for{" "}
                  {CONTRACT_LABEL[type as ContractType].toLowerCase()} placements.
                </p>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
