// The client settings sheet's set-up sections (SPEC-31 build 2; imported only by
// the client-side clients view): where hand-offs go (with a
// *Send test* per destination), the client's contacts (who may send a roster), and the wording of
// each candidate email, default or custom, with a preview filled from a synthetic candidate.
import type {
  ClientContact,
  ClientContactKind,
  ClientSettings,
  EmailPurpose,
  EmailTemplateView,
  HandoffDestination,
  SheetBackend,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Plus, Send, Trash2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";

import { FieldProblems } from "@/components/admin/json-editor";
import { InfoHint } from "@/components/common/info-hint";
import { ToneBadge } from "@/components/state-badge";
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
import { Textarea } from "@/components/ui/textarea";
import { problemsOf } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { PURPOSE_LABEL } from "@/lib/approvals";

import { McpActionsEditor } from "./mcp-actions";

function Block({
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

function Hint({ htmlFor, label, help }: { htmlFor?: string; label: string; help: string }) {
  return (
    <div className="flex items-center gap-1.5">
      <Label htmlFor={htmlFor}>{label}</Label>
      <InfoHint label={label}>{help}</InfoHint>
    </div>
  );
}

// ------------------------------------------------------------------------------------ hand-off

const DESTINATIONS: { value: HandoffDestination; label: string; help: string }[] = [
  {
    value: "email",
    label: "Email",
    help: "A hand-off email with the candidate's summary goes to the hand-off address (or the HR contact).",
  },
  {
    value: "slack",
    label: "Slack",
    help: "A short message in the client's Slack channel. Names only; no identity numbers or pay data.",
  },
  {
    value: "sheet",
    label: "Google Sheet",
    help: "One row per ready candidate, appended to the client's spreadsheet. Every cell is written as text.",
  },
];

function SendTest({
  clientId,
  destination,
  dirty,
}: {
  clientId: string;
  destination: HandoffDestination;
  dirty: boolean;
}) {
  const test = useMutation({
    mutationFn: () => api.handoffTest(clientId, destination),
    onSuccess: (result) =>
      result.ok
        ? toast.success(`Test sent to ${destination}. ${result.detail ?? ""}`.trim())
        : toast.error(`The test did not go through: ${result.detail || "no detail"}`, {
            duration: 10_000,
          }),
    onError: (error) => toast.error(problemText(error)),
  });
  return (
    <Button
      size="sm"
      variant="outline"
      type="button"
      data-testid={`handoff-test-${destination}`}
      disabled={test.isPending || dirty}
      title={dirty ? "Save the settings first: the test uses the saved version." : undefined}
      onClick={() => test.mutate()}
    >
      <Send /> {test.isPending ? "Sending…" : "Send test"}
    </Button>
  );
}

export function HandoffSection({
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
  const chosen = new Set(current.handoff_destinations);
  const toggle = (value: HandoffDestination, on: boolean) => {
    const next = DESTINATIONS.map((d) => d.value).filter((d) => (d === value ? on : chosen.has(d)));
    const patch: Partial<ClientSettings> = { handoff_destinations: next };
    if (value === "sheet" && on && !current.sheet) {
      patch.sheet = { backend: "google_sheets", spreadsheet: "", worksheet: "Joiners" };
    }
    onChange({ ...current, ...patch });
  };
  const sheet = current.sheet ?? null;
  return (
    <Block
      title="Hand-off"
      description="Where a ready candidate's summary goes. Save, then use Send test to check each destination with a synthetic message."
    >
      <div className="flex flex-col divide-y rounded-lg border">
        {DESTINATIONS.map((d) => (
          <div key={d.value} className="flex flex-wrap items-center gap-3 px-3 py-2.5">
            <Switch
              aria-label={`Hand off by ${d.label}`}
              data-testid={`handoff-${d.value}`}
              checked={chosen.has(d.value)}
              onCheckedChange={(on) => toggle(d.value, on)}
            />
            <Hint label={d.label} help={d.help} />
            {chosen.has(d.value) && (
              <div className="ml-auto">
                <SendTest clientId={clientId} destination={d.value} dirty={dirty} />
              </div>
            )}
          </div>
        ))}
      </div>
      {chosen.size === 0 &&
        !(current.mcp_actions ?? []).some((a) => (a.trigger ?? "ready") === "ready") && (
          <p className="text-xs text-amber-700 dark:text-amber-400">
            No destination and no action on Ready: add one, or the settings cannot be saved.
          </p>
        )}
      <McpActionsEditor clientId={clientId} current={current} onChange={onChange} />
      <div className="grid gap-4 sm:grid-cols-2">
        {chosen.has("email") && (
          <div className="grid gap-1.5">
            <Hint
              htmlFor="handoff-email"
              label="Hand-off email"
              help="Where hand-off emails go. Leave empty to use the HR contact from Client sign-off."
            />
            <Input
              id="handoff-email"
              type="email"
              data-testid="handoff-email-input"
              placeholder={current.signoff.hr_contact ?? "onboarding@client.example"}
              defaultValue={current.handoff_email ?? ""}
              key={`${version}-handoff-email`}
              onChange={(e) =>
                onChange({ ...current, handoff_email: e.target.value.trim() || null })
              }
            />
          </div>
        )}
        {chosen.has("slack") && (
          <div className="grid gap-1.5">
            <Hint
              htmlFor="handoff-slack"
              label="Slack channel"
              help="The channel ID or name, for example #lumio-onboarding. The Slack app must be in the channel."
            />
            <Input
              id="handoff-slack"
              data-testid="handoff-slack-input"
              placeholder="#client-onboarding"
              defaultValue={current.slack_channel ?? ""}
              key={`${version}-slack`}
              onChange={(e) =>
                onChange({ ...current, slack_channel: e.target.value.trim() || null })
              }
            />
          </div>
        )}
      </div>
      {chosen.has("sheet") && sheet && (
        <div className="grid gap-4 sm:grid-cols-3">
          <div className="grid gap-1.5">
            <Hint
              label="Sheet backend"
              help="Google Sheets in production; an XLSX file only for tests on a laptop."
            />
            <Select
              value={sheet.backend}
              onValueChange={(v) =>
                onChange({ ...current, sheet: { ...sheet, backend: v as SheetBackend } })
              }
            >
              <SelectTrigger className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="google_sheets">Google Sheets</SelectItem>
                <SelectItem value="xlsx">XLSX file (tests)</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-1.5">
            <Hint
              htmlFor="handoff-sheet-id"
              label="Spreadsheet"
              help="The Google spreadsheet ID: the long part of its address between /d/ and /edit. Share the sheet with the service account."
            />
            <Input
              id="handoff-sheet-id"
              data-testid="handoff-sheet-input"
              className="font-mono text-xs"
              defaultValue={sheet.spreadsheet}
              key={`${version}-sheet`}
              onChange={(e) =>
                onChange({ ...current, sheet: { ...sheet, spreadsheet: e.target.value.trim() } })
              }
            />
          </div>
          <div className="grid gap-1.5">
            <Hint
              htmlFor="handoff-worksheet"
              label="Worksheet"
              help="The tab rows are appended to."
            />
            <Input
              id="handoff-worksheet"
              defaultValue={sheet.worksheet ?? "Joiners"}
              key={`${version}-worksheet`}
              onChange={(e) =>
                onChange({ ...current, sheet: { ...sheet, worksheet: e.target.value.trim() } })
              }
            />
          </div>
        </div>
      )}
    </Block>
  );
}

// ------------------------------------------------------------------------------------ contacts

const KIND_LABEL: Record<ClientContactKind, string> = {
  hiring_manager: "Hiring manager",
  hr: "HR",
  delivery_manager: "Delivery manager",
};

export function ContactsPanel({ clientId }: { clientId: string }) {
  const queryClient = useQueryClient();
  const key = ["admin", "contacts", clientId];
  const query = useQuery({ queryKey: key, queryFn: () => api.clientContacts(clientId) });
  const blank: ClientContact = { email: "", name: "", kind: "hr", created_at: null };
  const [form, setForm] = useState<ClientContact>(blank);
  const [editing, setEditing] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (contact: ClientContact) => api.saveClientContact(clientId, contact),
    onSuccess: (list) => {
      queryClient.setQueryData(key, list);
      toast.success(editing ? "Contact updated." : "Contact added.");
      setForm(blank);
      setEditing(null);
    },
  });
  const remove = useMutation({
    mutationFn: (email: string) => api.removeClientContact(clientId, email),
    onSuccess: (list) => {
      queryClient.setQueryData(key, list);
      toast.success("Contact removed.");
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const ready = form.name.trim() && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(form.email);
  return (
    <div className="flex flex-col gap-4" data-testid="contacts-panel">
      <Block
        title="Client contacts"
        description="The people at the client. A contact may send a roster: a spreadsheet from anyone else goes to triage."
      >
        {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
        {query.isPending && <Skeleton className="h-24 w-full" />}
        {query.data && (
          <div className="overflow-x-auto rounded-lg border">
            <Table data-testid="contacts-table">
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Email</TableHead>
                  <TableHead>Kind</TableHead>
                  <TableHead className="w-24" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {query.data.items.length === 0 && (
                  <TableRow>
                    <TableCell
                      colSpan={4}
                      className="py-6 text-center text-sm text-muted-foreground"
                    >
                      No contacts yet. Add the people who send rosters and receive hand-offs.
                    </TableCell>
                  </TableRow>
                )}
                {query.data.items.map((c) => (
                  <TableRow key={c.email}>
                    <TableCell className="font-medium">{c.name}</TableCell>
                    <TableCell className="font-mono text-xs">{c.email}</TableCell>
                    <TableCell>
                      <ToneBadge tone="neutral">{KIND_LABEL[c.kind]}</ToneBadge>
                    </TableCell>
                    <TableCell>
                      <div className="flex justify-end gap-1">
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          aria-label={`Edit ${c.name}`}
                          onClick={() => {
                            setEditing(c.email);
                            setForm({ ...c });
                          }}
                        >
                          <Pencil />
                        </Button>
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          aria-label={`Remove ${c.name}`}
                          data-testid={`remove-contact-${c.email}`}
                          className="text-muted-foreground hover:text-destructive"
                          disabled={remove.isPending}
                          onClick={() => remove.mutate(c.email)}
                        >
                          <Trash2 />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </Block>
      <Block title={editing ? `Edit ${editing}` : "Add a contact"}>
        <form
          className="grid gap-3 sm:grid-cols-[1fr_1fr_12rem_auto] sm:items-end"
          onSubmit={(event) => {
            event.preventDefault();
            if (ready) save.mutate({ ...form, name: form.name.trim(), email: form.email.trim() });
          }}
        >
          <div className="grid gap-1.5">
            <Label htmlFor="contact-name">Name</Label>
            <Input
              id="contact-name"
              data-testid="contact-name"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="contact-email">Email</Label>
            <Input
              id="contact-email"
              type="email"
              data-testid="contact-email"
              disabled={editing !== null}
              value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value.trim() })}
            />
          </div>
          <div className="grid gap-1.5">
            <Label>Kind</Label>
            <Select
              value={form.kind}
              onValueChange={(v) => setForm({ ...form, kind: v as ClientContactKind })}
            >
              <SelectTrigger className="w-full" data-testid="contact-kind">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(Object.keys(KIND_LABEL) as ClientContactKind[]).map((k) => (
                  <SelectItem key={k} value={k}>
                    {KIND_LABEL[k]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex gap-2">
            {editing && (
              <Button
                type="button"
                variant="ghost"
                onClick={() => {
                  setEditing(null);
                  setForm(blank);
                }}
              >
                Cancel
              </Button>
            )}
            <Button type="submit" data-testid="contact-save" disabled={!ready || save.isPending}>
              <Plus /> {editing ? "Save" : "Add"}
            </Button>
          </div>
        </form>
        <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
      </Block>
    </div>
  );
}

// ------------------------------------------------------------------------------- email wording

/** A synthetic candidate for the preview (rule 13: watermarked, never a real person). */
const SAMPLE: Record<string, string> = {
  candidate_first_name: "Amaya",
  candidate_name: "Amaya Perera (SPECIMEN – SYNTHETIC)",
  role: "Software Engineer",
  start_date: "Monday 1 March 2027",
  case_id: "TB-2027-0001",
  missing_items:
    "- Police clearance (issued in the last 6 months)\n- Degree certificate or provisional letter",
  accepted_formats: "PDF, JPG or PNG",
  coordinator_name: "Your coordinator",
  client_name: "the client",
  signoff_link: "https://example.test/signoff/specimen",
  signoff_expires: "in 72 hours",
};

function render(text: string): string {
  return text.replace(/\{([a-z_]+)\}/g, (whole, name: string) => SAMPLE[name] ?? whole);
}

interface Draft {
  custom: boolean;
  subject: string;
  body: string;
}

function TemplateCard({
  item,
  draft,
  placeholders,
  onChange,
}: {
  item: EmailTemplateView;
  draft: Draft;
  placeholders: string[];
  onChange: (d: Draft) => void;
}) {
  const subject = draft.custom ? draft.subject : item.default_subject;
  const body = draft.custom ? draft.body : item.default_body;
  return (
    <Block title={PURPOSE_LABEL[item.purpose]}>
      <div className="flex flex-wrap items-center gap-2">
        <Select
          value={draft.custom ? "custom" : "default"}
          onValueChange={(v) =>
            onChange(
              v === "custom"
                ? {
                    custom: true,
                    subject: draft.subject || item.default_subject,
                    body: draft.body || item.default_body,
                  }
                : { ...draft, custom: false },
            )
          }
        >
          <SelectTrigger className="w-48" data-testid={`template-mode-${item.purpose}`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="default">Use the default</SelectItem>
            <SelectItem value="custom">Custom</SelectItem>
          </SelectContent>
        </Select>
        {item.custom && <ToneBadge tone="info">custom wording saved</ToneBadge>}
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="flex flex-col gap-2">
          <Label htmlFor={`subject-${item.purpose}`}>Subject</Label>
          <Input
            id={`subject-${item.purpose}`}
            data-testid={`template-subject-${item.purpose}`}
            disabled={!draft.custom}
            value={subject}
            onChange={(e) => onChange({ ...draft, subject: e.target.value })}
          />
          <Label htmlFor={`body-${item.purpose}`}>Body</Label>
          <Textarea
            id={`body-${item.purpose}`}
            data-testid={`template-body-${item.purpose}`}
            disabled={!draft.custom}
            className="min-h-48 font-mono text-xs"
            value={body}
            onChange={(e) => onChange({ ...draft, body: e.target.value })}
          />
          {draft.custom && (
            <div className="flex flex-wrap gap-1">
              {placeholders.map((p) => (
                <button
                  key={p}
                  type="button"
                  className="rounded border bg-muted px-1.5 py-0.5 font-mono text-[11px] hover:bg-accent"
                  title="Add to the end of the body"
                  onClick={() => onChange({ ...draft, body: `${draft.body}{${p}}` })}
                >
                  {`{${p}}`}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="flex flex-col gap-2">
          <Label>Preview (synthetic candidate)</Label>
          <div
            className="min-h-48 rounded-lg border bg-muted/40 p-3 text-sm"
            data-testid={`template-preview-${item.purpose}`}
          >
            <p className="mb-2 font-medium">{render(subject)}</p>
            <p className="whitespace-pre-wrap text-muted-foreground">{render(body)}</p>
          </div>
        </div>
      </div>
    </Block>
  );
}

export function TemplatesPanel({ clientId }: { clientId: string }) {
  const queryClient = useQueryClient();
  const key = ["admin", "templates", clientId];
  const query = useQuery({ queryKey: key, queryFn: () => api.clientTemplates(clientId) });
  const [drafts, setDrafts] = useState<Partial<Record<EmailPurpose, Draft>>>({});
  const save = useMutation({
    mutationFn: () => {
      const items = (query.data?.items ?? []).map((item) => {
        const d = drafts[item.purpose];
        const custom = d ? d.custom : item.custom;
        return {
          purpose: item.purpose,
          custom,
          subject: custom ? (d?.subject ?? item.subject) : null,
          body: custom ? (d?.body ?? item.body) : null,
        };
      });
      return api.saveClientTemplates(clientId, { items });
    },
    onSuccess: (result) => {
      queryClient.setQueryData(key, result);
      setDrafts({});
      toast.success("Email wording saved. The next drafted email uses it.");
    },
  });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-96 w-full" />;
  const data = query.data;
  const dirty = Object.keys(drafts).length > 0;
  return (
    <div className="flex flex-col gap-4" data-testid="templates-panel">
      <p className="text-xs text-muted-foreground">
        Emails use the built-in wording in the client&apos;s <strong>{data.tone}</strong> tone
        unless you write your own. A document request must keep {"{missing_items}"}.
      </p>
      {data.items.map((item) => (
        <TemplateCard
          key={item.purpose}
          item={item}
          placeholders={data.placeholders}
          draft={
            drafts[item.purpose] ?? { custom: item.custom, subject: item.subject, body: item.body }
          }
          onChange={(d) => setDrafts((now) => ({ ...now, [item.purpose]: d }))}
        />
      ))}
      <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
      <div className="flex justify-end gap-2">
        {dirty && (
          <Button variant="ghost" onClick={() => setDrafts({})}>
            Discard changes
          </Button>
        )}
        <Button
          data-testid="templates-save"
          disabled={!dirty || save.isPending}
          onClick={() => save.mutate()}
        >
          {save.isPending ? "Saving…" : "Save wording"}
        </Button>
      </div>
    </div>
  );
}
