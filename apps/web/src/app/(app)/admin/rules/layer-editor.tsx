// Editing one layer's items (the Rules page). The list is edited in place; each item opens in a
// side panel; a save bar stays on screen with the effective date and what changed. A client can
// make an inherited item stricter (it copies the item with its ID). A draft from policy opens
// here too, with a banner back to the draft: saving it is the approval (ADR-0055). Errors from
// the API name the item and field. Rendered by the Rules page's client view.
import type { Requirement } from "@lanyard/ts-common/contracts";
import { ChevronDown, Lock, Pencil, Plus, Sparkles, Trash2, Undo2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { JsonEditor } from "@/components/admin/json-editor";
import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  LAYER_LABEL,
  changeSummary,
  changesBetween,
  isDirty,
  today,
  type LayerName,
} from "@/lib/rules";

import { RequirementLine } from "./checklist-view";
import { RequirementSheet, type RequirementDraft } from "./requirement-sheet";

export interface InheritedLayer {
  layer: LayerName;
  title: string;
  requirements: Requirement[];
}

export interface FromDraft {
  id: string;
  label: string;
}

const emptyRequirement = (prefix: string): Requirement => ({
  requirement_id: `${prefix}.`,
  title: "",
  document_type: "police_clearance",
  contract_types: [],
  conditions: { max_age_days: null, accepted_types: [], pending_allowed_until_day: null },
  required_checks: [],
  coordinator_verification: false,
});

/** Problems the API named on `body.requirements.N…`, by item index. */
function problemsByIndex(problems: { path: string; message: string }[]) {
  const out = new Map<number, string[]>();
  const general: string[] = [];
  for (const p of problems) {
    const match = /^body\.requirements\.(\d+)\.?(.*)$/.exec(p.path);
    if (match) {
      const index = Number(match[1]);
      const field = match[2] ? `${match[2].replaceAll("_", " ").replaceAll(".", " › ")}: ` : "";
      out.set(index, [...(out.get(index) ?? []), `${field}${p.message}`]);
    } else
      general.push(p.path.startsWith("body.") ? `${p.path.slice(5)}: ${p.message}` : p.message);
  }
  return { out, general };
}

export function LayerEditor({
  layer,
  title,
  prefix,
  checks,
  base,
  baseLabel,
  initial,
  fromDraft,
  inherited = [],
  saving,
  problems,
  onSave,
  onCancel,
  onDirtyChange,
  onViewDraft,
}: {
  layer: LayerName;
  title: string;
  prefix: string;
  checks: string[];
  /** The newest saved version's items (what the new version is compared with). */
  base: Requirement[];
  baseLabel: string;
  initial?: Requirement[];
  fromDraft?: FromDraft | null;
  inherited?: InheritedLayer[];
  saving: boolean;
  problems: { path: string; message: string }[];
  onSave: (requirements: Requirement[], effective: string) => void;
  onCancel: () => void;
  onDirtyChange: (dirty: boolean) => void;
  onViewDraft?: (draftId: string) => void;
}) {
  const [items, setItems] = useState<Requirement[]>(initial ?? base);
  const [effective, setEffective] = useState(today());
  const [editing, setEditing] = useState<{ draft: RequirementDraft; index: number | null } | null>(
    null,
  );
  const [advanced, setAdvanced] = useState(false);
  const [json, setJson] = useState<{ value: unknown; error: string | null } | null>(null);
  const current = advanced && json && !json.error ? (json.value as Requirement[]) : items;
  const dirty = Boolean(fromDraft) || isDirty(base, current);
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);
  const changes = useMemo(() => changesBetween(base, current), [base, current]);
  const changed = new Map(changes.map((c) => [c.id, c.kind]));
  const removed = changes.filter((c) => c.kind === "removed");
  const { out: rowProblems, general } = problemsByIndex(problems);
  const ownIds = new Set(items.map((r) => r.requirement_id));
  const past = effective < today();

  const startTightening = (source: InheritedLayer, r: Requirement) =>
    setEditing({
      draft: { requirement: r, mode: "existing", tightens: source.layer },
      index: null,
    });

  return (
    <div className="flex flex-col gap-4" data-testid="rules-editor">
      {fromDraft && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-primary/30 bg-primary/5 px-4 py-3 text-sm">
          <Sparkles className="size-4 text-primary" />
          <span>
            Editing the draft from <strong>{fromDraft.label}</strong>. Change anything you disagree
            with; saving this version approves the draft and records it.
          </span>
          {onViewDraft && (
            <Button
              size="sm"
              variant="outline"
              className="ml-auto"
              onClick={() => onViewDraft(fromDraft.id)}
            >
              View the draft
            </Button>
          )}
        </div>
      )}

      <section className="overflow-hidden rounded-xl border bg-card">
        <div className="flex flex-wrap items-center gap-2 border-b bg-muted/40 px-4 py-2">
          <ToneBadge tone="success">{LAYER_LABEL[layer]}</ToneBadge>
          <span className="text-sm font-medium">{title}: new version</span>
          <span className="text-xs text-muted-foreground">compared with {baseLabel}</span>
          <label className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
            <Switch
              checked={advanced}
              aria-label="Edit as JSON"
              onCheckedChange={(v) => {
                if (!v && json && !json.error) setItems(json.value as Requirement[]);
                setJson(null);
                setAdvanced(v);
              }}
            />
            Edit as JSON
          </label>
        </div>
        {advanced ? (
          <div className="p-4">
            <JsonEditor
              initial={items}
              testId="rules-json"
              onChange={(value, error) => setJson({ value, error })}
            />
          </div>
        ) : (
          <>
            {items.length === 0 && (
              <p className="px-4 py-6 text-center text-sm text-muted-foreground">
                No items yet. Add one, or make an inherited item stricter below.
              </p>
            )}
            <div className="divide-y">
              {items.map((r, index) => {
                const kind = changed.get(r.requirement_id);
                const issues = rowProblems.get(index);
                const tightens = inherited.find((l) =>
                  l.requirements.some((x) => x.requirement_id === r.requirement_id),
                );
                return (
                  <div key={r.requirement_id} className={issues ? "bg-destructive/5" : undefined}>
                    <RequirementLine
                      requirement={r}
                      badges={
                        <>
                          {kind === "added" && <ToneBadge tone="success">New</ToneBadge>}
                          {kind === "changed" && <ToneBadge tone="warning">Changed</ToneBadge>}
                          {tightens && (
                            <ToneBadge tone="info">
                              <Lock className="size-3" /> stricter than the{" "}
                              {LAYER_LABEL[tightens.layer].toLowerCase()} item
                            </ToneBadge>
                          )}
                        </>
                      }
                      actions={
                        <>
                          <Button
                            size="icon-sm"
                            variant="ghost"
                            aria-label={`Edit ${r.title}`}
                            data-testid={`edit-requirement-${r.requirement_id}`}
                            onClick={() =>
                              setEditing({
                                draft: {
                                  requirement: r,
                                  mode: "existing",
                                  tightens: tightens?.layer,
                                },
                                index,
                              })
                            }
                          >
                            <Pencil />
                          </Button>
                          <Button
                            size="icon-sm"
                            variant="ghost"
                            aria-label={`Remove ${r.title}`}
                            className="text-muted-foreground hover:text-destructive"
                            onClick={() => setItems(items.filter((_, j) => j !== index))}
                          >
                            <Trash2 />
                          </Button>
                        </>
                      }
                    />
                    {issues && (
                      <ul className="px-4 pb-3 text-xs text-destructive">
                        {issues.map((m) => (
                          <li key={m}>{m}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                );
              })}
              {removed.map((c) => (
                <div
                  key={`removed-${c.id}`}
                  className="flex items-center gap-2 px-4 py-2 text-xs text-muted-foreground"
                >
                  <span className="line-through">{c.title}</span>
                  <ToneBadge tone="danger">Removed</ToneBadge>
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      const back = base.find((r) => r.requirement_id === c.id);
                      if (back) setItems([...items, back]);
                    }}
                  >
                    <Undo2 /> Put back
                  </Button>
                </div>
              ))}
            </div>
            <div className="border-t px-4 py-3">
              <Button
                size="sm"
                variant="outline"
                data-testid="add-requirement"
                onClick={() =>
                  setEditing({
                    draft: { requirement: emptyRequirement(prefix), mode: "new" },
                    index: null,
                  })
                }
              >
                <Plus /> Add a requirement
              </Button>
            </div>
          </>
        )}
      </section>

      {inherited.length > 0 && !advanced && (
        <Collapsible>
          <section className="overflow-hidden rounded-xl border bg-card">
            <CollapsibleTrigger className="group flex w-full items-center gap-2 px-4 py-3 text-left text-sm">
              <ChevronDown className="size-4 transition-transform group-data-[state=closed]:-rotate-90" />
              <span className="font-medium">Inherited items</span>
              <span className="text-xs text-muted-foreground">
                they apply already; make one stricter for this client if its policy asks for more
              </span>
            </CollapsibleTrigger>
            <CollapsibleContent>
              <div className="divide-y border-t">
                {inherited.flatMap((source) =>
                  source.requirements.map((r) => (
                    <RequirementLine
                      key={`${source.layer}-${r.requirement_id}`}
                      requirement={r}
                      badges={<ToneBadge tone="neutral">{source.title}</ToneBadge>}
                      actions={
                        ownIds.has(r.requirement_id) ? (
                          <span className="text-xs text-muted-foreground">made stricter above</span>
                        ) : (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => startTightening(source, r)}
                          >
                            <Lock /> Make stricter
                          </Button>
                        )
                      }
                    />
                  )),
                )}
              </div>
            </CollapsibleContent>
          </section>
        </Collapsible>
      )}

      {general.length > 0 && (
        <ul className="rounded-lg border border-destructive/40 bg-destructive/5 px-4 py-2 text-sm text-destructive">
          {general.map((m) => (
            <li key={m}>{m}</li>
          ))}
        </ul>
      )}

      <div
        className="sticky bottom-0 z-10 -mx-1 flex flex-wrap items-end gap-3 rounded-xl border bg-background/95 px-4 py-3 shadow-lg backdrop-blur"
        data-testid="rules-save-bar"
      >
        <div className="flex flex-col gap-1">
          <Label htmlFor="rules-effective" className="text-xs">
            Applies to cases opened from
          </Label>
          <Input
            id="rules-effective"
            type="date"
            className="h-8 w-44"
            data-testid="rules-effective"
            value={effective}
            onChange={(e) => setEffective(e.target.value)}
          />
        </div>
        <p className="min-w-0 flex-1 text-xs text-muted-foreground">
          <span className="font-medium text-foreground">{changeSummary(base, current)}</span>.{" "}
          {past
            ? "A past date: cases opened since then still keep the version they started with."
            : "Running cases keep the version they started with."}
        </p>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button
          data-testid="rules-save"
          disabled={saving || !effective || !dirty || (advanced && (json?.error ?? null) !== null)}
          onClick={() => onSave(current, effective)}
        >
          {saving ? "Saving…" : fromDraft ? "Save and approve the draft" : "Save new version"}
        </Button>
      </div>

      <RequirementSheet
        draft={editing?.draft ?? null}
        prefix={prefix}
        checks={checks}
        takenIds={items.filter((_, i) => i !== editing?.index).map((r) => r.requirement_id)}
        onClose={() => setEditing(null)}
        onSave={(r) => {
          if (editing?.index != null) {
            setItems(items.map((x, i) => (i === editing.index ? r : x)));
          } else {
            setItems([...items, r]);
          }
          setEditing(null);
        }}
      />
    </div>
  );
}
