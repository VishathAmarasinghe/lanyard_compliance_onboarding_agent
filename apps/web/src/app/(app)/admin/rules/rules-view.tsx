"use client";

// Rules you can read and edit (SPEC-31 build 4; SPEC-20 commit 4; architecture section 19).
// Three layers make a client's checklist: the country's legal rules, the agency's standard, and
// the client's own additions. A client adds, never removes or weakens. Every save is a new
// version with an effective date, and running cases keep the version they started under.
// Requirements are edited in a form (JSON stays under Advanced); each layer's history lists its
// versions with a diff summary. Admins and compliance leads edit the shared country and agency
// layers too (`PUT /admin/rules/shared`).
import type {
  ContractType,
  Country,
  DocumentType,
  Requirement,
  RuleSet,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, Info, Pencil, Plus, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { FieldProblems, JsonEditor } from "@/components/admin/json-editor";
import { PageHeader } from "@/components/common/page-header";
import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { problemsOf } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";

const CONTRACT_TYPES: { value: ContractType; label: string }[] = [
  { value: "contractor", label: "Contractor" },
  { value: "fixed_term", label: "Fixed term" },
  { value: "permanent", label: "Permanent" },
];
const DOCUMENT_TYPES: DocumentType[] = [
  "passport",
  "nic",
  "brp",
  "share_code_result",
  "right_to_work_evidence",
  "degree_certificate",
  "police_clearance",
  "signed_nda",
  "background_check_consent",
  "bank_details",
  "offer_contract",
  "emergency_contact",
];
const LAYER_LABEL = { country: "Country", agency: "Agency", client: "Client" } as const;
const LAYER_TONE = { country: "warning", agency: "info", client: "success" } as const;
const today = () => new Date().toISOString().slice(0, 10);
const label = (t: string) => t.replaceAll("_", " ");

/** A requirement applies to a contract type when it lists it, or lists none (all types). */
function appliesTo(req: Requirement, type: ContractType | "all"): boolean {
  const types = req.contract_types ?? [];
  return type === "all" || types.length === 0 || types.includes(type);
}

function conditionsOf(r: Requirement): string {
  const c = r.conditions;
  return (
    [
      c?.max_age_days ? `under ${c.max_age_days} days old` : null,
      c?.accepted_types?.length ? `accepts ${c.accepted_types.map(label).join(", ")}` : null,
      c?.pending_allowed_until_day ? `may arrive by day ${c.pending_allowed_until_day}` : null,
      r.required_checks?.length ? `checks: ${r.required_checks.join(", ")}` : null,
      r.coordinator_verification ? "a coordinator verifies" : null,
    ]
      .filter(Boolean)
      .join("; ") || "—"
  );
}

/** "1 added, 1 changed" between two versions of a layer, by requirement ID. */
export function diffSummary(before: Requirement[] | undefined, after: Requirement[]): string {
  if (!before) return `${after.length} requirement${after.length === 1 ? "" : "s"} (first version)`;
  const old = new Map(before.map((r) => [r.requirement_id, JSON.stringify(r)]));
  const now = new Map(after.map((r) => [r.requirement_id, JSON.stringify(r)]));
  let added = 0;
  let changed = 0;
  let removed = 0;
  for (const [id, text] of now) {
    if (!old.has(id)) added += 1;
    else if (old.get(id) !== text) changed += 1;
  }
  for (const id of old.keys()) if (!now.has(id)) removed += 1;
  const parts = [
    added ? `${added} added` : null,
    changed ? `${changed} changed` : null,
    removed ? `${removed} removed` : null,
  ].filter(Boolean);
  return parts.join(", ") || "no change";
}

// ------------------------------------------------------------------------------ requirements

function RequirementTable({
  rows,
  onEdit,
  onRemove,
}: {
  rows: { req: Requirement; layer?: keyof typeof LAYER_LABEL }[];
  onEdit?: (index: number) => void;
  onRemove?: (index: number) => void;
}) {
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            {rows.some((r) => r.layer) && <TableHead className="w-24">Layer</TableHead>}
            <TableHead>Item</TableHead>
            <TableHead>Document</TableHead>
            <TableHead>Contract types</TableHead>
            <TableHead>Conditions</TableHead>
            {onEdit && <TableHead className="w-20" />}
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.length === 0 && (
            <TableRow>
              <TableCell colSpan={6} className="py-6 text-center text-sm text-muted-foreground">
                No requirements.
              </TableCell>
            </TableRow>
          )}
          {rows.map(({ req: r, layer }, i) => (
            <TableRow key={`${layer ?? ""}-${r.requirement_id}`} data-testid="requirement-row">
              {rows.some((x) => x.layer) && (
                <TableCell>
                  {layer && <ToneBadge tone={LAYER_TONE[layer]}>{LAYER_LABEL[layer]}</ToneBadge>}
                </TableCell>
              )}
              <TableCell>
                <span className="block">{r.title}</span>
                <span className="font-mono text-xs text-muted-foreground">{r.requirement_id}</span>
              </TableCell>
              <TableCell className="text-xs">{label(r.document_type)}</TableCell>
              <TableCell className="text-xs">
                {r.contract_types?.length ? r.contract_types.map(label).join(", ") : "all"}
              </TableCell>
              <TableCell className="text-xs">{conditionsOf(r)}</TableCell>
              {onEdit && (
                <TableCell>
                  <div className="flex justify-end gap-1">
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-label={`Edit ${r.title}`}
                      data-testid={`edit-requirement-${r.requirement_id}`}
                      onClick={() => onEdit(i)}
                    >
                      <Pencil />
                    </Button>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-label={`Remove ${r.title}`}
                      className="text-muted-foreground hover:text-destructive"
                      onClick={() => onRemove?.(i)}
                    >
                      <Trash2 />
                    </Button>
                  </div>
                </TableCell>
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function RequirementDialog({
  initial,
  prefix,
  checks,
  onSave,
  onClose,
}: {
  initial: Requirement | null;
  prefix: string;
  checks: string[];
  onSave: (r: Requirement) => void;
  onClose: () => void;
}) {
  const [r, setR] = useState<Requirement>(
    initial ?? {
      requirement_id: `${prefix}.`,
      title: "",
      document_type: "police_clearance",
      contract_types: [],
      conditions: { max_age_days: null, accepted_types: [], pending_allowed_until_day: null },
      required_checks: [],
      coordinator_verification: false,
    },
  );
  const c = r.conditions ?? {};
  const setC = (patch: Partial<NonNullable<Requirement["conditions"]>>) =>
    setR({ ...r, conditions: { ...c, ...patch } });
  const toggle = (list: string[] | undefined, value: string, on: boolean) =>
    on ? [...new Set([...(list ?? []), value])] : (list ?? []).filter((x) => x !== value);
  const num = (text: string) => (text.trim() === "" ? null : Math.max(0, Math.round(Number(text))));
  const ready = r.title.trim() && /^[a-z0-9_]+(\.[a-z0-9_]+)+$/.test(r.requirement_id);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-2xl" data-testid="requirement-dialog">
        <DialogHeader>
          <DialogTitle>{initial ? "Edit requirement" : "Add a requirement"}</DialogTitle>
          <DialogDescription>
            What a candidate must provide. A client layer may add to a country or agency requirement
            with the same ID, never weaken it.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor="req-title">Title</Label>
              <Input
                id="req-title"
                data-testid="req-title"
                value={r.title}
                onChange={(e) => setR({ ...r, title: e.target.value })}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="req-id">ID</Label>
              <Input
                id="req-id"
                data-testid="req-id"
                className="font-mono"
                disabled={initial !== null}
                value={r.requirement_id}
                onChange={(e) => setR({ ...r, requirement_id: e.target.value.toLowerCase() })}
              />
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label>Document type</Label>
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
                      {label(d)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label>Contract types (none ticked: all)</Label>
              <div className="flex flex-wrap gap-3 pt-1.5 text-sm">
                {CONTRACT_TYPES.map((t) => (
                  <label key={t.value} className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={(r.contract_types ?? []).includes(t.value)}
                      onChange={(e) =>
                        setR({
                          ...r,
                          contract_types: toggle(
                            r.contract_types,
                            t.value,
                            e.target.checked,
                          ) as ContractType[],
                        })
                      }
                    />
                    {t.label}
                  </label>
                ))}
              </div>
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor="req-max-age">Maximum age (days)</Label>
              <Input
                id="req-max-age"
                type="number"
                min={1}
                data-testid="req-max-age"
                value={c.max_age_days ?? ""}
                onChange={(e) => setC({ max_age_days: num(e.target.value) })}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="req-pending">May arrive after the start, by day</Label>
              <Input
                id="req-pending"
                type="number"
                min={1}
                value={c.pending_allowed_until_day ?? ""}
                onChange={(e) => setC({ pending_allowed_until_day: num(e.target.value) })}
              />
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label>Also accepted as this item</Label>
            <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
              {DOCUMENT_TYPES.filter((d) => d !== r.document_type).map((d) => (
                <label key={d} className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={(c.accepted_types ?? []).includes(d)}
                    onChange={(e) =>
                      setC({
                        accepted_types: toggle(
                          c.accepted_types,
                          d,
                          e.target.checked,
                        ) as DocumentType[],
                      })
                    }
                  />
                  {label(d)}
                </label>
              ))}
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label>Required code checks</Label>
            <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
              {checks.length === 0 && (
                <span className="text-muted-foreground">No check tools found.</span>
              )}
              {checks.map((name) => (
                <label key={name} className="flex items-center gap-1.5 font-mono">
                  <input
                    type="checkbox"
                    checked={(r.required_checks ?? []).includes(name)}
                    onChange={(e) =>
                      setR({
                        ...r,
                        required_checks: toggle(r.required_checks, name, e.target.checked),
                      })
                    }
                  />
                  {name}
                </label>
              ))}
            </div>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <Switch
              checked={r.coordinator_verification ?? false}
              onCheckedChange={(v) => setR({ ...r, coordinator_verification: v })}
              aria-label="A coordinator must verify"
            />
            A coordinator must verify this item
          </label>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            data-testid="req-save"
            disabled={!ready}
            onClick={() => onSave({ ...r, title: r.title.trim() })}
          >
            {initial ? "Keep changes" : "Add"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Edit a layer's requirements as a list, with JSON under Advanced, and save a new version. */
function LayerEditor({
  base,
  prefix,
  checks,
  saving,
  problems,
  onSave,
  onCancel,
}: {
  base: Requirement[];
  prefix: string;
  checks: string[];
  saving: boolean;
  problems: { path: string; message: string }[];
  onSave: (requirements: Requirement[], effective: string) => void;
  onCancel: () => void;
}) {
  const [items, setItems] = useState<Requirement[]>(base);
  const [effective, setEffective] = useState(today());
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const [advanced, setAdvanced] = useState(false);
  const [json, setJson] = useState<{ value: unknown; error: string | null } | null>(null);
  const current = advanced && json && !json.error ? (json.value as Requirement[]) : items;
  return (
    <Card data-testid="rules-editor">
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">New version</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor="rules-effective">Effective from</Label>
            <Input
              id="rules-effective"
              type="date"
              className="w-48"
              data-testid="rules-effective"
              value={effective}
              onChange={(e) => setEffective(e.target.value)}
            />
          </div>
          <label className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
            <Switch
              checked={advanced}
              aria-label="Advanced (JSON)"
              onCheckedChange={(v) => {
                if (!v && json && !json.error) setItems(json.value as Requirement[]);
                setJson(null);
                setAdvanced(v);
              }}
            />
            Advanced (JSON)
          </label>
        </div>
        {advanced ? (
          <JsonEditor
            initial={items}
            testId="rules-json"
            onChange={(value, error) => setJson({ value, error })}
          />
        ) : (
          <>
            <RequirementTable
              rows={items.map((req) => ({ req }))}
              onEdit={(i) => setEditing(i)}
              onRemove={(i) => setItems(items.filter((_, j) => j !== i))}
            />
            <div>
              <Button
                size="sm"
                variant="outline"
                data-testid="add-requirement"
                onClick={() => setEditing("new")}
              >
                <Plus /> Add a requirement
              </Button>
            </div>
          </>
        )}
        <p className="text-xs text-muted-foreground">
          {diffSummary(base, current)} compared with the version in effect. Running cases keep their
          version; cases opened from the effective date use this one.
        </p>
        <FieldProblems problems={problems} />
        <div className="flex gap-2">
          <Button
            data-testid="rules-save"
            disabled={saving || !effective || (advanced && (json?.error ?? null) !== null)}
            onClick={() => onSave(current, effective)}
          >
            Save version
          </Button>
          <Button variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      </CardContent>
      {editing !== null && (
        <RequirementDialog
          initial={editing === "new" ? null : (items[editing] ?? null)}
          prefix={prefix}
          checks={checks}
          onClose={() => setEditing(null)}
          onSave={(r) => {
            if (editing === "new") {
              if (items.some((x) => x.requirement_id === r.requirement_id)) {
                toast.error(`${r.requirement_id} is already in this layer.`);
                return;
              }
              setItems([...items, r]);
            } else setItems(items.map((x, i) => (i === editing ? r : x)));
            setEditing(null);
          }}
        />
      )}
    </Card>
  );
}

function HistoryCard({ sets }: { sets: RuleSet[] }) {
  const [open, setOpen] = useState<number | null>(null);
  const sorted = [...sets].sort((a, b) => b.version - a.version);
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm">
          <History className="size-4" /> History
        </CardTitle>
      </CardHeader>
      <CardContent>
        {sorted.length === 0 ? (
          <p className="text-sm text-muted-foreground">No versions yet.</p>
        ) : (
          <ul className="flex flex-col gap-2" data-testid="rules-history">
            {sorted.map((s, i) => (
              <li key={s.version} className="rounded-lg border">
                <Collapsible
                  open={open === s.version}
                  onOpenChange={(o) => setOpen(o ? s.version : null)}
                >
                  <CollapsibleTrigger className="flex w-full flex-wrap items-center gap-2 px-3 py-2 text-left text-sm">
                    <ToneBadge tone={i === 0 ? "success" : "neutral"}>
                      version {s.version}
                    </ToneBadge>
                    <span className="text-muted-foreground">effective {s.effective_date}</span>
                    <span className="ml-auto text-xs" data-testid="history-diff">
                      {diffSummary(sorted[i + 1]?.requirements, s.requirements)}
                    </span>
                  </CollapsibleTrigger>
                  <CollapsibleContent className="px-3 pb-3">
                    <RequirementTable rows={s.requirements.map((req) => ({ req }))} />
                  </CollapsibleContent>
                </Collapsible>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

function useChecks(): string[] {
  const tools = useQuery({ queryKey: ["admin", "tools"], queryFn: () => api.tools() });
  return (tools.data?.items ?? [])
    .map((t) => t.name)
    .filter((n) => /^(check|validate|compare|verify)_/.test(n))
    .sort();
}

// ---------------------------------------------------------------------------------- client tab

function ClientRules({ clientId }: { clientId: string }) {
  const queryClient = useQueryClient();
  const checks = useChecks();
  const query = useQuery({
    queryKey: ["admin", "rules", clientId],
    queryFn: () => api.clientRules(clientId),
  });
  const history = useQuery({
    queryKey: ["admin", "rules-history", "client", clientId],
    queryFn: () => api.ruleHistory({ layer: "client", scope: clientId }),
  });
  const [type, setType] = useState<ContractType | "all">("all");
  const [editing, setEditing] = useState(false);
  const sets = useMemo(() => query.data?.rule_sets ?? [], [query.data]);
  const latestOf = (layer: string) =>
    sets.filter((s) => s.layer === layer).sort((a, b) => b.version - a.version)[0];
  const clientLatest = latestOf("client");
  const save = useMutation({
    mutationFn: (args: { requirements: Requirement[]; effective: string }) =>
      api.saveClientRules(clientId, {
        effective_date: args.effective,
        requirements: args.requirements,
        contract_type: type === "all" ? null : type,
      }),
    onSuccess: (result) => {
      const top = result.rule_sets
        .filter((s) => s.layer === "client")
        .sort((a, b) => b.version - a.version)[0];
      toast.success(`Saved as client version ${top?.version ?? "?"}; running cases keep theirs.`);
      setEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["admin", "rules", clientId] });
      void queryClient.invalidateQueries({
        queryKey: ["admin", "rules-history", "client", clientId],
      });
    },
  });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-64 w-full" />;
  // The full checklist: a client requirement with a lower layer's ID adds to it (shown once).
  const rows: { req: Requirement; layer: keyof typeof LAYER_LABEL }[] = [];
  const seen = new Map<string, number>();
  for (const layer of ["country", "agency", "client"] as const) {
    const set = latestOf(layer);
    for (const req of set?.requirements ?? []) {
      if (!appliesTo(req, type)) continue;
      const at = seen.get(req.requirement_id);
      if (at !== undefined) rows[at] = { req, layer };
      else {
        seen.set(req.requirement_id, rows.length);
        rows.push({ req, layer });
      }
    }
  }
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <Label>Contract type</Label>
          <Select value={type} onValueChange={(v) => setType(v as ContractType | "all")}>
            <SelectTrigger className="w-56" data-testid="rules-contract-type">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Every contract type</SelectItem>
              {CONTRACT_TYPES.map((t) => (
                <SelectItem key={t.value} value={t.value}>
                  {t.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {!editing && (
          <Button data-testid="rules-new-version" onClick={() => setEditing(true)}>
            <Pencil /> Edit client rules
          </Button>
        )}
      </div>
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
            Full checklist
            <span className="text-xs font-normal text-muted-foreground">
              {rows.length} item{rows.length === 1 ? "" : "s"} ·{" "}
              {(["country", "agency", "client"] as const)
                .map((l) => {
                  const s = latestOf(l);
                  return s ? `${LAYER_LABEL[l]} v${s.version}` : `no ${l} layer`;
                })
                .join(" · ")}
            </span>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div data-testid="rules-checklist">
            <RequirementTable rows={rows} />
          </div>
        </CardContent>
      </Card>
      {editing && (
        <LayerEditor
          base={clientLatest?.requirements ?? []}
          prefix={clientId.replaceAll("-", "_")}
          checks={checks}
          saving={save.isPending}
          problems={save.isError ? problemsOf(save.error) : []}
          onSave={(requirements, effective) => save.mutate({ requirements, effective })}
          onCancel={() => {
            setEditing(false);
            save.reset();
          }}
        />
      )}
      {save.isError && problemsOf(save.error).length === 0 && (
        <p className="text-sm text-destructive">{problemText(save.error)}</p>
      )}
      <HistoryCard sets={history.data?.items ?? []} />
    </div>
  );
}

// ---------------------------------------------------------------------------------- shared tab

function SharedLayer({ layer, country }: { layer: "country" | "agency"; country: Country | null }) {
  const queryClient = useQueryClient();
  const checks = useChecks();
  const key = ["admin", "rules-history", layer, country];
  const history = useQuery({
    queryKey: key,
    queryFn: () => api.ruleHistory({ layer, scope: "shared", ...(country ? { country } : {}) }),
  });
  const [editing, setEditing] = useState(false);
  const latest = [...(history.data?.items ?? [])].sort((a, b) => b.version - a.version)[0];
  const save = useMutation({
    mutationFn: (args: { requirements: Requirement[]; effective: string }) =>
      api.saveSharedRules({
        layer,
        country,
        effective_date: args.effective,
        requirements: args.requirements,
      }),
    onSuccess: (result) => {
      queryClient.setQueryData(key, result);
      void queryClient.invalidateQueries({ queryKey: ["admin", "rules"] });
      const top = [...result.items].sort((a, b) => b.version - a.version)[0];
      toast.success(
        `Saved as ${layer} version ${top?.version ?? "?"}. New cases use it; running cases keep theirs.`,
      );
      setEditing(false);
    },
  });
  if (history.isError)
    return <p className="text-sm text-destructive">{problemText(history.error)}</p>;
  if (!history.data) return <Skeleton className="h-64 w-full" />;
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
            {layer === "country" ? `Country layer (${country})` : "Agency layer"}
            {latest && <ToneBadge tone="neutral">version {latest.version}</ToneBadge>}
            {latest && (
              <span className="text-xs font-normal text-muted-foreground">
                effective {latest.effective_date}
              </span>
            )}
            {!editing && (
              <Button
                size="sm"
                className="ml-auto"
                data-testid={`edit-${layer}-layer`}
                onClick={() => setEditing(true)}
              >
                <Pencil /> Edit
              </Button>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <RequirementTable rows={(latest?.requirements ?? []).map((req) => ({ req }))} />
        </CardContent>
      </Card>
      {editing && (
        <LayerEditor
          base={latest?.requirements ?? []}
          prefix={layer === "country" ? (country ?? "country").toLowerCase() : "agency"}
          checks={checks}
          saving={save.isPending}
          problems={save.isError ? problemsOf(save.error) : []}
          onSave={(requirements, effective) => save.mutate({ requirements, effective })}
          onCancel={() => {
            setEditing(false);
            save.reset();
          }}
        />
      )}
      {save.isError && problemsOf(save.error).length === 0 && (
        <p className="text-sm text-destructive">{problemText(save.error)}</p>
      )}
      <HistoryCard sets={history.data.items} />
    </div>
  );
}

// ---------------------------------------------------------------------------------- the page

function Explanation() {
  return (
    <div
      className="flex gap-3 rounded-xl border bg-brand-tint/40 px-4 py-3 text-sm"
      data-testid="rules-explanation"
    >
      <Info className="mt-0.5 size-4 shrink-0 text-primary" />
      <div className="space-y-1">
        <p>
          A client&apos;s checklist has three layers: the <strong>country</strong>&apos;s legal
          requirements, the <strong>agency</strong>&apos;s standard, and the <strong>client</strong>
          &apos;s own additions.
        </p>
        <p className="text-muted-foreground">
          A client adds, never removes or weakens a country or agency item. Each save is a new
          version with an effective date, and a running case keeps the versions it started with.
        </p>
      </div>
    </div>
  );
}

export function RulesView() {
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const [clientId, setClientId] = useState<string>("");
  const chosen = clientId || clients.data?.items[0]?.client_id || "";
  const [country, setCountry] = useState<Country>("LK");
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Rules"
        description="What each candidate must provide, per client and contract type, versioned with an effective date."
      />
      <Explanation />
      <Tabs defaultValue="client">
        <TabsList>
          <TabsTrigger value="client">Client rules</TabsTrigger>
          <TabsTrigger value="agency" data-testid="tab-agency">
            Agency layer
          </TabsTrigger>
          <TabsTrigger value="country" data-testid="tab-country">
            Country layers
          </TabsTrigger>
        </TabsList>
        <TabsContent value="client" className="flex flex-col gap-4 pt-4">
          {clients.isError && (
            <p className="text-sm text-destructive">{problemText(clients.error)}</p>
          )}
          {clients.data && clients.data.items.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No clients yet. Add one on the Clients page; it starts with the country and agency
              layers.
            </p>
          )}
          {clients.data && clients.data.items.length > 0 && (
            <div className="flex flex-col gap-1 rounded-xl border bg-card px-4 py-3">
              <Label>Client</Label>
              <Select value={chosen} onValueChange={setClientId}>
                <SelectTrigger className="w-56" data-testid="rules-client">
                  <SelectValue placeholder="Choose a client" />
                </SelectTrigger>
                <SelectContent>
                  {clients.data.items.map((c) => (
                    <SelectItem key={c.client_id} value={c.client_id}>
                      {c.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          {chosen && <ClientRules key={chosen} clientId={chosen} />}
        </TabsContent>
        <TabsContent value="agency" className="pt-4">
          <SharedLayer layer="agency" country={null} />
        </TabsContent>
        <TabsContent value="country" className="flex flex-col gap-4 pt-4">
          <Select value={country} onValueChange={(v) => setCountry(v as Country)}>
            <SelectTrigger className="w-48" data-testid="rules-country">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="LK">Sri Lanka</SelectItem>
              <SelectItem value="GB">United Kingdom</SelectItem>
            </SelectContent>
          </Select>
          <SharedLayer key={country} layer="country" country={country} />
        </TabsContent>
      </Tabs>
    </section>
  );
}
