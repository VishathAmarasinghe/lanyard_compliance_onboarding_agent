// One requirement, edited in a side panel (the Rules page's editor). Plain labels and a hint for
// each condition; the ID is made from the title for a new item and locked afterwards. An item that
// makes an inherited one stricter keeps the inherited ID, and the API refuses it if any field is
// looser (architecture section 2). Rendered by the Rules page's client view.
import type { ContractType, DocumentType, Requirement } from "@lanyard/ts-common/contracts";
import { Info } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Switch } from "@/components/ui/switch";
import {
  CONTRACT_TYPES,
  DATED_TYPES,
  DOCUMENT_TYPES,
  checkLabel,
  documentLabel,
  type LayerName,
} from "@/lib/rules";
import { cn } from "@/lib/utils";

const ID_PATTERN = /^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$/;

export interface RequirementDraft {
  requirement: Requirement;
  /** "new": the ID follows the title; "existing": the ID is fixed. */
  mode: "new" | "existing";
  /** The inherited layer this item makes stricter (its ID is the inherited one). */
  tightens?: LayerName;
}

const slug = (text: string) =>
  text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 60);

function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3 border-b pb-5 last:border-b-0">
      <div>
        <h3 className="text-sm font-medium">{title}</h3>
        {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

function Chip({
  on,
  onToggle,
  children,
  testId,
}: {
  on: boolean;
  onToggle: () => void;
  children: ReactNode;
  testId?: string;
}) {
  return (
    <button
      type="button"
      aria-pressed={on}
      data-testid={testId}
      onClick={onToggle}
      className={cn(
        "rounded-full border px-2.5 py-1 text-xs transition-colors",
        on ? "border-primary bg-primary/10 text-primary" : "hover:bg-muted",
      )}
    >
      {children}
    </button>
  );
}

export function RequirementSheet({
  draft,
  prefix,
  checks,
  takenIds,
  onSave,
  onClose,
}: {
  draft: RequirementDraft | null;
  prefix: string;
  checks: string[];
  takenIds: string[];
  onSave: (r: Requirement) => void;
  onClose: () => void;
}) {
  return (
    <Sheet open={draft !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent
        className="flex w-full flex-col gap-0 p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-xl"
        data-testid="requirement-sheet"
      >
        {draft && (
          <Form
            key={`${draft.mode}-${draft.requirement.requirement_id}`}
            draft={draft}
            prefix={prefix}
            checks={checks}
            takenIds={takenIds}
            onSave={onSave}
            onClose={onClose}
          />
        )}
      </SheetContent>
    </Sheet>
  );
}

function Form({
  draft,
  prefix,
  checks,
  takenIds,
  onSave,
  onClose,
}: {
  draft: RequirementDraft;
  prefix: string;
  checks: string[];
  takenIds: string[];
  onSave: (r: Requirement) => void;
  onClose: () => void;
}) {
  const [r, setR] = useState<Requirement>(draft.requirement);
  const [idTouched, setIdTouched] = useState(draft.mode === "existing");
  const c = r.conditions ?? {};
  const setC = (patch: Partial<NonNullable<Requirement["conditions"]>>) =>
    setR({ ...r, conditions: { ...c, ...patch } });
  const toggle = <T extends string>(list: T[] | undefined, value: T): T[] =>
    (list ?? []).includes(value)
      ? (list ?? []).filter((x) => x !== value)
      : [...(list ?? []), value];
  const num = (text: string) =>
    text.trim() === "" ? null : Math.max(1, Math.round(Number(text))) || null;
  const accepted = (c.accepted_types ?? []).filter((t) => t !== r.document_type);
  const dated = [r.document_type, ...accepted].every((t) => DATED_TYPES.has(t));
  const idTaken = draft.mode === "new" && takenIds.includes(r.requirement_id);
  const idValid = draft.mode === "existing" || ID_PATTERN.test(r.requirement_id);
  const ready = r.title.trim().length > 0 && idValid && !idTaken;
  const setTitle = (title: string) =>
    setR({
      ...r,
      title,
      requirement_id: idTouched ? r.requirement_id : `${prefix}.${slug(title) || "item"}`,
    });
  const save = () => {
    const kinds = [...new Set([r.document_type, ...accepted])];
    onSave({
      ...r,
      title: r.title.trim(),
      conditions: {
        max_age_days: dated ? (c.max_age_days ?? null) : null,
        pending_allowed_until_day: c.pending_allowed_until_day ?? null,
        accepted_types: kinds.length > 1 ? (kinds as DocumentType[]) : [],
      },
    });
  };
  return (
    <>
      <SheetHeader className="border-b px-6 py-4">
        <SheetTitle>
          {draft.mode === "new"
            ? "Add a requirement"
            : draft.tightens
              ? `Make “${draft.requirement.title}” stricter`
              : "Edit requirement"}
        </SheetTitle>
        <SheetDescription>
          {draft.tightens
            ? `This makes the ${draft.tightens} item stricter for this client. It keeps the ${draft.tightens} item's ID, and every field must be at least as strict.`
            : "One document every matching placement must provide, and its conditions."}
        </SheetDescription>
      </SheetHeader>
      <div className="flex-1 overflow-y-auto px-6 py-5">
        <div className="flex flex-col gap-5">
          <Section title="What is required">
            <div className="grid gap-1.5">
              <Label htmlFor="req-title">Name people will see</Label>
              <Input
                id="req-title"
                data-testid="req-title"
                value={r.title}
                placeholder="e.g. Police clearance issued in the last 3 months"
                onChange={(e) => setTitle(e.target.value)}
              />
            </div>
            <div className="grid gap-1.5">
              <Label>Document</Label>
              <Select
                value={r.document_type}
                onValueChange={(v) => setR({ ...r, document_type: v as DocumentType })}
              >
                <SelectTrigger className="w-full" data-testid="req-doc-type">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {DOCUMENT_TYPES.map((d) => (
                    <SelectItem key={d} value={d}>
                      {documentLabel(d)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label>Also accepted instead</Label>
              <div className="flex flex-wrap gap-1.5">
                {DOCUMENT_TYPES.filter((d) => d !== r.document_type).map((d) => (
                  <Chip
                    key={d}
                    on={accepted.includes(d)}
                    onToggle={() => setC({ accepted_types: toggle(accepted as DocumentType[], d) })}
                  >
                    {documentLabel(d)}
                  </Chip>
                ))}
              </div>
            </div>
            <details className="text-xs text-muted-foreground">
              <summary className="cursor-pointer">ID: {r.requirement_id}</summary>
              <div className="mt-2 grid gap-1.5">
                <Input
                  id="req-id"
                  data-testid="req-id"
                  className="font-mono text-xs"
                  disabled={draft.mode === "existing"}
                  value={r.requirement_id}
                  onChange={(e) => {
                    setIdTouched(true);
                    setR({ ...r, requirement_id: e.target.value.toLowerCase() });
                  }}
                />
                <span>
                  {draft.mode === "existing"
                    ? "An ID never changes: cases and history refer to it."
                    : `Lowercase, starting with "${prefix}.". Fixed once saved.`}
                </span>
              </div>
            </details>
            {!idValid && (
              <p className="text-xs text-destructive">The ID must look like {prefix}.item_name.</p>
            )}
            {idTaken && (
              <p className="text-xs text-destructive">
                {r.requirement_id} is already in this list.
              </p>
            )}
          </Section>

          <Section title="When it must arrive and how recent">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor="req-max-age">Issued within (days)</Label>
                <Input
                  id="req-max-age"
                  type="number"
                  min={1}
                  data-testid="req-max-age"
                  disabled={!dated}
                  placeholder={dated ? "No limit" : "Not for this document"}
                  value={dated ? (c.max_age_days ?? "") : ""}
                  onChange={(e) => setC({ max_age_days: num(e.target.value) })}
                />
                <span className="text-xs text-muted-foreground">
                  {dated
                    ? "Counted from the issue date to the start date. 3 months is 90, 6 months 183."
                    : "Only passports, NICs and police clearances carry an issue date."}
                </span>
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="req-pending">May arrive after the start, up to day</Label>
                <Input
                  id="req-pending"
                  type="number"
                  min={1}
                  placeholder="Before the start"
                  value={c.pending_allowed_until_day ?? ""}
                  onChange={(e) => setC({ pending_allowed_until_day: num(e.target.value) })}
                />
                <span className="text-xs text-muted-foreground">
                  Empty: needed before the first day. A case can be ready without it until then.
                </span>
              </div>
            </div>
          </Section>

          <Section title="Who it applies to" hint="None selected: every placement.">
            <div className="flex flex-wrap gap-1.5">
              {CONTRACT_TYPES.map((t) => (
                <Chip
                  key={t.value}
                  on={(r.contract_types ?? []).includes(t.value)}
                  testId={`req-contract-${t.value}`}
                  onToggle={() =>
                    setR({
                      ...r,
                      contract_types: toggle(r.contract_types as ContractType[], t.value),
                    })
                  }
                >
                  {t.label}
                </Chip>
              ))}
            </div>
          </Section>

          <Section
            title="Checks before it counts"
            hint="Code checks the case agent must run on the document; the item is not satisfied until they have run."
          >
            <div className="flex flex-col gap-2">
              {checks.length === 0 && (
                <span className="text-xs text-muted-foreground">No check tools found.</span>
              )}
              {checks.map((name) => (
                <label key={name} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={(r.required_checks ?? []).includes(name)}
                    onChange={() =>
                      setR({ ...r, required_checks: toggle(r.required_checks, name) })
                    }
                  />
                  {checkLabel(name)}
                  <span className="font-mono text-xs text-muted-foreground">{name}</span>
                </label>
              ))}
            </div>
            <label className="flex items-start gap-2 text-sm">
              <Switch
                checked={r.coordinator_verification ?? false}
                onCheckedChange={(v) => setR({ ...r, coordinator_verification: v })}
                aria-label="A coordinator must verify"
              />
              <span>
                A coordinator must verify it
                <span className="block text-xs text-muted-foreground">
                  For checks only a person can do, such as the UK right-to-work check or confirming
                  a degree with the university. The case waits for the coordinator.
                </span>
              </span>
            </label>
          </Section>

          {draft.tightens && (
            <p className="flex gap-2 rounded-lg bg-muted px-3 py-2 text-xs">
              <Info className="mt-0.5 size-3.5 shrink-0" />
              Saving refuses anything looser than the {draft.tightens} item (a longer age limit, a
              later arrival, another document type, fewer contract types, a dropped check).
            </p>
          )}
        </div>
      </div>
      <SheetFooter className="flex-row justify-end gap-2 border-t px-6 py-3">
        <Button variant="outline" onClick={onClose}>
          Cancel
        </Button>
        <Button data-testid="req-save" disabled={!ready} onClick={save}>
          {draft.mode === "new" ? "Add to the list" : "Keep changes"}
        </Button>
      </SheetFooter>
    </>
  );
}
