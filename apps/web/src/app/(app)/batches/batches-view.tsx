"use client";

// Roster imports (SPEC-19 commit 2): every batch with its row counts and the state of the cases
// it created. A batch arrives when a client contact emails a roster (R19-1).
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { BatchStatusBadge, StateBreakdown } from "@/components/batch-parts";
import { PageHeader } from "@/components/common/page-header";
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

export function BatchesView() {
  const query = useQuery({
    queryKey: ["batches"],
    queryFn: () => api.batches(),
    refetchInterval: 10_000,
  });
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Batches"
        description="Rosters sent by client contacts. Each valid row becomes a case on the bulk lane."
      />
      {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
      {query.isPending && <Skeleton className="h-40 w-full" />}
      {query.data && query.data.items.length === 0 && (
        <p className="rounded-xl border border-dashed bg-card px-4 py-10 text-center text-sm text-muted-foreground">
          No roster has arrived yet.
        </p>
      )}
      {query.data && query.data.items.length > 0 && (
        <div className="rounded-xl border bg-card">
          <Table data-testid="batches-table">
            <TableHeader>
              <TableRow>
                <TableHead>Received</TableHead>
                <TableHead>Client</TableHead>
                <TableHead>File</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Rows</TableHead>
                <TableHead className="text-right">Cases</TableHead>
                <TableHead className="text-right">Merged</TableHead>
                <TableHead className="text-right">Flagged</TableHead>
                <TableHead className="text-right">Invalid</TableHead>
                <TableHead className="w-64">Progress</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data.items.map((b) => (
                <TableRow key={b.batch_id}>
                  <TableCell className="whitespace-nowrap">
                    <Link
                      href={`/batches/${b.batch_id}`}
                      className="font-medium text-primary hover:underline"
                    >
                      {new Date(b.created_at).toLocaleString("en-GB", {
                        dateStyle: "medium",
                        timeStyle: "short",
                      })}
                    </Link>
                  </TableCell>
                  <TableCell>{b.client_name ?? clientLabel(b.client_id)}</TableCell>
                  <TableCell className="max-w-48 truncate">{b.filename ?? "—"}</TableCell>
                  <TableCell>
                    <BatchStatusBadge status={b.status} />
                  </TableCell>
                  <TableCell className="text-right">{b.row_count}</TableCell>
                  <TableCell className="text-right">{b.cases_created}</TableCell>
                  <TableCell className="text-right">{b.merged}</TableCell>
                  <TableCell className="text-right">{b.flagged}</TableCell>
                  <TableCell className="text-right">{b.invalid}</TableCell>
                  <TableCell>
                    <StateBreakdown batch={b} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}
