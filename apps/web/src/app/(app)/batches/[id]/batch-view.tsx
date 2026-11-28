"use client";

// One roster import (SPEC-19 commit 2, R19-2): its counts, the cases it created by state, and
// every row with what became of it: a case, merged into another row, flagged for review with its
// reasons, or listed here only because it could not be read as a person.
import type { BatchRowStatus } from "@lanyard/ts-common/contracts";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { BatchStatusBadge, StateBreakdown } from "@/components/batch-parts";
import { StateBadge, ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { clientLabel } from "@/lib/cases";

const ROW_TEXT: Record<BatchRowStatus, string> = {
  case_created: "Case created",
  merged_duplicate: "Merged duplicate",
  flagged: "Needs review",
  invalid: "Not imported",
};
const ROW_TONE: Record<BatchRowStatus, "success" | "neutral" | "warning" | "danger"> = {
  case_created: "success",
  merged_duplicate: "neutral",
  flagged: "warning",
  invalid: "danger",
};
type Filter = "all" | BatchRowStatus;

export function BatchView({ batchId }: { batchId: string }) {
  const [filter, setFilter] = useState<Filter>("all");
  const query = useQuery({
    queryKey: ["batch", batchId],
    queryFn: () => api.batch(batchId),
    refetchInterval: 10_000,
  });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-96 w-full" />;
  const b = query.data;
  const rows = filter === "all" ? b.rows : b.rows.filter((r) => r.status === filter);
  const stat = (label: string, value: number, testId: string) => (
    <div className="rounded-lg border px-4 py-3">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="text-2xl font-semibold" data-testid={testId}>
        {value}
      </p>
    </div>
  );
  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">
          {b.client_name ?? clientLabel(b.client_id)} roster
        </h1>
        <BatchStatusBadge status={b.status} />
        <Link href="/batches" className="text-sm text-muted-foreground underline">
          All batches
        </Link>
      </div>
      <p className="text-sm text-muted-foreground">
        {b.filename ?? "Roster"} · received{" "}
        {new Date(b.created_at).toLocaleString("en-GB", {
          dateStyle: "medium",
          timeStyle: "short",
        })}
      </p>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        {stat("Rows", b.row_count, "stat-rows")}
        {stat("Cases", b.cases_created, "stat-cases")}
        {stat("Merged", b.merged, "stat-merged")}
        {stat("Flagged", b.flagged, "stat-flagged")}
        {stat("Not imported", b.invalid, "stat-invalid")}
      </div>
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm">Cases by state</CardTitle>
        </CardHeader>
        <CardContent>
          <StateBreakdown batch={b} />
        </CardContent>
      </Card>
      <div className="flex flex-wrap gap-2">
        {(["all", "case_created", "flagged", "merged_duplicate", "invalid"] as Filter[]).map(
          (f) => (
            <Button
              key={f}
              size="sm"
              variant={filter === f ? "default" : "outline"}
              onClick={() => setFilter(f)}
            >
              {f === "all"
                ? `All rows (${b.rows.length})`
                : `${ROW_TEXT[f]} (${b.rows.filter((r) => r.status === f).length})`}
            </Button>
          ),
        )}
      </div>
      <div className="rounded-lg border">
        <Table data-testid="batch-rows">
          <TableHeader>
            <TableRow>
              <TableHead className="w-14">Row</TableHead>
              <TableHead>Person</TableHead>
              <TableHead>Outcome</TableHead>
              <TableHead>Case</TableHead>
              <TableHead>Problems</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((r) => (
              <TableRow key={r.row_number} data-testid={`row-${r.row_number}`}>
                <TableCell className="font-mono text-xs">{r.row_number}</TableCell>
                <TableCell>
                  {r.display_name ?? <span className="text-muted-foreground">Unreadable</span>}
                  {r.returning && (
                    <ToneBadge tone="info" className="ml-2">
                      Returning
                    </ToneBadge>
                  )}
                </TableCell>
                <TableCell>
                  <ToneBadge tone={ROW_TONE[r.status]}>{ROW_TEXT[r.status]}</ToneBadge>
                  {r.merged_into_row && (
                    <span className="ml-2 text-xs text-muted-foreground">
                      into row {r.merged_into_row}
                    </span>
                  )}
                </TableCell>
                <TableCell>
                  {r.case_id ? (
                    <span className="flex items-center gap-2">
                      <Link href={`/cases/${r.case_id}`} className="font-mono text-xs underline">
                        {r.case_id}
                      </Link>
                      {r.case_state && <StateBadge state={r.case_state} />}
                    </span>
                  ) : (
                    "—"
                  )}
                </TableCell>
                <TableCell className="text-xs">
                  {(r.flags ?? []).map((f) => (
                    <span key={f} className="mr-1 font-mono">
                      {f}
                    </span>
                  ))}
                  {(r.errors ?? []).join("; ")}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </section>
  );
}
