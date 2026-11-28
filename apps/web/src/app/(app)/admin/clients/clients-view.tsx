"use client";

// Clients (SPEC-20 commit 4, R20-1; architecture sections 19 and 21). The automation switch is
// the client's kill switch: off sends its next case to Needs review. Thresholds, timers and
// approval rules are edited here; every save is validated against the contracts and stored as a
// new settings version with its effective time (running cases keep the version they started on).
import type {
  ActionType,
  ApprovalMode,
  ClientInfo,
  ClientSettings,
  EmailPurpose,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { FieldProblems, JsonEditor } from "@/components/admin/json-editor";
import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { NUMERIC_SETTINGS, problemsOf, withNumber } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { ACTION_LABEL, PURPOSE_LABEL } from "@/lib/approvals";

const ACTIONS = Object.keys(ACTION_LABEL) as ActionType[];
const PURPOSES = Object.keys(PURPOSE_LABEL) as EmailPurpose[];
const ANY = "__any";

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
          <div className="flex flex-col gap-1">
            <Label htmlFor="automation-note">Why (kept in the audit log)</Label>
            <Input
              id="automation-note"
              data-testid="automation-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
          <DialogFooter>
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
                  <SelectTrigger className="w-56">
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
                  <SelectTrigger className="w-52">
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
                  <SelectTrigger className="w-44">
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
      <p className="text-xs text-muted-foreground">
        With no rule, emails need approval and other actions run on their own. A purpose rule wins
        over the action&apos;s rule.
      </p>
    </div>
  );
}

function SettingsEditor({ clientId }: { clientId: string }) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["admin", "settings", clientId],
    queryFn: () => api.clientSettings(clientId),
  });
  const [draft, setDraft] = useState<ClientSettings | null>(null);
  const [json, setJson] = useState<{ value: unknown; error: string | null } | null>(null);
  const [tab, setTab] = useState("form");
  const save = useMutation({
    mutationFn: (settings: ClientSettings) => api.saveClientSettings(clientId, settings),
    onSuccess: (saved) => {
      toast.success(`Saved as settings version ${saved.version}.`);
      setDraft(null);
      setJson(null);
      void queryClient.invalidateQueries({ queryKey: ["admin", "settings", clientId] });
      void queryClient.invalidateQueries({ queryKey: ["admin", "clients"] });
    },
  });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-64 w-full" />;
  const current = draft ?? query.data.settings;
  const dirty = draft !== null || json !== null;
  return (
    <Card data-testid="settings-editor">
      <CardHeader className="pb-2">
        <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
          {query.data.settings.name} settings
          <ToneBadge tone="neutral">version {query.data.version}</ToneBadge>
          <span className="text-xs font-normal text-muted-foreground">
            in effect since {new Date(query.data.effective_from).toLocaleString("en-GB")}
          </span>
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="form">Thresholds, timers and approvals</TabsTrigger>
            <TabsTrigger value="json">All settings (JSON)</TabsTrigger>
          </TabsList>
          <TabsContent value="form" className="flex flex-col gap-4 pt-3">
            <div className="grid gap-3 sm:grid-cols-2">
              {NUMERIC_SETTINGS.map((s) => (
                <div key={s.key} className="flex flex-col gap-1">
                  <Label htmlFor={`setting-${s.key}`}>{s.label}</Label>
                  <Input
                    id={`setting-${s.key}`}
                    data-testid={`setting-${s.key}`}
                    type="number"
                    step={s.step}
                    min={s.min}
                    max={s.max}
                    defaultValue={String(current[s.key] ?? "")}
                    key={`${query.data.version}-${s.key}`}
                    onChange={(e) => setDraft(withNumber(current, s.key, e.target.value))}
                  />
                </div>
              ))}
            </div>
            <div>
              <h3 className="mb-2 text-sm font-medium">Approval rules</h3>
              <ApprovalRules settings={current} onChange={setDraft} />
            </div>
          </TabsContent>
          <TabsContent value="json" className="pt-3">
            <JsonEditor
              key={query.data.version}
              initial={current}
              testId="settings-json"
              onChange={(value, error) => setJson({ value, error })}
            />
          </TabsContent>
        </Tabs>
        <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
        <div className="flex gap-2">
          <Button
            data-testid="settings-save"
            disabled={
              !dirty || save.isPending || (tab === "json" && (json?.error ?? null) !== null)
            }
            onClick={() =>
              save.mutate(tab === "json" && json ? (json.value as ClientSettings) : current)
            }
          >
            Save as a new version
          </Button>
          {dirty && (
            <Button
              variant="ghost"
              onClick={() => {
                setDraft(null);
                setJson(null);
                save.reset();
              }}
            >
              Discard changes
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

export function ClientsView() {
  const query = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Clients</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          The automation switch, thresholds, timers and approval rules of each client.
        </p>
      </div>
      {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
      {query.isPending && <Skeleton className="h-40 w-full" />}
      {query.data && (
        <div className="rounded-lg border">
          <Table data-testid="clients-table">
            <TableHeader>
              <TableRow>
                <TableHead>Client</TableHead>
                <TableHead>Country</TableHead>
                <TableHead>Automatic approval</TableHead>
                <TableHead>Automation</TableHead>
                <TableHead>Settings</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data.items.map((c) => (
                <TableRow
                  key={c.client_id}
                  data-state={selected === c.client_id ? "selected" : undefined}
                >
                  <TableCell className="font-medium">{c.name}</TableCell>
                  <TableCell>{c.country}</TableCell>
                  <TableCell>{c.auto_approval ? "Allowed" : "Never"}</TableCell>
                  <TableCell>
                    <AutomationSwitch client={c} />
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    v{c.settings_version} · {new Date(c.updated_at).toLocaleDateString("en-GB")}
                  </TableCell>
                  <TableCell>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid={`edit-client-${c.client_id}`}
                      onClick={() => setSelected(c.client_id)}
                    >
                      Edit settings
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {selected && <SettingsEditor key={selected} clientId={selected} />}
    </section>
  );
}
