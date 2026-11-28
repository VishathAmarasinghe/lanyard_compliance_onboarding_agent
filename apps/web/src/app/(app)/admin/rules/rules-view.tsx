"use client";

// Rules per client and contract type (SPEC-20 commit 4, R20-1; architecture section 19). Every
// save is a new rule set version with an effective date; a case keeps the version it started
// under. A client layer adds requirements to the country and agency layers, never removes them.
import type { ContractType, Requirement, RuleSet } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { FieldProblems, JsonEditor } from "@/components/admin/json-editor";
import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { problemsOf } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";

const CONTRACT_TYPES: { value: ContractType | "all"; label: string }[] = [
  { value: "all", label: "Every contract type" },
  { value: "contractor", label: "Contractor" },
  { value: "fixed_term", label: "Fixed term" },
  { value: "permanent", label: "Permanent" },
];

/** A requirement applies to a contract type when it lists it, or lists none (all types). */
function appliesTo(req: Requirement, type: ContractType | "all"): boolean {
  const types = req.contract_types ?? [];
  return type === "all" || types.length === 0 || types.includes(type);
}

function RequirementTable({ requirements }: { requirements: Requirement[] }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Item</TableHead>
          <TableHead>Document</TableHead>
          <TableHead>Contract types</TableHead>
          <TableHead>Conditions</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {requirements.map((r) => {
          const c = r.conditions;
          const conditions = [
            c?.max_age_days ? `under ${c.max_age_days} days old` : null,
            c?.accepted_types?.length ? `accepts ${c.accepted_types.join(", ")}` : null,
            c?.pending_allowed_until_day
              ? `may arrive by day ${c.pending_allowed_until_day}`
              : null,
            r.required_checks?.length ? `checks: ${r.required_checks.join(", ")}` : null,
            r.coordinator_verification ? "coordinator verifies" : null,
          ].filter(Boolean);
          return (
            <TableRow key={r.requirement_id}>
              <TableCell>
                <span className="block">{r.title}</span>
                <span className="font-mono text-xs text-muted-foreground">{r.requirement_id}</span>
              </TableCell>
              <TableCell className="text-xs">{r.document_type.replaceAll("_", " ")}</TableCell>
              <TableCell className="text-xs">
                {r.contract_types?.length ? r.contract_types.join(", ") : "all"}
              </TableCell>
              <TableCell className="text-xs">{conditions.join("; ") || "—"}</TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

function ClientRules({ clientId }: { clientId: string }) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["admin", "rules", clientId],
    queryFn: () => api.clientRules(clientId),
  });
  const [type, setType] = useState<ContractType | "all">("all");
  const [editing, setEditing] = useState(false);
  const [effective, setEffective] = useState(new Date().toISOString().slice(0, 10));
  const [json, setJson] = useState<{ value: unknown; error: string | null } | null>(null);
  const sets = useMemo(() => query.data?.rule_sets ?? [], [query.data]);
  const clientSets = sets.filter((s) => s.layer === "client").sort((a, b) => b.version - a.version);
  const latest: RuleSet | undefined = clientSets[0];
  const inherited = sets.filter((s) => s.layer !== "client");
  const save = useMutation({
    mutationFn: () =>
      api.saveClientRules(clientId, {
        effective_date: effective,
        requirements: (json?.value ?? latest?.requirements ?? []) as Requirement[],
        contract_type: type === "all" ? null : type,
      }),
    onSuccess: (result) => {
      const top = result.rule_sets
        .filter((s) => s.layer === "client")
        .sort((a, b) => b.version - a.version)[0];
      toast.success(`Saved as rule set version ${top?.version ?? "?"}; running cases keep theirs.`);
      setEditing(false);
      setJson(null);
      void queryClient.invalidateQueries({ queryKey: ["admin", "rules", clientId] });
    },
  });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-64 w-full" />;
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
            New version
          </Button>
        )}
      </div>

      {editing && (
        <Card data-testid="rules-editor">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm">New client rule set version</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <Label htmlFor="rules-effective">Effective from</Label>
              <Input
                id="rules-effective"
                type="date"
                className="w-48"
                value={effective}
                onChange={(e) => setEffective(e.target.value)}
              />
            </div>
            <p className="text-xs text-muted-foreground">
              The requirements of the client layer, as a list. Use <code>contract_types</code> on a
              requirement to limit it to some contract types; an empty list means all.
            </p>
            <JsonEditor
              initial={latest?.requirements ?? []}
              testId="rules-json"
              onChange={(value, error) => setJson({ value, error })}
            />
            <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
            <div className="flex gap-2">
              <Button
                data-testid="rules-save"
                disabled={save.isPending || (json?.error ?? null) !== null || !effective}
                onClick={() => save.mutate()}
              >
                Save version
              </Button>
              <Button
                variant="ghost"
                onClick={() => {
                  setEditing(false);
                  setJson(null);
                  save.reset();
                }}
              >
                Cancel
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
            Client layer
            {latest ? (
              <>
                <ToneBadge tone="neutral">version {latest.version}</ToneBadge>
                <span className="text-xs font-normal text-muted-foreground">
                  effective {latest.effective_date}
                </span>
              </>
            ) : (
              <span className="text-xs font-normal text-muted-foreground">no client rules yet</span>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {latest && (
            <RequirementTable
              requirements={latest.requirements.filter((r) => appliesTo(r, type))}
            />
          )}
        </CardContent>
      </Card>

      {inherited.map((s) => (
        <Card key={`${s.layer}-${s.country ?? ""}-${s.version}`}>
          <CardHeader className="pb-2">
            <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
              {s.layer === "country" ? `Country layer (${s.country})` : "Agency layer"}
              <ToneBadge tone="neutral">version {s.version}</ToneBadge>
              <span className="text-xs font-normal text-muted-foreground">
                inherited · effective {s.effective_date}
              </span>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <RequirementTable requirements={s.requirements.filter((r) => appliesTo(r, type))} />
          </CardContent>
        </Card>
      ))}

      {clientSets.length > 1 && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm">Earlier client versions</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="text-sm" data-testid="rules-history">
              {clientSets.slice(1).map((s) => (
                <li key={s.version}>
                  Version {s.version}, effective {s.effective_date}: {s.requirements.length}{" "}
                  requirements
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

export function RulesView() {
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const [clientId, setClientId] = useState<string>("");
  const chosen = clientId || clients.data?.items[0]?.client_id || "";
  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Rules</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Required items per client and contract type, versioned with an effective date.
        </p>
      </div>
      {clients.isError && <p className="text-sm text-destructive">{problemText(clients.error)}</p>}
      {clients.data && (
        <div className="flex flex-col gap-1">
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
    </section>
  );
}
