"use client";

// People (SPEC-31 build 3): the candidates and placements the agency holds before documents
// arrive. A table with search and filters, *Add person* (a candidate with a first placement; the
// identity number is encrypted and hashed by the workflow, never here), and *Import CSV* (the
// same columns as a roster; it runs through the roster importer and lands on the Batches page).
// Adding a placement opens no case: the case starts when the candidate's documents arrive.
import type {
  ContractType,
  IdentityKind,
  PersonCreate,
  PlacementStatus,
  UserRole,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Plus, Search, UserRound } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useDeferredValue, useRef, useState } from "react";
import { toast } from "sonner";

import { FieldProblems } from "@/components/admin/json-editor";
import { PageHeader } from "@/components/common/page-header";
import { StateBadge, ToneBadge } from "@/components/state-badge";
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

const ALL = "__all";

export const PLACEMENT_STATUS_LABEL: Record<PlacementStatus, string> = {
  active: "Active",
  ready: "Ready",
  started: "Started",
  completed: "Ended",
  withdrawn: "Withdrawn",
};

export const CONTRACT_LABEL: Record<ContractType, string> = {
  contractor: "Contractor",
  fixed_term: "Fixed term",
  permanent: "Permanent",
};

export interface ClientChoice {
  client_id: string;
  name: string;
}

/** The clients this user may add people to: every client for leads, their own for coordinators. */
export function useClientChoices(role: UserRole, clientIds: string[]): ClientChoice[] {
  const lead = role === "admin" || role === "compliance_lead";
  const clients = useQuery({
    queryKey: ["admin", "clients"],
    queryFn: () => api.clients(),
    enabled: lead,
  });
  if (lead)
    return (clients.data?.items ?? []).map((c) => ({ client_id: c.client_id, name: c.name }));
  return clientIds.map((id) => ({ client_id: id, name: id }));
}

function AddPersonDialog({
  open,
  onOpenChange,
  clients,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  clients: ClientChoice[];
}) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const blank: PersonCreate = {
    full_name: "",
    email: null,
    phone: null,
    identity_kind: null,
    identity_number: null,
    placement: {
      client_id: clients[0]?.client_id ?? "",
      role: "",
      contract_type: "contractor",
      start_date: "",
      end_date: null,
    },
  };
  const [form, setForm] = useState<PersonCreate>(blank);
  const placement = form.placement;
  const setPlacement = (patch: Partial<PersonCreate["placement"]>) =>
    setForm((f) => ({ ...f, placement: { ...f.placement, ...patch } }));
  const create = useMutation({
    mutationFn: (body: PersonCreate) => api.createPerson(body),
    onSuccess: (person) => {
      toast.success(
        `${person.full_name} added with a placement. A case starts when documents arrive.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["people"] });
      setForm(blank);
      onOpenChange(false);
      router.push(`/people/${person.person_id}`);
    },
  });
  const clientId = placement.client_id || clients[0]?.client_id || "";
  const ready =
    form.full_name.trim() &&
    clientId &&
    placement.role.trim() &&
    placement.start_date &&
    (!form.identity_kind || (form.identity_number ?? "").trim());
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Add a person</DialogTitle>
          <DialogDescription>
            A candidate and their first placement. The same identity number links a returning person
            to their earlier placement. No case is opened until their documents arrive.
          </DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (!ready) return;
            create.mutate({
              ...form,
              full_name: form.full_name.trim(),
              identity_number: form.identity_kind ? (form.identity_number ?? "").trim() : null,
              placement: { ...placement, client_id: clientId, role: placement.role.trim() },
            });
          }}
        >
          <div className="grid gap-4 sm:grid-cols-3">
            <div className="grid gap-1.5 sm:col-span-1">
              <Label htmlFor="person-name">Full name</Label>
              <Input
                id="person-name"
                data-testid="person-name"
                value={form.full_name}
                onChange={(e) => setForm({ ...form, full_name: e.target.value })}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="person-email">Email</Label>
              <Input
                id="person-email"
                type="email"
                data-testid="person-email"
                value={form.email ?? ""}
                onChange={(e) => setForm({ ...form, email: e.target.value.trim() || null })}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="person-phone">Phone (optional)</Label>
              <Input
                id="person-phone"
                value={form.phone ?? ""}
                onChange={(e) => setForm({ ...form, phone: e.target.value.trim() || null })}
              />
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-3">
            <div className="grid gap-1.5">
              <Label>Identity document</Label>
              <Select
                value={form.identity_kind ?? "none"}
                onValueChange={(v) =>
                  setForm({
                    ...form,
                    identity_kind: v === "none" ? null : (v as IdentityKind),
                    identity_number: v === "none" ? null : form.identity_number,
                  })
                }
              >
                <SelectTrigger className="w-full" data-testid="person-id-kind">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Not known yet</SelectItem>
                  <SelectItem value="nic">NIC (Sri Lanka)</SelectItem>
                  <SelectItem value="passport">Passport</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {form.identity_kind && (
              <div className="grid gap-1.5 sm:col-span-2">
                <Label htmlFor="person-id-number">Number (stored encrypted)</Label>
                <Input
                  id="person-id-number"
                  data-testid="person-id-number"
                  autoComplete="off"
                  className="font-mono"
                  value={form.identity_number ?? ""}
                  onChange={(e) => setForm({ ...form, identity_number: e.target.value })}
                />
              </div>
            )}
          </div>
          <div className="rounded-lg border p-3">
            <p className="mb-3 text-sm font-semibold">Placement</p>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label>Client</Label>
                <Select value={clientId} onValueChange={(v) => setPlacement({ client_id: v })}>
                  <SelectTrigger className="w-full" data-testid="person-client">
                    <SelectValue placeholder="Choose a client" />
                  </SelectTrigger>
                  <SelectContent>
                    {clients.map((c) => (
                      <SelectItem key={c.client_id} value={c.client_id}>
                        {c.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="person-role">Role</Label>
                <Input
                  id="person-role"
                  data-testid="person-role"
                  placeholder="Software Engineer"
                  value={placement.role}
                  onChange={(e) => setPlacement({ role: e.target.value })}
                />
              </div>
              <div className="grid gap-1.5">
                <Label>Contract type</Label>
                <Select
                  value={placement.contract_type ?? "contractor"}
                  onValueChange={(v) => setPlacement({ contract_type: v as ContractType })}
                >
                  <SelectTrigger className="w-full" data-testid="person-contract">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {(Object.keys(CONTRACT_LABEL) as ContractType[]).map((c) => (
                      <SelectItem key={c} value={c}>
                        {CONTRACT_LABEL[c]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div className="grid gap-1.5">
                  <Label htmlFor="person-start">Start</Label>
                  <Input
                    id="person-start"
                    type="date"
                    data-testid="person-start"
                    value={placement.start_date}
                    onChange={(e) => setPlacement({ start_date: e.target.value })}
                  />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="person-end">End (optional)</Label>
                  <Input
                    id="person-end"
                    type="date"
                    value={placement.end_date ?? ""}
                    onChange={(e) => setPlacement({ end_date: e.target.value || null })}
                  />
                </div>
              </div>
            </div>
          </div>
          <FieldProblems problems={create.isError ? problemsOf(create.error) : []} />
          {create.isError && problemsOf(create.error).length === 0 && (
            <p className="text-sm text-destructive">{problemText(create.error)}</p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" data-testid="person-save" disabled={!ready || create.isPending}>
              {create.isPending ? "Adding…" : "Add person"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ImportDialog({
  open,
  onOpenChange,
  clients,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  clients: ClientChoice[];
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [clientId, setClientId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const chosen = clientId || clients[0]?.client_id || "";
  const upload = useMutation({
    mutationFn: () => api.importPeople(chosen, file as File),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ["people"] });
      toast.success(
        result.status === "scanning"
          ? "Uploaded: the file is being scanned, then imported. Follow it on the batch page."
          : `Imported ${result.rows} rows: ${result.placements} placements, ${result.merged} merged, ${result.flagged} flagged.`,
      );
      onOpenChange(false);
      router.push(`/batches/${result.batch_id}`);
    },
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Import people from a spreadsheet</DialogTitle>
          <DialogDescription>
            A CSV or XLSX file with the same columns as a client roster. It is scanned, then
            imported like a roster: duplicates are merged, formula cells and invalid rows flagged,
            and each valid row becomes a placement with a drafted document request.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4">
          <div className="grid gap-1.5">
            <Label>Client</Label>
            <Select value={chosen} onValueChange={setClientId}>
              <SelectTrigger className="w-full" data-testid="import-client">
                <SelectValue placeholder="Choose a client" />
              </SelectTrigger>
              <SelectContent>
                {clients.map((c) => (
                  <SelectItem key={c.client_id} value={c.client_id}>
                    {c.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="import-file">File (.csv or .xlsx)</Label>
            <Input
              id="import-file"
              ref={input}
              type="file"
              data-testid="import-file"
              accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
          </div>
          {upload.isError && (
            <p className="text-sm text-destructive">{problemText(upload.error)}</p>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            data-testid="import-submit"
            disabled={!chosen || !file || upload.isPending}
            onClick={() => upload.mutate()}
          >
            <FileUp /> {upload.isPending ? "Importing…" : "Import"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function PeopleView({ role, clientIds }: { role: UserRole; clientIds: string[] }) {
  const clients = useClientChoices(role, clientIds);
  const [text, setText] = useState("");
  const q = useDeferredValue(text.trim());
  const [clientId, setClientId] = useState(ALL);
  const [status, setStatus] = useState(ALL);
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const query = useQuery({
    queryKey: ["people", q, clientId, status],
    queryFn: ({ signal }) =>
      api.people(
        {
          q: q || undefined,
          client_id: clientId === ALL ? null : clientId,
          status: status === ALL ? null : (status as PlacementStatus),
        },
        signal,
      ),
  });
  const items = query.data?.items ?? [];
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="People"
        description="Candidates and their placements. Add a person before their documents arrive, or import a spreadsheet; the case starts when documents come in."
        actions={
          <div className="flex gap-2">
            <Button
              variant="outline"
              data-testid="import-people"
              disabled={clients.length === 0}
              onClick={() => setImporting(true)}
            >
              <FileUp /> Import CSV
            </Button>
            <Button
              data-testid="add-person"
              disabled={clients.length === 0}
              onClick={() => setAdding(true)}
            >
              <Plus /> Add person
            </Button>
          </div>
        }
      />
      <div className="flex flex-wrap items-end gap-3 rounded-xl border bg-card px-4 py-3">
        <div className="relative min-w-64 flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            className="pl-9"
            placeholder="Search by name, email or case ID"
            data-testid="people-search"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </div>
        <Select value={clientId} onValueChange={setClientId}>
          <SelectTrigger className="w-48" data-testid="people-client">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>Every client</SelectItem>
            {clients.map((c) => (
              <SelectItem key={c.client_id} value={c.client_id}>
                {c.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={status} onValueChange={setStatus}>
          <SelectTrigger className="w-40" data-testid="people-status">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>Any status</SelectItem>
            {(Object.keys(PLACEMENT_STATUS_LABEL) as PlacementStatus[]).map((s) => (
              <SelectItem key={s} value={s}>
                {PLACEMENT_STATUS_LABEL[s]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
      {query.isPending && <Skeleton className="h-40 w-full" />}
      {query.data && (
        <div className="rounded-xl border bg-card">
          <Table data-testid="people-table">
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Client</TableHead>
                <TableHead>Role</TableHead>
                <TableHead>Start</TableHead>
                <TableHead>Placement</TableHead>
                <TableHead>Case</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.length === 0 && (
                <TableRow>
                  <TableCell
                    colSpan={6}
                    className="py-10 text-center text-sm text-muted-foreground"
                  >
                    {q || clientId !== ALL || status !== ALL
                      ? "Nobody matches."
                      : clients.length === 0
                        ? "No people yet. Add a client first, then add people to it."
                        : "No people yet. Add a person or import a spreadsheet."}
                  </TableCell>
                </TableRow>
              )}
              {items.map((p) => (
                <TableRow key={p.person_id} data-testid="person-row">
                  <TableCell>
                    <Link
                      href={`/people/${p.person_id}`}
                      className="flex items-center gap-3 font-medium hover:underline"
                    >
                      <span className="flex size-8 items-center justify-center rounded-full bg-brand-tint text-primary">
                        <UserRound className="size-4" />
                      </span>
                      <span className="leading-tight">
                        {p.full_name}
                        {p.email && (
                          <span className="block text-xs font-normal text-muted-foreground">
                            {p.email}
                          </span>
                        )}
                      </span>
                    </Link>
                  </TableCell>
                  <TableCell>{p.client_name ?? p.client_id ?? "—"}</TableCell>
                  <TableCell>
                    {p.role ?? "—"}
                    {p.placements > 1 && (
                      <span className="ml-1 text-xs text-muted-foreground">
                        +{p.placements - 1}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="text-sm">{p.start_date ?? "—"}</TableCell>
                  <TableCell>
                    {p.placement_status ? (
                      <ToneBadge tone={p.placement_status === "active" ? "info" : "neutral"}>
                        {PLACEMENT_STATUS_LABEL[p.placement_status]}
                      </ToneBadge>
                    ) : (
                      "—"
                    )}
                  </TableCell>
                  <TableCell>
                    {p.case_id && p.case_state ? (
                      <Link href={`/cases/${p.case_id}`} className="flex items-center gap-2">
                        <StateBadge state={p.case_state} />
                        <span className="font-mono text-xs text-muted-foreground">{p.case_id}</span>
                      </Link>
                    ) : (
                      <span className="text-xs text-muted-foreground">waiting for documents</span>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {adding && <AddPersonDialog open={adding} onOpenChange={setAdding} clients={clients} />}
      {importing && <ImportDialog open={importing} onOpenChange={setImporting} clients={clients} />}
    </section>
  );
}
