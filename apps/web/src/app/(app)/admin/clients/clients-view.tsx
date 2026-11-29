"use client";

// Clients (SPEC-20 commit 4, R20-1; architecture sections 19 and 21), redesigned after the
// Loopwix dashboard: a card per screen section, an info icon on every setting, and the settings
// editor in a side panel. Admins add a client from five fields (SPEC-31: the agency defaults fill
// the rest, automation off, no templates) and remove a client that has no history; the API refuses removal otherwise (compliance records are
// kept). The automation switch is the client's kill switch: off sends its next case to Needs
// review. Every save is validated against the contracts and stored as a new settings version.
import type {
  ActionType,
  ApprovalMode,
  ClientCreate,
  ClientInfo,
  ClientSettings,
  Country,
  EmailPurpose,
  RetentionBasis,
  Tone,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, Plus, Settings2, Trash2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";

import { FieldProblems, JsonEditor } from "@/components/admin/json-editor";
import { InfoHint } from "@/components/common/info-hint";
import { PageHeader } from "@/components/common/page-header";
import { ToneBadge } from "@/components/state-badge";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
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
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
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
import {
  clientIdFrom,
  COUNTRY_LABEL,
  NUMERIC_SETTINGS,
  problemsOf,
  SETTING_HELP,
  withNumber,
} from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { ACTION_LABEL, PURPOSE_LABEL } from "@/lib/approvals";

import { ContactsPanel, HandoffSection, TemplatesPanel } from "./client-setup-parts";

const ACTIONS = Object.keys(ACTION_LABEL) as ActionType[];
const PURPOSES = Object.keys(PURPOSE_LABEL) as EmailPurpose[];
const COUNTRIES = Object.keys(COUNTRY_LABEL) as Country[];
const ANY = "__any";

/** A label with its info icon (what the setting means). */
function HintLabel({ htmlFor, label, help }: { htmlFor?: string; label: string; help: string }) {
  return (
    <div className="flex items-center gap-1.5">
      <Label htmlFor={htmlFor}>{label}</Label>
      <InfoHint label={label}>{help}</InfoHint>
    </div>
  );
}

function Section({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <section className="space-y-3 rounded-xl border bg-card p-4">
      <div>
        <h3 className="text-sm font-semibold">{title}</h3>
        {description && <p className="text-xs text-muted-foreground">{description}</p>}
      </div>
      {children}
    </section>
  );
}

function AutomationSwitch({ client }: { client: ClientInfo }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [note, setNote] = useState("");
  const mutation = useMutation({
    mutationFn: (enabled: boolean) => api.setAutomation(client.client_id, enabled, note.trim()),
    onSuccess: (_, enabled) => {
      toast.success(
        enabled
          ? `${client.name}: automation on.`
          : `${client.name}: automation off; its next case goes to Needs review.`,
      );
      setConfirming(false);
      setNote("");
      void queryClient.invalidateQueries({ queryKey: ["admin", "clients"] });
      void queryClient.invalidateQueries({ queryKey: ["admin", "settings", client.client_id] });
    },
    onError: (error) => toast.error(problemText(error)),
  });
  return (
    <>
      <Switch
        aria-label={`Automation for ${client.name}`}
        data-testid={`automation-${client.client_id}`}
        checked={client.automation_enabled}
        disabled={mutation.isPending}
        onCheckedChange={(checked) => (checked ? mutation.mutate(true) : setConfirming(true))}
      />
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Turn automation off for {client.name}?</DialogTitle>
            <DialogDescription>
              Nothing is approved automatically while it is off: every case goes to Needs review.
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="automation-note">Why (kept in the audit log)</Label>
            <Input
              id="automation-note"
              data-testid="automation-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirming(false)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              data-testid="automation-off"
              disabled={mutation.isPending}
              onClick={() => mutation.mutate(false)}
            >
              Turn automation off
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function AddClientDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const empty: ClientCreate = {
    client_id: "",
    name: "",
    country: "LK",
    hr_contact: "",
    hr_contact_name: null,
    tone: "friendly",
  };
  const [form, setForm] = useState<ClientCreate>(empty);
  const [idTouched, setIdTouched] = useState(false);
  const create = useMutation({
    mutationFn: (body: ClientCreate) => api.createClient(body),
    onSuccess: (client) => {
      toast.success(
        `${client.name} added. Automation is off: add policies, rules and placements, then switch it on.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["admin", "clients"] });
      setForm(empty);
      setIdTouched(false);
      onOpenChange(false);
    },
  });
  const set = (patch: Partial<ClientCreate>) => setForm((now) => ({ ...now, ...patch }));
  const ready =
    form.name.trim() && form.client_id && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(form.hr_contact);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Add a client</DialogTitle>
          <DialogDescription>
            The client starts from the agency&apos;s defaults: every outbound action needs approval,
            hand-off by email to the HR contact, and the country and agency rules.
          </DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (ready) create.mutate({ ...form, name: form.name.trim() });
          }}
        >
          <div className="grid gap-1.5">
            <Label htmlFor="new-client-name">Company name</Label>
            <Input
              id="new-client-name"
              data-testid="new-client-name"
              placeholder="Acme Retail"
              value={form.name}
              onChange={(e) =>
                set({
                  name: e.target.value,
                  ...(idTouched ? {} : { client_id: clientIdFrom(e.target.value) }),
                })
              }
            />
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <HintLabel
                htmlFor="new-client-id"
                label="Client id"
                help="A short lowercase id used in links, rules and policy scopes, for example 'acme'. Letters, digits and dashes; it cannot be changed later."
              />
              <Input
                id="new-client-id"
                data-testid="new-client-id"
                className="font-mono"
                value={form.client_id}
                onChange={(e) => {
                  setIdTouched(true);
                  set({ client_id: e.target.value.toLowerCase() });
                }}
              />
            </div>
            <div className="grid gap-1.5">
              <HintLabel
                label="Country"
                help="Where the placements are. The country's own rules (for example the UK right-to-work check) apply on top of the client's rule set, and working days follow its public holidays."
              />
              <Select value={form.country} onValueChange={(v) => set({ country: v as Country })}>
                <SelectTrigger className="w-full" data-testid="new-client-country">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {COUNTRIES.map((c) => (
                    <SelectItem key={c} value={c}>
                      {COUNTRY_LABEL[c]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <HintLabel
                htmlFor="new-client-hr"
                label="HR contact email"
                help={SETTING_HELP.hr_contact}
              />
              <Input
                id="new-client-hr"
                type="email"
                data-testid="new-client-hr"
                placeholder="hr@acme.example"
                value={form.hr_contact}
                onChange={(e) => set({ hr_contact: e.target.value.trim() })}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="new-client-hr-name">HR contact name (optional)</Label>
              <Input
                id="new-client-hr-name"
                data-testid="new-client-hr-name"
                value={form.hr_contact_name ?? ""}
                onChange={(e) => set({ hr_contact_name: e.target.value || null })}
              />
            </div>
          </div>
          <div className="grid gap-1.5">
            <HintLabel label="Email tone" help={SETTING_HELP.tone} />
            <Select value={form.tone ?? "friendly"} onValueChange={(v) => set({ tone: v as Tone })}>
              <SelectTrigger className="w-full sm:w-56" data-testid="new-client-tone">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="friendly">Friendly</SelectItem>
                <SelectItem value="formal">Formal</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <p className="rounded-lg border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            Automation starts off. Add policies, rules and placements, then switch automation on.
          </p>
          <FieldProblems problems={create.isError ? problemsOf(create.error) : []} />
          {create.isError && problemsOf(create.error).length === 0 && (
            <p className="text-sm text-destructive">{problemText(create.error)}</p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button
              type="submit"
              data-testid="new-client-save"
              disabled={!ready || create.isPending}
            >
              {create.isPending ? "Adding…" : "Add client"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RemoveClient({ client }: { client: ClientInfo }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const remove = useMutation({
    mutationFn: () => api.deleteClient(client.client_id),
    onSuccess: () => {
      toast.success(`${client.name} removed.`);
      setOpen(false);
      void queryClient.invalidateQueries({ queryKey: ["admin", "clients"] });
    },
    onError: (error) => {
      setOpen(false);
      toast.error(problemText(error), { duration: 10_000 });
    },
  });
  return (
    <>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={`Remove ${client.name}`}
        data-testid={`remove-client-${client.client_id}`}
        className="text-muted-foreground hover:text-destructive"
        onClick={() => setOpen(true)}
      >
        <Trash2 />
      </Button>
      <AlertDialog open={open} onOpenChange={setOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Remove {client.name}?</AlertDialogTitle>
            <AlertDialogDescription>
              Its settings, rule sets, email templates, tool switches and policy records are
              deleted. This works only for a client with no candidates&apos; history yet: a client
              with placements or cases is kept for compliance (switch its automation off instead).
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              data-testid="remove-client-confirm"
              variant="destructive"
              disabled={remove.isPending}
              onClick={(event) => {
                event.preventDefault();
                remove.mutate();
              }}
            >
              Remove client
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function ApprovalRules({
  settings,
  onChange,
}: {
  settings: ClientSettings;
  onChange: (s: ClientSettings) => void;
}) {
  const rules = settings.approval_rules ?? [];
  const set = (index: number, patch: Partial<(typeof rules)[number]>) =>
    onChange({
      ...settings,
      approval_rules: rules.map((r, i) => (i === index ? { ...r, ...patch } : r)),
    });
  return (
    <div className="flex flex-col gap-2">
      {rules.length > 0 && (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Action</TableHead>
                <TableHead>Email purpose</TableHead>
                <TableHead>Mode</TableHead>
                <TableHead className="w-10" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {rules.map((rule, i) => (
                <TableRow key={i}>
                  <TableCell>
                    <Select
                      value={rule.action}
                      onValueChange={(v) =>
                        set(i, {
                          action: v as ActionType,
                          email_purpose: v === "send_email" ? rule.email_purpose : null,
                        })
                      }
                    >
                      <SelectTrigger className="w-48">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {ACTIONS.map((a) => (
                          <SelectItem key={a} value={a}>
                            {ACTION_LABEL[a]}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </TableCell>
                  <TableCell>
                    <Select
                      value={rule.email_purpose ?? ANY}
                      disabled={rule.action !== "send_email"}
                      onValueChange={(v) =>
                        set(i, { email_purpose: v === ANY ? null : (v as EmailPurpose) })
                      }
                    >
                      <SelectTrigger className="w-44">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={ANY}>Any</SelectItem>
                        {PURPOSES.map((p) => (
                          <SelectItem key={p} value={p}>
                            {PURPOSE_LABEL[p]}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </TableCell>
                  <TableCell>
                    <Select
                      value={rule.mode}
                      onValueChange={(v) => set(i, { mode: v as ApprovalMode })}
                    >
                      <SelectTrigger className="w-40">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="automatic">Automatic</SelectItem>
                        <SelectItem value="approval_required">Approval required</SelectItem>
                      </SelectContent>
                    </Select>
                  </TableCell>
                  <TableCell>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-label="Remove rule"
                      onClick={() =>
                        onChange({ ...settings, approval_rules: rules.filter((_, j) => j !== i) })
                      }
                    >
                      <Trash2 />
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <div>
        <Button
          size="sm"
          variant="outline"
          onClick={() =>
            onChange({
              ...settings,
              approval_rules: [
                ...rules,
                { action: "send_email", email_purpose: null, mode: "approval_required" },
              ],
            })
          }
        >
          <Plus /> Add a rule
        </Button>
      </div>
    </div>
  );
}

function NumberField({
  setting,
  current,
  version,
  onChange,
}: {
  setting: (typeof NUMERIC_SETTINGS)[number];
  current: ClientSettings;
  version: number;
  onChange: (s: ClientSettings) => void;
}) {
  const unit = "unit" in setting ? setting.unit : null;
  return (
    <div className="grid gap-1.5">
      <HintLabel htmlFor={`setting-${setting.key}`} label={setting.label} help={setting.help} />
      <div className="relative">
        <Input
          id={`setting-${setting.key}`}
          data-testid={`setting-${setting.key}`}
          type="number"
          step={setting.step}
          min={setting.min}
          max={setting.max}
          className={unit ? "pr-28" : undefined}
          defaultValue={String(current[setting.key] ?? "")}
          key={`${version}-${setting.key}`}
          onChange={(e) => onChange(withNumber(current, setting.key, e.target.value))}
        />
        {unit && (
          <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
            {unit}
          </span>
        )}
      </div>
    </div>
  );
}

function SettingsForm({
  clientId,
  current,
  version,
  dirty,
  onChange,
}: {
  clientId: string;
  current: ClientSettings;
  version: number;
  dirty: boolean;
  onChange: (s: ClientSettings) => void;
}) {
  const signoff = current.signoff;
  return (
    <div className="flex flex-col gap-4">
      <HandoffSection
        clientId={clientId}
        current={current}
        version={version}
        dirty={dirty}
        onChange={onChange}
      />

      <Section title="Automation" description="What may happen without a person.">
        <div className="flex items-center justify-between gap-4">
          <HintLabel label="Allow automatic approval" help={SETTING_HELP.auto_approval_allowed} />
          <Switch
            aria-label="Allow automatic approval"
            data-testid="setting-auto_approval_allowed"
            checked={current.auto_approval_allowed}
            disabled={signoff.required}
            onCheckedChange={(v) => onChange({ ...current, auto_approval_allowed: v })}
          />
        </div>
      </Section>

      <Section
        title="Quality"
        description="How sure the agent must be, and how often a person checks."
      >
        <div className="grid gap-4 sm:grid-cols-2">
          {NUMERIC_SETTINGS.filter((s) => s.group === "quality").map((s) => (
            <NumberField
              key={s.key}
              setting={s}
              current={current}
              version={version}
              onChange={onChange}
            />
          ))}
        </div>
      </Section>

      <Section
        title="Timers"
        description="Counted in working days: weekends and public holidays are skipped."
      >
        <div className="grid gap-4 sm:grid-cols-2">
          {NUMERIC_SETTINGS.filter((s) => s.group === "timers").map((s) => (
            <NumberField
              key={s.key}
              setting={s}
              current={current}
              version={version}
              onChange={onChange}
            />
          ))}
        </div>
      </Section>

      <Section title="Client sign-off" description="Whether the client's HR approves each case.">
        <div className="flex items-center justify-between gap-4">
          <HintLabel label="Sign-off required" help={SETTING_HELP.signoff_required} />
          <Switch
            aria-label="Sign-off required"
            checked={signoff.required}
            onCheckedChange={(v) =>
              onChange({
                ...current,
                signoff: { ...signoff, required: v },
                auto_approval_allowed: v ? false : current.auto_approval_allowed,
              })
            }
          />
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <HintLabel
              htmlFor="signoff-contact"
              label="HR contact"
              help={SETTING_HELP.hr_contact}
            />
            <Input
              id="signoff-contact"
              type="email"
              defaultValue={signoff.hr_contact ?? ""}
              key={`${version}-hr`}
              onChange={(e) =>
                onChange({
                  ...current,
                  signoff: { ...signoff, hr_contact: e.target.value.trim() || null },
                })
              }
            />
          </div>
          <div className="grid gap-1.5">
            <HintLabel
              htmlFor="signoff-ttl"
              label="Link valid for"
              help={SETTING_HELP.link_ttl_hours}
            />
            <div className="relative">
              <Input
                id="signoff-ttl"
                type="number"
                min={1}
                max={720}
                className="pr-16"
                defaultValue={String(signoff.link_ttl_hours ?? 72)}
                key={`${version}-ttl`}
                onChange={(e) => {
                  const hours = Number(e.target.value);
                  if (e.target.value.trim() && !Number.isNaN(hours)) {
                    onChange({ ...current, signoff: { ...signoff, link_ttl_hours: hours } });
                  }
                }}
              />
              <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
                hours
              </span>
            </div>
          </div>
        </div>
      </Section>

      <Section title="Candidate emails and records">
        <div className="grid gap-4 sm:grid-cols-3">
          <div className="grid gap-1.5">
            <HintLabel label="Email tone" help={SETTING_HELP.tone} />
            <Select
              value={current.tone}
              onValueChange={(v) => onChange({ ...current, tone: v as Tone })}
            >
              <SelectTrigger className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="friendly">Friendly</SelectItem>
                <SelectItem value="formal">Formal</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-1.5">
            <HintLabel label="Delete documents" help={SETTING_HELP.retention} />
            <div className="relative">
              <Input
                type="number"
                min={1}
                max={3650}
                className="pr-12"
                aria-label="Retention days"
                defaultValue={String(current.retention.days)}
                key={`${version}-retention`}
                onChange={(e) => {
                  const days = Number(e.target.value);
                  if (e.target.value.trim() && !Number.isNaN(days)) {
                    onChange({ ...current, retention: { ...current.retention, days } });
                  }
                }}
              />
              <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
                days
              </span>
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label>After</Label>
            <Select
              value={current.retention.basis}
              onValueChange={(v) =>
                onChange({
                  ...current,
                  retention: { ...current.retention, basis: v as RetentionBasis },
                })
              }
            >
              <SelectTrigger className="w-full" aria-label="Retention counts from">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="days_after_close">the case closes</SelectItem>
                <SelectItem value="days_after_start">the placement starts</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
      </Section>

      <Section title="Approval rules">
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
          Outbound actions and whether a person approves them first.
          <InfoHint label="Approval rules">{SETTING_HELP.approval_rules}</InfoHint>
        </div>
        <ApprovalRules settings={current} onChange={onChange} />
      </Section>
    </div>
  );
}

function SettingsSheet({ clientId, onClose }: { clientId: string | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["admin", "settings", clientId],
    queryFn: () => api.clientSettings(clientId!),
    enabled: clientId !== null,
  });
  const [draft, setDraft] = useState<ClientSettings | null>(null);
  const [json, setJson] = useState<{ value: unknown; error: string | null } | null>(null);
  const [tab, setTab] = useState("form");
  const reset = () => {
    setDraft(null);
    setJson(null);
    setTab("form");
  };
  const save = useMutation({
    mutationFn: (settings: ClientSettings) => api.saveClientSettings(clientId!, settings),
    onSuccess: (saved) => {
      toast.success(`Saved as settings version ${saved.version}.`);
      setDraft(null);
      setJson(null);
      void queryClient.invalidateQueries({ queryKey: ["admin", "settings", clientId] });
      void queryClient.invalidateQueries({ queryKey: ["admin", "clients"] });
    },
  });
  const data = query.data;
  const current = draft ?? data?.settings ?? null;
  const dirty = draft !== null || json !== null;
  return (
    <Sheet
      open={clientId !== null}
      onOpenChange={(open) => {
        if (!open) {
          reset();
          save.reset();
          onClose();
        }
      }}
    >
      <SheetContent
        className="flex w-full flex-col gap-0 p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-3xl"
        data-testid="settings-editor"
      >
        <SheetHeader className="border-b px-6 py-4">
          <SheetTitle className="flex flex-wrap items-center gap-2">
            {data ? `${data.settings.name} settings` : "Settings"}
            {data && <ToneBadge tone="neutral">version {data.version}</ToneBadge>}
          </SheetTitle>
          <SheetDescription>
            {data
              ? `In effect since ${new Date(data.effective_from).toLocaleString("en-GB")}. Each save is a new version; running cases keep the version they started on.`
              : "Loading…"}
          </SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
          {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
          {!current && !query.isError && <Skeleton className="h-96 w-full" />}
          {current && data && (
            <Tabs value={tab} onValueChange={setTab}>
              <TabsList>
                <TabsTrigger value="form">Settings</TabsTrigger>
                <TabsTrigger value="contacts" data-testid="tab-contacts">
                  Contacts
                </TabsTrigger>
                <TabsTrigger value="wording" data-testid="tab-wording">
                  Email wording
                </TabsTrigger>
                <TabsTrigger value="json">All settings (JSON)</TabsTrigger>
              </TabsList>
              <TabsContent value="form" className="pt-4">
                <SettingsForm
                  clientId={clientId!}
                  current={current}
                  version={data.version}
                  dirty={dirty}
                  onChange={setDraft}
                />
              </TabsContent>
              <TabsContent value="contacts" className="pt-4">
                <ContactsPanel clientId={clientId!} />
              </TabsContent>
              <TabsContent value="wording" className="pt-4">
                <TemplatesPanel clientId={clientId!} />
              </TabsContent>
              <TabsContent value="json" className="pt-4">
                <JsonEditor
                  key={data.version}
                  initial={current}
                  testId="settings-json"
                  onChange={(value, error) => setJson({ value, error })}
                />
              </TabsContent>
            </Tabs>
          )}
        </div>
        <div
          className={`flex flex-wrap items-center gap-2 border-t bg-card px-6 py-3 ${
            tab === "contacts" || tab === "wording" ? "hidden" : ""
          }`}
        >
          <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
          <div className="ml-auto flex gap-2">
            {dirty && (
              <Button
                variant="ghost"
                onClick={() => {
                  reset();
                  save.reset();
                }}
              >
                Discard changes
              </Button>
            )}
            <Button
              data-testid="settings-save"
              disabled={
                !current ||
                !dirty ||
                save.isPending ||
                (tab === "json" && (json?.error ?? null) !== null)
              }
              onClick={() =>
                current &&
                save.mutate(tab === "json" && json ? (json.value as ClientSettings) : current)
              }
            >
              Save as a new version
            </Button>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}

export function ClientsView({ canManage = true }: { canManage?: boolean }) {
  const query = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const [selected, setSelected] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const items = query.data?.items ?? [];
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Clients"
        description="Each client's automation switch, thresholds, timers, sign-off and approval rules."
        actions={
          canManage && (
            <Button data-testid="add-client" onClick={() => setAdding(true)}>
              <Plus /> Add client
            </Button>
          )
        }
      />
      {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
      {query.isPending && <Skeleton className="h-40 w-full" />}
      {query.data && (
        <div className="rounded-xl border bg-card">
          <Table data-testid="clients-table">
            <TableHeader>
              <TableRow>
                <TableHead>Client</TableHead>
                <TableHead>Country</TableHead>
                <TableHead>
                  <span className="inline-flex items-center gap-1.5">
                    Automatic approval
                    <InfoHint label="Automatic approval">
                      {SETTING_HELP.auto_approval_allowed}
                    </InfoHint>
                  </span>
                </TableHead>
                <TableHead>
                  <span className="inline-flex items-center gap-1.5">
                    Automation
                    <InfoHint label="Automation">{SETTING_HELP.automation_enabled}</InfoHint>
                  </span>
                </TableHead>
                <TableHead>Settings</TableHead>
                <TableHead className="w-40" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.length === 0 && (
                <TableRow>
                  <TableCell
                    colSpan={6}
                    className="py-10 text-center text-sm text-muted-foreground"
                  >
                    No clients yet. Add your first client to start.
                  </TableCell>
                </TableRow>
              )}
              {items.map((c) => (
                <TableRow key={c.client_id}>
                  <TableCell>
                    <div className="flex items-center gap-3">
                      <span className="flex size-8 items-center justify-center rounded-lg bg-brand-tint text-primary">
                        <Building2 className="size-4" />
                      </span>
                      <div className="leading-tight">
                        <p className="font-medium">{c.name}</p>
                        <p className="font-mono text-xs text-muted-foreground">{c.client_id}</p>
                      </div>
                    </div>
                  </TableCell>
                  <TableCell>{COUNTRY_LABEL[c.country] ?? c.country}</TableCell>
                  <TableCell>
                    <ToneBadge tone={c.auto_approval ? "success" : "neutral"}>
                      {c.auto_approval ? "Allowed" : "Never"}
                    </ToneBadge>
                  </TableCell>
                  <TableCell>
                    <AutomationSwitch client={c} />
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    v{c.settings_version} · {new Date(c.updated_at).toLocaleDateString("en-GB")}
                  </TableCell>
                  <TableCell>
                    <div className="flex items-center justify-end gap-1">
                      <Button
                        size="sm"
                        variant="outline"
                        data-testid={`edit-client-${c.client_id}`}
                        onClick={() => setSelected(c.client_id)}
                      >
                        <Settings2 /> Settings
                      </Button>
                      {canManage && <RemoveClient client={c} />}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {canManage && <AddClientDialog open={adding} onOpenChange={setAdding} />}
      <SettingsSheet clientId={selected} onClose={() => setSelected(null)} />
    </section>
  );
}
