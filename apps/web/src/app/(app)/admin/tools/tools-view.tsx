"use client";

// Tools (SPEC-20 commit 5, SPEC-30, SPEC-32): what the agent may use for each client.
//
// - Built-in tools, in their purpose groups (Reading the case, Checks, Rules and policy,
//   Outcome), with their risk, approval rule and timeout, and a switch per client showing the
//   effective state (always on, from the client's settings, or set by an admin). A locked tool
//   has no switch.
// - Each connected MCP server is its own group (SPEC-32 section 5): a switch per client for the
//   whole server (every approved tool) and one per tool. MCP tools start off for every client. A
//   Read tool switched on is offered to the agent and the copilot on that client's cases; a Write
//   tool switched on can be used in that client's hand-off actions (Clients → Hand-off).
// Every change is audited by the API.
import type {
  McpServerTools,
  McpToolInfo,
  ToolInfo,
  ToolRisk,
  ToolStateSource,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { Fragment, useState } from "react";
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
import {
  builtinGroup,
  CONNECTION_STATE,
  GROUP_LABEL,
  GROUPS,
  serverSwitch,
  TOOL_STATE,
} from "@/lib/mcp";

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

type Client = { client_id: string; name: string };

function GroupRow({ label, columns, testId }: { label: string; columns: number; testId?: string }) {
  return (
    <TableRow className="bg-muted/40 hover:bg-muted/40" data-testid={testId}>
      <TableCell colSpan={columns} className="text-xs font-semibold tracking-wide uppercase">
        {label}
      </TableCell>
    </TableRow>
  );
}

function BuiltinRow({
  tool,
  clients,
  busy,
  onToggle,
}: {
  tool: ToolInfo;
  clients: Client[];
  busy: boolean;
  onToggle: (clientId: string, enabled: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <TableRow>
      <TableCell className="align-top whitespace-normal">
        <span className="font-mono text-xs font-medium">{tool.name}</span>{" "}
        <ToneBadge tone="neutral">Built-in</ToneBadge>{" "}
        <span className="text-xs text-muted-foreground">v{tool.version}</span>
        <p
          className={`mt-1 text-xs leading-relaxed break-words text-muted-foreground ${
            open ? "" : "line-clamp-2"
          }`}
        >
          {tool.description}
        </p>
        {tool.description.length > 140 && (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="mt-0.5 text-xs font-medium text-primary hover:underline"
          >
            {open ? "Show less" : "Show more"}
          </button>
        )}
      </TableCell>
      <TableCell className="align-top">
        <ToneBadge tone={RISK_TONE[tool.risk]}>{tool.risk.replaceAll("_", " ")}</ToneBadge>
      </TableCell>
      <TableCell className="align-top text-xs whitespace-normal">
        {tool.approval.replaceAll("_", " ")}
      </TableCell>
      <TableCell className="align-top text-xs">{tool.timeout_s}s</TableCell>
      {clients.map((c) => {
        const state = tool.clients?.find((s) => s.client_id === c.client_id);
        const on = state?.effective ?? tool.enabled_for.includes(c.client_id);
        if (tool.locked || state?.locked) {
          return (
            <TableCell key={c.client_id} className="align-top text-center">
              <span
                className="text-xs text-muted-foreground"
                title="The agent cannot work without this tool"
                data-testid={`tool-${tool.name}-${c.client_id}`}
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
                aria-label={`${tool.name} for ${c.name}`}
                data-testid={`tool-${tool.name}-${c.client_id}`}
                checked={on}
                disabled={busy}
                onCheckedChange={(enabled) => onToggle(c.client_id, enabled)}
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
  );
}

function McpRow({
  server,
  tool,
  clients,
  busy,
  onToggle,
}: {
  server: McpServerTools;
  tool: McpToolInfo;
  clients: Client[];
  busy: boolean;
  onToggle: (clientId: string, enabled: boolean) => void;
}) {
  const state = TOOL_STATE[tool.state];
  const approved = tool.state === "approved";
  return (
    <TableRow data-testid={`mcp-tool-row-${tool.name}`}>
      <TableCell className="align-top whitespace-normal">
        <span className="font-mono text-xs font-medium">{tool.name}</span>{" "}
        <ToneBadge tone="info">MCP · {server.name}</ToneBadge>
        {tool.summary && (
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{tool.summary}</p>
        )}
        {tool.group && (
          <p className="mt-0.5 text-[10px] text-muted-foreground">{GROUP_LABEL[tool.group]}</p>
        )}
      </TableCell>
      <TableCell className="align-top">
        {tool.kind ? (
          <ToneBadge tone={tool.kind === "read" ? "success" : "danger"}>{tool.kind}</ToneBadge>
        ) : (
          <span className="text-xs text-muted-foreground">-</span>
        )}
      </TableCell>
      <TableCell className="align-top text-xs whitespace-normal">
        <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
      </TableCell>
      <TableCell className="align-top text-xs">
        {approved ? `${tool.timeout_s}s · ${tool.rate_per_minute}/min` : "-"}
      </TableCell>
      {clients.map((c) => {
        const on = (tool.clients ?? []).some((x) => x.client_id === c.client_id && x.enabled);
        return (
          <TableCell key={c.client_id} className="align-top text-center">
            {approved ? (
              <Switch
                aria-label={`${tool.name} for ${c.name}`}
                data-testid={`mcp-switch-${tool.name}-${c.client_id}`}
                checked={on}
                disabled={busy}
                onCheckedChange={(enabled) => onToggle(c.client_id, enabled)}
              />
            ) : (
              <span className="text-[10px] text-muted-foreground">
                {tool.state === "pending" || tool.state === "changed" ? "approve first" : "off"}
              </span>
            )}
          </TableCell>
        );
      })}
    </TableRow>
  );
}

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
  const toggleMcp = useMutation({
    mutationFn: async (v: {
      kind: "tool" | "server";
      id: string;
      label: string;
      clientId: string;
      enabled: boolean;
    }) =>
      v.kind === "tool"
        ? api.setMcpToolEnabled(v.id, v.clientId, v.enabled)
        : api.setMcpServerEnabled(v.id, v.clientId, v.enabled),
    onSuccess: (_data, v) => {
      void queryClient.invalidateQueries({ queryKey: ["admin", "tools"] });
      void queryClient.invalidateQueries({ queryKey: ["admin", "mcp"] });
      toast.success(`${v.label} ${v.enabled ? "on" : "off"} for ${v.clientId}.`);
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const error = tools.error ?? clients.error;
  const clientList: Client[] = clients.data?.items ?? [];
  const columns = 4 + clientList.length;
  const servers = tools.data?.servers ?? [];
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Tools"
        description="What the agent may use for each client: the built-in tools and the tools of connected MCP servers. The agent only reads; outbound actions always go through the outbox."
      />
      {error && <p className="text-sm text-destructive">{problemText(error)}</p>}
      {(tools.isPending || clients.isPending) && <Skeleton className="h-60 w-full" />}
      {tools.data && clients.data && (
        <div className="rounded-xl border bg-card">
          <Table data-testid="tools-table" className="table-fixed">
            <TableHeader>
              <TableRow>
                <TableHead className="w-[42%] min-w-80">Tool</TableHead>
                <TableHead className="w-28">Risk or kind</TableHead>
                <TableHead className="w-36">Approval</TableHead>
                <TableHead className="w-24">Limits</TableHead>
                {clientList.map((c) => (
                  <TableHead key={c.client_id} className="w-32 text-center whitespace-normal">
                    {c.name}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {GROUPS.map((group) => {
                const items = tools.data.items.filter((t) => builtinGroup(t.name) === group);
                if (!items.length) return null;
                return (
                  <Fragment key={group}>
                    <GroupRow label={GROUP_LABEL[group]} columns={columns} />
                    {items.map((t) => (
                      <BuiltinRow
                        key={t.name}
                        tool={t}
                        clients={clientList}
                        busy={toggle.isPending}
                        onToggle={(clientId, enabled) =>
                          toggle.mutate({ name: t.name, clientId, enabled })
                        }
                      />
                    ))}
                  </Fragment>
                );
              })}
              {servers.map((server) => {
                const state = CONNECTION_STATE[server.state];
                const visible = (server.tools ?? []).filter((t) => t.state !== "removed");
                return (
                  <Fragment key={server.connection_id}>
                    <TableRow
                      className="bg-muted/40 hover:bg-muted/40"
                      data-testid={`mcp-server-row-${server.name}`}
                    >
                      <TableCell colSpan={4} className="whitespace-normal">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-semibold tracking-wide uppercase">
                            Connected (MCP) · {server.name}
                          </span>
                          <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
                          {(server.needs_review ?? 0) > 0 && (
                            <Link
                              href="/admin/mcp"
                              className="text-xs font-medium text-amber-700 hover:underline dark:text-amber-300"
                            >
                              {server.needs_review} need review →
                            </Link>
                          )}
                        </div>
                      </TableCell>
                      {clientList.map((c) => {
                        const value = serverSwitch(visible, c.client_id);
                        return (
                          <TableCell key={c.client_id} className="text-center">
                            <div className="flex flex-col items-center gap-1">
                              <Switch
                                aria-label={`Every approved ${server.name} tool for ${c.name}`}
                                data-testid={`mcp-server-switch-${server.name}-${c.client_id}`}
                                checked={value === "on"}
                                disabled={
                                  toggleMcp.isPending ||
                                  !visible.some((t) => t.state === "approved")
                                }
                                onCheckedChange={(enabled) =>
                                  toggleMcp.mutate({
                                    kind: "server",
                                    id: server.connection_id,
                                    label: `Every approved ${server.name} tool`,
                                    clientId: c.client_id,
                                    enabled,
                                  })
                                }
                              />
                              <span className="text-[10px] text-muted-foreground">
                                {value === "mixed" ? "some on" : "all tools"}
                              </span>
                            </div>
                          </TableCell>
                        );
                      })}
                    </TableRow>
                    {visible.length === 0 && (
                      <TableRow>
                        <TableCell colSpan={columns} className="text-xs text-muted-foreground">
                          No tools listed yet. Discover them on the MCP page.
                        </TableCell>
                      </TableRow>
                    )}
                    {visible.map((t) => (
                      <McpRow
                        key={t.tool_id}
                        server={server}
                        tool={t}
                        clients={clientList}
                        busy={toggleMcp.isPending}
                        onToggle={(clientId, enabled) =>
                          toggleMcp.mutate({
                            kind: "tool",
                            id: t.tool_id,
                            label: t.name,
                            clientId,
                            enabled,
                          })
                        }
                      />
                    ))}
                  </Fragment>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      {tools.data && servers.length === 0 && (
        <p className="text-xs text-muted-foreground">
          No MCP servers connected.{" "}
          <Link href="/admin/mcp" className="font-medium text-primary hover:underline">
            Connect one
          </Link>{" "}
          to use a client&apos;s system, a register or a vendor here.
        </p>
      )}
    </section>
  );
}
