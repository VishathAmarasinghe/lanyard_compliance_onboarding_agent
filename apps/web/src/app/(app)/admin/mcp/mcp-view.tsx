"use client";

// MCP connections (SPEC-32, ADR-0050, ADR-0051; architecture sections 19 and 20). An admin adds
// any MCP server (no sign-in, a token, an API key, custom headers, OAuth or a secret reference),
// lists its tools, and reads the AI review's suggestion for each: Read or Write, why, its risks
// and group. The admin approves; approval is pinned to the contract they looked at, and a tool
// the server changes later switches off until approved again, with old and new side by side.
// Approved tools are switched on per client on the Tools page. Server text is data: shown as
// plain text here, given to a model only fenced, never obeyed.
import type { McpConnection, McpTool } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, LogIn, Plus, Power, RefreshCw, Sparkles, Trash2 } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { FieldProblems } from "@/components/admin/json-editor";
import { Banner } from "@/components/case/parts";
import { PageHeader } from "@/components/common/page-header";
import { ToneBadge } from "@/components/state-badge";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { problemsOf } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import {
  approveItem,
  authInput,
  CONNECTION_STATE,
  EMPTY_SIGN_IN,
  signInMessage,
  suggestedReady,
  type ApprovalDraft,
  type SignInForm,
} from "@/lib/mcp";

import { OutsideAssistants } from "./outside-assistants";
import { SignInFields } from "./sign-in-fields";
import { ToolCard } from "./tool-card";

const KEY = ["admin", "mcp"] as const;

function ServerForm({
  open,
  onOpenChange,
  onSaved,
  existing,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: (connection: McpConnection) => void;
  existing?: McpConnection;
}) {
  const [name, setName] = useState(existing?.name ?? "");
  const [url, setUrl] = useState(existing?.url ?? "");
  const [transport, setTransport] = useState<"streamable_http" | "sse">(
    existing?.transport ?? "streamable_http",
  );
  const [signIn, setSignIn] = useState<SignInForm>(() => ({
    ...EMPTY_SIGN_IN,
    kind: existing?.auth.kind ?? "none",
    header: existing?.auth.header ?? "X-API-Key",
    prefix: existing?.auth.prefix ?? "",
    headers: existing?.auth.header_names?.length
      ? existing.auth.header_names.map((name) => ({ name, value: "" }))
      : [{ name: "", value: "" }],
    clientId: existing?.auth.oauth?.registered ? "" : (existing?.auth.oauth?.client_id ?? ""),
    reference: existing?.auth.reference ?? "",
  }));
  const save = useMutation({
    mutationFn: () =>
      existing
        ? api.updateMcpConnection(existing.connection_id, {
            url: url.trim(),
            transport,
            auth: authInput(signIn),
            enabled: null,
          })
        : api.createMcpConnection({
            name: name.trim(),
            url: url.trim(),
            transport,
            auth: authInput(signIn),
          }),
    onSuccess: (saved) => {
      onSaved(saved);
      onOpenChange(false);
    },
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{existing ? `Change ${existing.name}` : "Add an MCP server"}</DialogTitle>
          <DialogDescription>
            Any server that speaks MCP. Secrets you type are sealed and never shown again.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="flex flex-col gap-1">
              <Label htmlFor="mcp-name">Name</Label>
              <Input
                id="mcp-name"
                data-testid="mcp-name"
                placeholder="harbour-servicedesk"
                value={name}
                disabled={existing !== undefined}
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1 sm:col-span-2">
              <Label htmlFor="mcp-url">Server URL</Label>
              <Input
                id="mcp-url"
                data-testid="mcp-url"
                placeholder="https://mcp.example.com/mcp"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
              />
            </div>
          </div>
          <div className="flex flex-col gap-1">
            <Label>Transport</Label>
            <Select
              value={transport}
              onValueChange={(v) => setTransport(v as "streamable_http" | "sse")}
            >
              <SelectTrigger className="w-full sm:w-80">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="streamable_http">Streamable HTTP</SelectItem>
                <SelectItem value="sse">SSE (older servers)</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <SignInFields
            form={signIn}
            onChange={setSignIn}
            editing={existing !== undefined}
            secretSetAt={existing?.auth.secret_set_at ?? null}
          />
          {save.error && <FieldProblems problems={problemsOf(save.error)} />}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            data-testid="mcp-save"
            disabled={save.isPending || !url.trim() || (!existing && !name.trim())}
            onClick={() => save.mutate()}
          >
            {existing ? "Save" : "Add server"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ConnectionList({
  items,
  selected,
  onSelect,
}: {
  items: McpConnection[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  if (items.length === 0) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="mcp-empty">
        No servers yet. Add one to connect a client&apos;s system, a register or a vendor.
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-2" data-testid="mcp-connections">
      {items.map((c) => {
        const state = CONNECTION_STATE[c.state];
        const review = (c.tools_pending ?? 0) + (c.tools_changed ?? 0);
        return (
          <li key={c.connection_id}>
            <button
              type="button"
              onClick={() => onSelect(c.connection_id)}
              className={`flex w-full flex-col gap-1 rounded-lg border p-3 text-left hover:bg-muted/40 ${
                selected === c.connection_id ? "border-primary bg-muted/40" : ""
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium">{c.name}</span>
                <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
              </div>
              <span className="truncate text-xs text-muted-foreground">{c.url}</span>
              <span className="text-xs text-muted-foreground">
                {c.tools_approved ?? 0} approved
                {review ? ` · ${review} to review` : ""}
                {(c.clients ?? []).length ? ` · on for ${(c.clients ?? []).join(", ")}` : ""}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

const ORDER: McpTool["state"][] = ["changed", "pending", "approved", "declined", "removed"];

function ConnectionDetail({ id, onGone }: { id: string; onGone: () => void }) {
  const queryClient = useQueryClient();
  const detail = useQuery({
    queryKey: [...KEY, id],
    queryFn: () => api.mcpConnection(id),
    // While the AI review is running, look again every few seconds.
    refetchInterval: (query) =>
      (query.state.data?.tools ?? []).some((t) => t.review_status === "pending") ? 4000 : false,
  });
  const [editing, setEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: KEY });
  };
  const discover = useMutation({
    mutationFn: () => api.discoverMcp(id),
    onSuccess: (found) => {
      if (found.error) toast.error(found.error);
      else
        toast.success(
          `${found.tools_found} tools listed: ${found.new} new, ${found.changed} changed, ${found.removed} removed.`,
        );
      refresh();
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const signIn = useMutation({
    mutationFn: () => api.startMcpSignIn(id),
    onSuccess: ({ authorization_url }) => {
      window.location.assign(authorization_url);
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const approve = useMutation({
    mutationFn: (v: { tool: McpTool; draft: ApprovalDraft }) =>
      api.approveMcpTools(id, { tools: [approveItem(v.tool, v.draft)] }),
    onSuccess: (result, v) => {
      if (result.approved?.length) toast.success(`${v.tool.name} approved as ${v.draft.kind}.`);
      for (const s of result.skipped ?? []) toast.error(s.reason);
      refresh();
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const approveSuggested = useMutation({
    mutationFn: () => api.approveMcpSuggested(id),
    onSuccess: (result) => {
      toast.success(
        `${result.approved?.length ?? 0} approved as suggested; ${result.skipped?.length ?? 0} need you.`,
      );
      refresh();
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const decline = useMutation({
    mutationFn: (tool: McpTool) => api.declineMcpTools(id, [tool.tool_id]),
    onSuccess: () => refresh(),
    onError: (error) => toast.error(problemText(error)),
  });
  const review = useMutation({
    mutationFn: () => api.reviewMcp(id),
    onSuccess: ({ requested }) => {
      toast.success(
        requested
          ? `The AI review reads ${requested} tools again.`
          : "Nothing waits for the review.",
      );
      refresh();
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) =>
      api.updateMcpConnection(id, { url: null, transport: null, auth: null, enabled }),
    onSuccess: () => refresh(),
    onError: (error) => toast.error(problemText(error)),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteMcpConnection(id),
    onSuccess: () => {
      toast.success("Disconnected.");
      onGone();
      refresh();
    },
    onError: (error) => toast.error(problemText(error)),
  });

  const tools = useMemo(
    () =>
      [...(detail.data?.tools ?? [])].sort(
        (a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || a.name.localeCompare(b.name),
      ),
    [detail.data],
  );
  if (detail.isPending) return <Skeleton className="h-80 w-full" />;
  if (detail.error) return <p className="text-sm text-destructive">{problemText(detail.error)}</p>;
  const c = detail.data;
  const state = CONNECTION_STATE[c.state];
  const ready = suggestedReady(tools);
  const failed = tools.filter((t) => t.review_status === "failed").length;
  return (
    <div className="flex flex-col gap-4" data-testid="mcp-detail">
      <Card>
        <CardContent className="flex flex-col gap-3 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-semibold">{c.name}</h2>
            <ToneBadge tone={state.tone}>
              <span data-testid="mcp-state">{state.label}</span>
            </ToneBadge>
            <span className="text-xs text-muted-foreground">
              {c.transport === "sse" ? "SSE" : "Streamable HTTP"} ·{" "}
              {c.auth.kind.replaceAll("_", " ")}
              {c.auth.secret_set_at
                ? ` · secret set ${new Date(c.auth.secret_set_at).toLocaleDateString()}`
                : ""}
            </span>
          </div>
          <p className="text-sm break-all text-muted-foreground">{c.url}</p>
          {c.server_name && (
            <p className="text-xs text-muted-foreground">
              Server: {c.server_name} {c.server_version ?? ""} · protocol{" "}
              {c.protocol_version ?? "?"}
              {c.discovered_at
                ? ` · tools listed ${new Date(c.discovered_at).toLocaleString()}`
                : ""}
            </p>
          )}
          {c.last_error && (
            <Banner
              tone="warning"
              icon={<AlertTriangle className="size-4" />}
              title={c.last_error}
            />
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              data-testid="mcp-discover"
              disabled={discover.isPending || c.state === "disabled"}
              onClick={() => discover.mutate()}
            >
              <RefreshCw className="size-4" /> {discover.isPending ? "Listing…" : "Discover tools"}
            </Button>
            {c.auth.kind === "oauth" && (
              <Button
                size="sm"
                variant={
                  c.state === "needs_sign_in" || !c.auth.oauth?.signed_in_at ? "default" : "outline"
                }
                data-testid="mcp-sign-in-button"
                disabled={signIn.isPending || c.state === "disabled"}
                onClick={() => signIn.mutate()}
              >
                <LogIn className="size-4" />
                {c.auth.oauth?.signed_in_at ? "Sign in again" : "Sign in"}
              </Button>
            )}
            <Button size="sm" variant="outline" onClick={() => setEditing(true)}>
              Change URL or sign-in
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={toggle.isPending}
              onClick={() => toggle.mutate(c.state === "disabled")}
            >
              <Power className="size-4" /> {c.state === "disabled" ? "Enable" : "Disable"}
            </Button>
            <Button size="sm" variant="outline" onClick={() => setConfirmDelete(true)}>
              <Trash2 className="size-4" /> Disconnect
            </Button>
          </div>
        </CardContent>
      </Card>

      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">
          Tools ({tools.filter((t) => t.state !== "removed").length})
        </h3>
        <Button
          size="sm"
          data-testid="mcp-approve-suggested"
          disabled={ready.length === 0 || approveSuggested.isPending}
          onClick={() => approveSuggested.mutate()}
        >
          <Sparkles className="size-4" /> Approve suggestions ({ready.length})
        </Button>
        {failed > 0 && (
          <Button
            size="sm"
            variant="outline"
            disabled={review.isPending}
            onClick={() => review.mutate()}
          >
            Ask the AI review again ({failed})
          </Button>
        )}
        <Link href="/admin/tools" className="text-xs font-medium text-primary hover:underline">
          Switch approved tools on per client →
        </Link>
      </div>
      <p className="text-xs text-muted-foreground">
        The AI review only suggests. Approve suggestions approves every tool it did not flag;
        flagged tools wait for you. A Read tool can be called by the agent and the copilot while
        they work; a Write tool runs only as a mapped hand-off action.
      </p>
      {tools.length === 0 && (
        <p className="text-sm text-muted-foreground">No tools listed yet: discover them.</p>
      )}
      <div className="flex flex-col gap-2">
        {tools.map((tool) => (
          <ToolCard
            key={`${tool.tool_id}:${tool.contract_sha256}:${tool.state}`}
            tool={tool}
            busy={approve.isPending || decline.isPending}
            onApprove={(draft) => approve.mutate({ tool, draft })}
            onDecline={() => decline.mutate(tool)}
          />
        ))}
      </div>

      {editing && (
        <ServerForm
          open={editing}
          onOpenChange={setEditing}
          existing={c}
          onSaved={() => refresh()}
        />
      )}
      <AlertDialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Disconnect {c.name}?</AlertDialogTitle>
            <AlertDialogDescription>
              Its tools, approvals and switches are deleted and its secrets forgotten. A client
              whose hand-off uses one of its tools must drop that action first.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-white hover:bg-destructive/90"
              disabled={remove.isPending}
              onClick={() => remove.mutate()}
            >
              Disconnect
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

export function McpView() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: KEY, queryFn: () => api.mcpConnections() });
  // Back from an OAuth sign-in: `?signin=ok|failed&connection=<id>&reason=…`.
  const params = useSearchParams();
  const [notice] = useState(() => signInMessage(new URLSearchParams(params.toString())));
  const [chosen, setSelected] = useState<string | null>(() => params.get("connection"));
  const [adding, setAdding] = useState(false);
  useEffect(() => {
    if (params.has("signin")) window.history.replaceState(null, "", "/admin/mcp");
  }, [params]);
  const selected = chosen ?? list.data?.items[0]?.connection_id ?? null;

  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="MCP connections"
        description="Connect any MCP server. Lanyard lists its tools, the AI review suggests how each may be used, and you approve."
        actions={
          <Button data-testid="mcp-add" onClick={() => setAdding(true)}>
            <Plus className="size-4" /> Add server
          </Button>
        }
      />
      {notice && (
        <Banner
          tone={notice.ok ? "info" : "warning"}
          icon={<LogIn className="size-4" />}
          title={notice.text}
          testId="mcp-sign-in-notice"
        />
      )}
      <Tabs defaultValue="servers">
        <TabsList>
          <TabsTrigger value="servers">Servers</TabsTrigger>
          <TabsTrigger value="assistants" data-testid="mcp-tab-assistants">
            Outside assistants
          </TabsTrigger>
        </TabsList>
        <TabsContent value="servers" className="mt-4">
          {list.isPending && <Skeleton className="h-40 w-full" />}
          {list.error && <p className="text-sm text-destructive">{problemText(list.error)}</p>}
          {list.data && (
            <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
              <ConnectionList items={list.data.items} selected={selected} onSelect={setSelected} />
              {selected && list.data.items.some((c) => c.connection_id === selected) ? (
                <ConnectionDetail id={selected} onGone={() => setSelected(null)} />
              ) : (
                <div />
              )}
            </div>
          )}
        </TabsContent>
        <TabsContent value="assistants" className="mt-4">
          <OutsideAssistants />
        </TabsContent>
      </Tabs>
      {adding && (
        <ServerForm
          open={adding}
          onOpenChange={setAdding}
          onSaved={(created) => {
            setSelected(created.connection_id);
            void queryClient.invalidateQueries({ queryKey: KEY });
            if (created.auth.kind === "oauth") {
              toast.success(`${created.name} added. Sign in to list its tools.`);
            } else {
              toast.success(`${created.name} added. Listing its tools…`);
              void api
                .discoverMcp(created.connection_id)
                .then((found) => {
                  if (found.error) toast.error(found.error);
                  void queryClient.invalidateQueries({ queryKey: KEY });
                })
                .catch((error: unknown) => toast.error(problemText(error)));
            }
          }}
        />
      )}
    </section>
  );
}
