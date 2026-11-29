"use client";

// Tools (SPEC-20 commit 5): the agent's tools from the registry, with their risk, approval rule
// and timeout, and a switch per client. A disabled tool is not offered to the agent for that
// client's cases. Every change is written to the audit log by the API.
//
// SPEC-30: each switch shows the effective state (always on, from the client's settings, or an
// admin override), the same rule the agent's tool list uses. A locked tool has no switch.
import type { ToolRisk, ToolStateSource } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { PageHeader } from "@/components/common/page-header";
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

const SOURCE_LABEL: Record<ToolStateSource, string> = {
  always_on: "default",
  client_settings: "client settings",
  override: "set by admin",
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
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  const flip = (name: string) =>
    setExpanded((now) => {
      const next = new Set(now);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  const error = tools.error ?? clients.error;
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Tools"
        description="What the agent may use for each client. The agent only reads; outbound actions always go through the outbox."
      />
      {error && <p className="text-sm text-destructive">{problemText(error)}</p>}
      {(tools.isPending || clients.isPending) && <Skeleton className="h-60 w-full" />}
      {tools.data && clients.data && (
        <div className="rounded-xl border bg-card">
          <Table data-testid="tools-table" className="table-fixed">
            <TableHeader>
              <TableRow>
                <TableHead className="w-[42%] min-w-80">Tool</TableHead>
                <TableHead className="w-28">Risk</TableHead>
                <TableHead className="w-36">Approval</TableHead>
                <TableHead className="w-20">Timeout</TableHead>
                {clients.data.items.map((c) => (
                  <TableHead key={c.client_id} className="w-32 text-center whitespace-normal">
                    {c.name}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {tools.data.items.map((t) => (
                <TableRow key={t.name}>
                  <TableCell className="align-top whitespace-normal">
                    <span className="font-mono text-xs font-medium">{t.name}</span>{" "}
                    <span className="text-xs text-muted-foreground">v{t.version}</span>
                    <p
                      className={`mt-1 text-xs leading-relaxed break-words text-muted-foreground ${
                        expanded.has(t.name) ? "" : "line-clamp-2"
                      }`}
                    >
                      {t.description}
                    </p>
                    {t.description.length > 140 && (
                      <button
                        type="button"
                        onClick={() => flip(t.name)}
                        className="mt-0.5 text-xs font-medium text-primary hover:underline"
                      >
                        {expanded.has(t.name) ? "Show less" : "Show more"}
                      </button>
                    )}
                  </TableCell>
                  <TableCell className="align-top">
                    <ToneBadge tone={RISK_TONE[t.risk]}>{t.risk.replaceAll("_", " ")}</ToneBadge>
                  </TableCell>
                  <TableCell className="align-top text-xs whitespace-normal">
                    {t.approval.replaceAll("_", " ")}
                  </TableCell>
                  <TableCell className="align-top text-xs">{t.timeout_s}s</TableCell>
                  {clients.data.items.map((c) => {
                    const state = t.clients?.find((s) => s.client_id === c.client_id);
                    const on = state?.effective ?? t.enabled_for.includes(c.client_id);
                    if (t.locked || state?.locked) {
                      return (
                        <TableCell key={c.client_id} className="align-top text-center">
                          <span
                            className="text-xs text-muted-foreground"
                            title="The agent cannot work without this tool"
                            data-testid={`tool-${t.name}-${c.client_id}`}
                          >
                            Always on
                          </span>
                        </TableCell>
                      );
                    }
                    return (
                      <TableCell key={c.client_id} className="align-top text-center">
                        <div className="flex flex-col items-center gap-1">
                          <Switch
                            aria-label={`${t.name} for ${c.name}`}
                            data-testid={`tool-${t.name}-${c.client_id}`}
                            checked={on}
                            disabled={toggle.isPending}
                            onCheckedChange={(enabled) =>
                              toggle.mutate({ name: t.name, clientId: c.client_id, enabled })
                            }
                          />
                          {state && (
                            <span className="text-[10px] text-muted-foreground">
                              {SOURCE_LABEL[state.source]}
                            </span>
                          )}
                        </div>
                      </TableCell>
                    );
                  })}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}
