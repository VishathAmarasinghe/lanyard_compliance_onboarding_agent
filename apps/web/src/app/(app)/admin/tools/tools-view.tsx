"use client";

// Tools (SPEC-20 commit 5): the agent's tools from the registry, with their risk, approval rule
// and timeout, and a switch per client. A disabled tool is not offered to the agent for that
// client's cases. Every change is written to the audit log by the API.
import type { ToolRisk } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { ToneBadge } from "@/components/state-badge";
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
import { problemText } from "@/lib/api/errors";

const RISK_TONE: Record<ToolRisk, "success" | "warning" | "danger" | "neutral" | "info"> = {
  read: "success",
  code_check: "neutral",
  draft: "info",
  signal: "info",
  terminal: "neutral",
  write: "danger",
};

export function ToolsView() {
  const queryClient = useQueryClient();
  const tools = useQuery({ queryKey: ["admin", "tools"], queryFn: () => api.tools() });
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const toggle = useMutation({
    mutationFn: (v: { name: string; clientId: string; enabled: boolean }) =>
      api.setToolEnabled(v.name, v.clientId, v.enabled),
    onSuccess: (data, v) => {
      queryClient.setQueryData(["admin", "tools"], data);
      toast.success(`${v.name} ${v.enabled ? "enabled" : "disabled"} for ${v.clientId}.`);
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const error = tools.error ?? clients.error;
  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Tools</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          What the agent may use for each client. The agent only reads; outbound actions always go
          through the outbox.
        </p>
      </div>
      {error && <p className="text-sm text-destructive">{problemText(error)}</p>}
      {(tools.isPending || clients.isPending) && <Skeleton className="h-60 w-full" />}
      {tools.data && clients.data && (
        <div className="rounded-lg border">
          <Table data-testid="tools-table">
            <TableHeader>
              <TableRow>
                <TableHead>Tool</TableHead>
                <TableHead>Risk</TableHead>
                <TableHead>Approval</TableHead>
                <TableHead>Timeout</TableHead>
                {clients.data.items.map((c) => (
                  <TableHead key={c.client_id} className="text-center">
                    {c.name}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {tools.data.items.map((t) => (
                <TableRow key={t.name}>
                  <TableCell className="max-w-md">
                    <span className="font-mono text-xs">{t.name}</span>{" "}
                    <span className="text-xs text-muted-foreground">v{t.version}</span>
                    <p className="text-xs text-muted-foreground">{t.description}</p>
                  </TableCell>
                  <TableCell>
                    <ToneBadge tone={RISK_TONE[t.risk]}>{t.risk}</ToneBadge>
                  </TableCell>
                  <TableCell className="text-xs">{t.approval.replaceAll("_", " ")}</TableCell>
                  <TableCell className="text-xs">{t.timeout_s}s</TableCell>
                  {clients.data.items.map((c) => (
                    <TableCell key={c.client_id} className="text-center">
                      <Switch
                        aria-label={`${t.name} for ${c.name}`}
                        data-testid={`tool-${t.name}-${c.client_id}`}
                        checked={t.enabled_for.includes(c.client_id)}
                        disabled={toggle.isPending}
                        onCheckedChange={(enabled) =>
                          toggle.mutate({ name: t.name, clientId: c.client_id, enabled })
                        }
                      />
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}
