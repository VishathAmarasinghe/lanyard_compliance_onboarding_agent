"use client";

// The inbox (SPEC-08 commit 4, R08-1). Rows arrive in the API's urgency order: triage first, then
// priority, start date and time left; or newest first (ADR-0046), kept in the URL as
// `?sort=newest`. By default only cases that need a person show (Needs review, triage, overdue
// sign-off); a switch shows every case. Live updates refresh the query.
import type { CaseState, CaseSummary, InboxSort, Priority } from "@lanyard/ts-common/contracts";
import { useInfiniteQuery } from "@tanstack/react-query";
import { flexRender, getCoreRowModel, useReactTable, type ColumnDef } from "@tanstack/react-table";
import { cn } from "cn";
import { AlertTriangle, ShieldAlert, Shuffle } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";

import { StateBadge, ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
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
import { api } from "@/lib/api/client";
import { clientLabel, isOverdue, STATE_LABEL, STATES, startText, timeLeft } from "@/lib/cases";

const ANY = "__any";

interface Filters {
  attention: boolean;
  client_id: string | null;
  state: CaseState | null;
  priority: Priority | null;
}

const columns: ColumnDef<CaseSummary>[] = [
  {
    header: "Case",
    accessorKey: "case_id",
    cell: ({ row }) => <span className="font-mono text-xs">{row.original.case_id}</span>,
  },
  {
    header: "Candidate",
    accessorKey: "candidate_name",
    cell: ({ row }) =>
      row.original.candidate_name ?? <span className="text-muted-foreground">Unknown</span>,
  },
  {
    header: "Client",
    accessorKey: "client_name",
    cell: ({ row }) =>
      row.original.client_name ?? <span className="text-muted-foreground">Not matched</span>,
  },
  {
    header: "State",
    accessorKey: "state",
    cell: ({ row }) => <StateBadge state={row.original.state} />,
  },
  {
    header: "Urgency",
    id: "urgency",
    cell: ({ row }) => {
      const summary = row.original;
      const start = startText(summary.working_days_to_start);
      return (
        <div className="flex flex-col gap-0.5">
          {summary.priority === "urgent" ? (
            <ToneBadge tone="danger">Urgent</ToneBadge>
          ) : (
            <span className="text-xs text-muted-foreground">Normal</span>
          )}
          {start && <span className="text-xs text-muted-foreground">{start}</span>}
        </div>
      );
    },
  },
  {
    header: "Time left",
    id: "time_left",
    cell: ({ row }) => {
      const left = timeLeft(row.original.review_due_at);
      if (!left) return <span className="text-muted-foreground">—</span>;
      return (
        <span
          className={cn(
            "text-sm",
            isOverdue(row.original.review_due_at) && "font-medium text-destructive",
          )}
        >
          {left}
        </span>
      );
    },
  },
  {
    header: "Flags",
    id: "flags",
    cell: ({ row }) => (
      <div className="flex flex-wrap gap-1">
        {row.original.triage && (
          <ToneBadge tone="warning">
            <Shuffle /> Triage
          </ToneBadge>
        )}
        {row.original.security_flag && (
          <ToneBadge tone="danger">
            <ShieldAlert /> Security
          </ToneBadge>
        )}
        {row.original.degraded && (
          <ToneBadge tone="neutral">
            <AlertTriangle /> Degraded
          </ToneBadge>
        )}
      </div>
    ),
  },
  {
    header: "Reason",
    accessorKey: "top_reason",
    cell: ({ row }) => (
      <span className="line-clamp-2 max-w-xs text-sm text-muted-foreground">
        {row.original.top_reason ?? ""}
      </span>
    ),
  },
];

function FilterSelect<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T | null;
  options: Array<{ value: T; label: string }>;
  onChange: (value: T | null) => void;
}) {
  return (
    <div className="flex flex-col gap-1">
      <Label className="text-xs text-muted-foreground">{label}</Label>
      <Select
        value={value ?? ANY}
        onValueChange={(next) => onChange(next === ANY ? null : (next as T))}
      >
        <SelectTrigger className="w-44" aria-label={label}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ANY}>All</SelectItem>
          {options.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

const SORTS: Array<{ value: InboxSort; label: string }> = [
  { value: "urgency", label: "Most urgent first" },
  { value: "newest", label: "Newest first" },
];

export function InboxTable({ clientIds }: { clientIds: string[] }) {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const sort: InboxSort = searchParams.get("sort") === "newest" ? "newest" : "urgency";
  // A shallow URL update (Next.js keeps useSearchParams in step with the history API): the
  // order changes at once, with no server round trip that could fail and drop the choice.
  const setSort = (next: InboxSort) => {
    const params = new URLSearchParams(searchParams.toString());
    if (next === "urgency") params.delete("sort");
    else params.set("sort", next);
    const text = params.toString();
    window.history.replaceState(null, "", text ? `${pathname}?${text}` : pathname);
  };
  const [filters, setFilters] = useState<Filters>({
    attention: true,
    client_id: null,
    state: null,
    priority: null,
  });
  const query = useInfiniteQuery({
    queryKey: ["cases", filters, sort],
    queryFn: ({ pageParam, signal }) =>
      api.cases({ ...filters, sort, cursor: pageParam, limit: 50 }, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
  });
  const rows = useMemo(() => query.data?.pages.flatMap((page) => page.items) ?? [], [query.data]);
  // The React Compiler is not enabled here, so TanStack Table's unmemoisable API is fine.
  // eslint-disable-next-line react-hooks/incompatible-library
  const table = useReactTable({ data: rows, columns, getCoreRowModel: getCoreRowModel() });
  const set = (patch: Partial<Filters>) => setFilters((current) => ({ ...current, ...patch }));

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-4 rounded-xl border bg-card px-4 py-3">
        <div className="flex flex-col gap-1">
          <Label className="text-xs text-muted-foreground">Sort</Label>
          <Select value={sort} onValueChange={(next) => setSort(next as InboxSort)}>
            <SelectTrigger className="w-44" aria-label="Sort">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {SORTS.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <FilterSelect
          label="Client"
          value={filters.client_id}
          options={clientIds.map((id) => ({ value: id, label: clientLabel(id) }))}
          onChange={(client_id) => set({ client_id })}
        />
        <FilterSelect
          label="State"
          value={filters.state}
          options={STATES.map((state) => ({ value: state, label: STATE_LABEL[state] }))}
          onChange={(state) => set({ state })}
        />
        <FilterSelect
          label="Priority"
          value={filters.priority}
          options={[
            { value: "urgent" as Priority, label: "Urgent" },
            { value: "normal" as Priority, label: "Normal" },
          ]}
          onChange={(priority) => set({ priority })}
        />
        <div className="flex items-center gap-2 pb-2">
          <Switch
            id="show-all"
            checked={!filters.attention}
            onCheckedChange={(all) => set({ attention: !all })}
          />
          <Label htmlFor="show-all">Show all cases</Label>
        </div>
      </div>

      <div className="rounded-xl border bg-card">
        <Table>
          <TableHeader>
            {table.getHeaderGroups().map((group) => (
              <TableRow key={group.id}>
                {group.headers.map((header) => (
                  <TableHead key={header.id}>
                    {flexRender(header.column.columnDef.header, header.getContext())}
                  </TableHead>
                ))}
              </TableRow>
            ))}
          </TableHeader>
          <TableBody>
            {query.isPending &&
              Array.from({ length: 4 }, (_, index) => (
                <TableRow key={`skeleton-${index}`}>
                  <TableCell colSpan={columns.length}>
                    <Skeleton className="h-6 w-full" />
                  </TableCell>
                </TableRow>
              ))}
            {query.isError && (
              <TableRow>
                <TableCell
                  colSpan={columns.length}
                  className="py-8 text-center text-sm text-destructive"
                >
                  The inbox could not be loaded. {query.error.message}
                </TableCell>
              </TableRow>
            )}
            {query.isSuccess && rows.length === 0 && (
              <TableRow>
                <TableCell
                  colSpan={columns.length}
                  className="py-10 text-center text-sm text-muted-foreground"
                  data-testid="inbox-empty"
                >
                  {filters.attention
                    ? "Nothing needs you right now."
                    : "No cases match these filters."}
                </TableCell>
              </TableRow>
            )}
            {table.getRowModel().rows.map((row) => (
              <TableRow
                key={row.id}
                data-testid="case-row"
                data-case-id={row.original.case_id}
                className="cursor-pointer"
                onClick={() => router.push(`/cases/${row.original.case_id}`)}
              >
                {row.getVisibleCells().map((cell) => (
                  <TableCell key={cell.id}>
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {query.hasNextPage && (
        <Button
          variant="outline"
          className="self-center"
          disabled={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          {query.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
    </div>
  );
}
