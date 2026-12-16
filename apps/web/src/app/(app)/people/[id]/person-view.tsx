"use client";

// One person (SPEC-31 build 3): their details with identity numbers masked (the last three
// characters, read through the workflow, which holds the keys), their placements with status and
// dates editable, and their cases. Every write goes through the workflow (`rpc.people`).
// Site and pay (SPEC-38) are what a client's policy may require the contract to match; the agent
// compares them in code. Pay is sensitive: shown to staff here, never sent to Slack.
import type {
  ContractType,
  Pay,
  PayPeriod,
  PersonDetail,
  PlacementCreate,
  PlacementInfo,
  PlacementStatus,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Plus, Save, UserRound } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { FieldProblems } from "@/components/admin/json-editor";
import { PageHeader } from "@/components/common/page-header";
import { StateBadge, ToneBadge } from "@/components/state-badge";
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

import { CONTRACT_LABEL, PLACEMENT_STATUS_LABEL } from "../people-view";

/** The statuses a person may set; the workflow moves the others (ready, started). */
const EDITABLE: PlacementStatus[] = ["active", "withdrawn", "completed"];

const PERIODS: PayPeriod[] = ["hour", "day", "month", "year"];

type PayDraft = { amount: string; currency: string; period: PayPeriod };

const NO_PAY: PayDraft = { amount: "", currency: "", period: "month" };

function payText(pay: Pay): string {
  const amount = Number(pay.amount).toLocaleString("en-GB", { maximumFractionDigits: 2 });
  return `${pay.currency} ${amount} per ${pay.period}`;
}

/** The pay to send: all three parts, none at all, or a problem to show. */
function payOf(draft: PayDraft): { pay: Pay | null; problem: string | null } {
  const amount = draft.amount.replace(/[,\s]/g, "");
  const currency = draft.currency.trim().toUpperCase();
  if (!amount && !currency) return { pay: null, problem: null };
  if (!/^[0-9]+(\.[0-9]{1,2})?$/.test(amount) || Number(amount) <= 0)
    return { pay: null, problem: "Pay: enter an amount such as 690000." };
  if (!/^[A-Z]{3}$/.test(currency))
    return { pay: null, problem: "Pay: enter a three-letter currency such as LKR." };
  return { pay: { amount, currency, period: draft.period }, problem: null };
}

function PayInputs({
  id,
  value,
  onChange,
}: {
  id: string;
  value: PayDraft;
  onChange: (next: PayDraft) => void;
}) {
  return (
    <div className="grid grid-cols-[1fr_5rem_7rem] gap-2">
      <Input
        id={id}
        inputMode="decimal"
        placeholder="Amount"
        value={value.amount}
        onChange={(e) => onChange({ ...value, amount: e.target.value })}
      />
      <Input
        aria-label="Currency"
        placeholder="LKR"
        maxLength={3}
        value={value.currency}
        onChange={(e) => onChange({ ...value, currency: e.target.value })}
      />
      <Select
        value={value.period}
        onValueChange={(v) => onChange({ ...value, period: v as PayPeriod })}
      >
        <SelectTrigger className="w-full" aria-label="Per">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {PERIODS.map((p) => (
            <SelectItem key={p} value={p}>
              per {p}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

function SiteAndPay({ placement, personId }: { placement: PlacementInfo; personId: string }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [site, setSite] = useState(placement.location ?? "");
  const [pay, setPay] = useState<PayDraft>(placement.pay ?? NO_PAY);
  const checked = payOf(pay);
  const save = useMutation({
    mutationFn: () =>
      api.updatePlacement(placement.placement_id, {
        location: site.trim() || null,
        pay: checked.pay,
      }),
    onSuccess: (data) => {
      queryClient.setQueryData(["person", personId], data);
      toast.success("Site and pay saved.");
      setOpen(false);
    },
    onError: (error) => toast.error(problemText(error)),
  });
  if (!open)
    return (
      <div className="mt-1 flex items-start gap-1 text-xs text-muted-foreground">
        <span data-testid="placement-site-pay">
          {placement.location ? `Site: ${placement.location}` : "No site"}
          {" · "}
          {placement.pay ? `Pay: ${payText(placement.pay)}` : "No pay"}
        </span>
        <Button
          variant="ghost"
          size="icon"
          className="size-5"
          aria-label="Edit site and pay"
          onClick={() => setOpen(true)}
        >
          <Pencil className="size-3" />
        </Button>
      </div>
    );
  return (
    <div className="mt-2 grid gap-2 rounded-md border p-2">
      <div className="grid gap-1">
        <Label htmlFor={`site-${placement.placement_id}`}>Site</Label>
        <Input
          id={`site-${placement.placement_id}`}
          placeholder="As the contract names it, e.g. Harbour Tower, Colombo 03 (HH-HQ)"
          value={site}
          onChange={(e) => setSite(e.target.value)}
        />
      </div>
      <div className="grid gap-1">
        <Label htmlFor={`pay-${placement.placement_id}`}>Pay</Label>
        <PayInputs id={`pay-${placement.placement_id}`} value={pay} onChange={setPay} />
      </div>
      {checked.problem && <p className="text-xs text-destructive">{checked.problem}</p>}
      <div className="flex gap-2">
        <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>
          Cancel
        </Button>
        <Button
          size="sm"
          disabled={Boolean(checked.problem) || save.isPending}
          onClick={() => save.mutate()}
        >
          <Save /> Save
        </Button>
      </div>
    </div>
  );
}

function Details({ person }: { person: PersonDetail }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(person.full_name);
  const [email, setEmail] = useState(person.email ?? "");
  const [phone, setPhone] = useState(person.phone ?? "");
  const save = useMutation({
    mutationFn: () =>
      api.updatePerson(person.person_id, {
        full_name: name.trim() !== person.full_name ? name.trim() : null,
        email: email.trim() !== (person.email ?? "") ? email.trim() || null : null,
        phone: phone.trim() !== (person.phone ?? "") ? phone.trim() || null : null,
      }),
    onSuccess: (data) => {
      queryClient.setQueryData(["person", person.person_id], data);
      void queryClient.invalidateQueries({ queryKey: ["people"] });
      toast.success("Saved.");
    },
  });
  const dirty =
    name.trim() !== person.full_name ||
    email.trim() !== (person.email ?? "") ||
    phone.trim() !== (person.phone ?? "");
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Details</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-4">
        <div className="grid gap-4 sm:grid-cols-3">
          <div className="grid gap-1.5">
            <Label htmlFor="detail-name">Full name</Label>
            <Input id="detail-name" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="detail-email">Email</Label>
            <Input
              id="detail-email"
              type="email"
              data-testid="detail-email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="detail-phone">Phone</Label>
            <Input id="detail-phone" value={phone} onChange={(e) => setPhone(e.target.value)} />
          </div>
        </div>
        <div className="flex flex-wrap gap-6 text-sm" data-testid="identity-masked">
          <span>
            <span className="text-muted-foreground">NIC: </span>
            <span className="font-mono">{person.nic_masked ?? "not on file"}</span>
          </span>
          <span>
            <span className="text-muted-foreground">Passport: </span>
            <span className="font-mono">{person.passport_masked ?? "not on file"}</span>
          </span>
          <span className="text-muted-foreground">Reference {person.external_ref}</span>
        </div>
        <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
        <div>
          <Button
            size="sm"
            data-testid="detail-save"
            disabled={!dirty || !name.trim() || save.isPending}
            onClick={() => save.mutate()}
          >
            <Save /> Save details
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function PlacementRow({ placement, personId }: { placement: PlacementInfo; personId: string }) {
  const queryClient = useQueryClient();
  const update = useMutation({
    mutationFn: (status: PlacementStatus) =>
      api.updatePlacement(placement.placement_id, { status }),
    onSuccess: (data) => {
      queryClient.setQueryData(["person", personId], data);
      void queryClient.invalidateQueries({ queryKey: ["people"] });
      toast.success("Placement updated.");
    },
    onError: (error) => toast.error(problemText(error)),
  });
  return (
    <TableRow data-testid="placement-row">
      <TableCell>
        <span className="font-medium">{placement.client_name}</span>
        <span className="block font-mono text-xs text-muted-foreground">
          {placement.external_ref}
        </span>
      </TableCell>
      <TableCell>
        {placement.role}
        <SiteAndPay placement={placement} personId={personId} />
      </TableCell>
      <TableCell>{CONTRACT_LABEL[placement.contract_type]}</TableCell>
      <TableCell className="text-sm">
        {placement.start_date}
        {placement.end_date ? ` → ${placement.end_date}` : ""}
      </TableCell>
      <TableCell>
        {EDITABLE.includes(placement.status) ? (
          <Select
            value={placement.status}
            disabled={update.isPending}
            onValueChange={(v) => update.mutate(v as PlacementStatus)}
          >
            <SelectTrigger className="w-36" data-testid="placement-status">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {EDITABLE.map((s) => (
                <SelectItem key={s} value={s}>
                  {PLACEMENT_STATUS_LABEL[s]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : (
          <ToneBadge tone="success">{PLACEMENT_STATUS_LABEL[placement.status]}</ToneBadge>
        )}
        {placement.previous_placement_id && (
          <span className="mt-1 block text-xs text-muted-foreground">returning person</span>
        )}
      </TableCell>
    </TableRow>
  );
}

function AddPlacement({ person }: { person: PersonDetail }) {
  const queryClient = useQueryClient();
  const clients = useQuery({
    queryKey: ["admin", "clients"],
    queryFn: () => api.clients(),
    retry: false,
  });
  const known = new Map(person.placements.map((p) => [p.client_id, p.client_name]));
  const options = clients.data
    ? clients.data.items.map((c) => ({ client_id: c.client_id, name: c.name }))
    : [...known].map(([client_id, name]) => ({ client_id, name }));
  const blank: PlacementCreate = {
    client_id: "",
    role: "",
    contract_type: "contractor",
    start_date: "",
    end_date: null,
  };
  const [form, setForm] = useState<PlacementCreate>(blank);
  const [site, setSite] = useState("");
  const [pay, setPay] = useState<PayDraft>(NO_PAY);
  const [open, setOpen] = useState(false);
  const clientId = form.client_id || options[0]?.client_id || "";
  const checked = payOf(pay);
  const add = useMutation({
    mutationFn: () =>
      api.addPlacement(person.person_id, {
        ...form,
        client_id: clientId,
        role: form.role.trim(),
        location: site.trim() || null,
        pay: checked.pay,
      }),
    onSuccess: (data) => {
      queryClient.setQueryData(["person", person.person_id], data);
      void queryClient.invalidateQueries({ queryKey: ["people"] });
      toast.success("Placement added.");
      setForm(blank);
      setSite("");
      setPay(NO_PAY);
      setOpen(false);
    },
  });
  if (!open)
    return (
      <Button size="sm" variant="outline" data-testid="add-placement" onClick={() => setOpen(true)}>
        <Plus /> Add a placement
      </Button>
    );
  return (
    <div className="grid gap-3 rounded-lg border p-3 sm:grid-cols-[12rem_1fr_10rem_10rem_auto] sm:items-end">
      <div className="grid gap-1.5">
        <Label>Client</Label>
        <Select value={clientId} onValueChange={(v) => setForm({ ...form, client_id: v })}>
          <SelectTrigger className="w-full">
            <SelectValue placeholder="Client" />
          </SelectTrigger>
          <SelectContent>
            {options.map((c) => (
              <SelectItem key={c.client_id} value={c.client_id}>
                {c.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="new-placement-role">Role</Label>
        <Input
          id="new-placement-role"
          value={form.role}
          onChange={(e) => setForm({ ...form, role: e.target.value })}
        />
      </div>
      <div className="grid gap-1.5">
        <Label>Contract</Label>
        <Select
          value={form.contract_type ?? "contractor"}
          onValueChange={(v) => setForm({ ...form, contract_type: v as ContractType })}
        >
          <SelectTrigger className="w-full">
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
      <div className="grid gap-1.5">
        <Label htmlFor="new-placement-start">Start</Label>
        <Input
          id="new-placement-start"
          type="date"
          value={form.start_date}
          onChange={(e) => setForm({ ...form, start_date: e.target.value })}
        />
      </div>
      <div className="flex gap-2">
        <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>
          Cancel
        </Button>
        <Button
          size="sm"
          disabled={
            !clientId ||
            !form.role.trim() ||
            !form.start_date ||
            Boolean(checked.problem) ||
            add.isPending
          }
          onClick={() => add.mutate()}
        >
          Add
        </Button>
      </div>
      <div className="grid gap-1.5 sm:col-span-2">
        <Label htmlFor="new-placement-site">Site (optional)</Label>
        <Input
          id="new-placement-site"
          placeholder="As the contract names it"
          value={site}
          onChange={(e) => setSite(e.target.value)}
        />
      </div>
      <div className="grid gap-1.5 sm:col-span-3">
        <Label htmlFor="new-placement-pay">Pay (optional)</Label>
        <PayInputs id="new-placement-pay" value={pay} onChange={setPay} />
      </div>
      <div className="sm:col-span-5">
        {checked.problem && <p className="text-sm text-destructive">{checked.problem}</p>}
        <FieldProblems problems={add.isError ? problemsOf(add.error) : []} />
        {add.isError && problemsOf(add.error).length === 0 && (
          <p className="text-sm text-destructive">{problemText(add.error)}</p>
        )}
      </div>
    </div>
  );
}

export function PersonView({ personId }: { personId: string }) {
  const query = useQuery({ queryKey: ["person", personId], queryFn: () => api.person(personId) });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-96 w-full" />;
  const person = query.data;
  return (
    <section className="flex flex-col gap-4" data-testid="person-view">
      <PageHeader
        title={person.full_name}
        description={`Added ${new Date(person.created_at).toLocaleDateString("en-GB")}. Identity numbers are stored encrypted; only the last characters are shown.`}
        actions={
          <span className="flex size-10 items-center justify-center rounded-full bg-brand-tint text-primary">
            <UserRound className="size-5" />
          </span>
        }
      />
      <Details key={`${person.full_name}|${person.email}|${person.phone}`} person={person} />
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm">Placements</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Client</TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead>Contract</TableHead>
                  <TableHead>Dates</TableHead>
                  <TableHead>Status</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {person.placements.map((p) => (
                  <PlacementRow key={p.placement_id} placement={p} personId={person.person_id} />
                ))}
              </TableBody>
            </Table>
          </div>
          <AddPlacement person={person} />
        </CardContent>
      </Card>
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm">Cases</CardTitle>
        </CardHeader>
        <CardContent>
          {person.cases.length === 0 ? (
            <p className="text-sm text-muted-foreground" data-testid="person-no-cases">
              No case yet: one opens when this person&apos;s documents arrive.
            </p>
          ) : (
            <ul className="flex flex-col gap-2">
              {person.cases.map((c) => (
                <li key={c.case_id}>
                  <Link
                    href={`/cases/${c.case_id}`}
                    className="flex items-center gap-3 hover:underline"
                  >
                    <span className="font-mono text-sm">{c.case_id}</span>
                    <StateBadge state={c.state} />
                    <span className="text-xs text-muted-foreground">
                      updated {new Date(c.updated_at).toLocaleString("en-GB")}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </section>
  );
}
