"use client";

// MCP connections (SPEC-20 commit 5, R20-6; SPEC-19 R19-3; architecture sections 19 and 20).
// Register a server, discover its tools, read each tool's full description, then allow-list tools
// per client with an approval rule. Grants are pinned to the description's hash: when a server
// changes a description, the grant stops working and this screen shows the old and new text side
// by side until an admin approves it again. Descriptions are data from the server, never
// instructions, and they never reach the agent unreviewed.
import type { McpConnectionDetail, McpToolReview } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Plus, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { FieldProblems } from "@/components/admin/json-editor";
import { Banner } from "@/components/case/parts";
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
import { problemsOf } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { canAllow, draftsFor, grantsFrom, reviewKey, type GrantDraft } from "@/lib/mcp";

function Register({ onCreated }: { onCreated: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [credential, setCredential] = useState("");
  const create = useMutation({
    mutationFn: () =>
      api.createMcpConnection({
        name: name.trim(),
        url: url.trim(),
        transport: "streamable_http",
        credential_ref: credential.trim() || null,
      }),
    onSuccess: (created) => {
      toast.success(`${created.name} registered; discover its tools next.`);
      setName("");
      setUrl("");
      setCredential("");
      void queryClient.invalidateQueries({ queryKey: ["admin", "mcp"] });
      onCreated(created.connection_id);
    },
  });
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Register a connection</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-name">Name</Label>
            <Input
              id="mcp-name"
              data-testid="mcp-name"
              placeholder="orbit-tickets"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-url">Server URL (streamable HTTP)</Label>
            <Input
              id="mcp-url"
              data-testid="mcp-url"
              placeholder="http://fake-orbit-mcp:8090/mcp"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-cred">Credential reference (secret://name, never the secret)</Label>
            <Input
              id="mcp-cred"
              data-testid="mcp-credential"
              placeholder="secret://orbit-mcp"
              value={credential}
              onChange={(e) => setCredential(e.target.value)}
            />
          </div>
        </div>
        <FieldProblems problems={create.isError ? problemsOf(create.error) : []} />
        <div>
          <Button
            data-testid="mcp-register"
            disabled={!name.trim() || !url.trim() || create.isPending}
            onClick={() => create.mutate()}
          >
            <Plus /> Register
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function ToolReview({
  tool,
  reviewed,
  onReviewed,
  draft,
  onDraft,
}: {
  tool: McpToolReview;
  reviewed: Set<string>;
  onReviewed: (read: boolean) => void;
  draft: GrantDraft;
  onDraft: (next: GrantDraft) => void;
}) {
  const read = reviewed.has(reviewKey(tool));
  return (
    <div
      className="flex flex-col gap-3 rounded-lg border p-3"
      data-testid={`mcp-tool-${tool.name}`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm">{tool.name}</span>
        {tool.read_only === true ? (
          <ToneBadge tone="success">read-only</ToneBadge>
        ) : (
          <ToneBadge tone="warning">may write</ToneBadge>
        )}
        {tool.changed && <ToneBadge tone="danger">description changed</ToneBadge>}
        <span className="font-mono text-[10px] text-muted-foreground">
          sha256 {tool.description_sha256.slice(0, 12)}…
        </span>
      </div>
      {tool.changed ? (
        <div className="grid gap-2 md:grid-cols-2" data-testid={`mcp-diff-${tool.name}`}>
          <div>
            <p className="mb-1 text-xs font-medium text-muted-foreground">
              Approved before ({tool.pinned_sha256?.slice(0, 12)}…)
            </p>
            <pre className="max-h-64 overflow-auto rounded-md border bg-muted/40 p-2 text-xs whitespace-pre-wrap">
              {tool.pinned_description ?? "(not kept)"}
            </pre>
          </div>
          <div>
            <p className="mb-1 text-xs font-medium text-muted-foreground">The server says now</p>
            <pre className="max-h-64 overflow-auto rounded-md border border-rose-300 bg-rose-50/50 p-2 text-xs whitespace-pre-wrap dark:bg-rose-950/20">
              {tool.description}
            </pre>
          </div>
        </div>
      ) : (
        <pre
          className="max-h-64 overflow-auto rounded-md border bg-muted/40 p-2 text-xs whitespace-pre-wrap"
          data-testid={`mcp-description-${tool.name}`}
        >
          {tool.description || "(no description)"}
        </pre>
      )}
      <div className="flex flex-wrap items-center gap-4 text-sm">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            data-testid={`mcp-read-${tool.name}`}
            checked={read}
            onChange={(e) => onReviewed(e.target.checked)}
          />
          I have read the full description
        </label>
        <label
          className={`flex items-center gap-2 ${canAllow(tool, reviewed) ? "" : "opacity-50"}`}
        >
          <input
            type="checkbox"
            data-testid={`mcp-allow-${tool.name}`}
            disabled={!canAllow(tool, reviewed)}
            checked={draft.allowed}
            onChange={(e) => onDraft({ ...draft, allowed: e.target.checked })}
          />
          Allow for this client
        </label>
        <Select
          value={draft.approval}
          onValueChange={(v) => onDraft({ ...draft, approval: v as GrantDraft["approval"] })}
        >
          <SelectTrigger className="w-48" data-testid={`mcp-approval-${tool.name}`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="approval_required">Approval required</SelectItem>
            <SelectItem value="automatic">Automatic</SelectItem>
          </SelectContent>
        </Select>
      </div>
    </div>
  );
}

function Allowlist({ detail }: { detail: McpConnectionDetail }) {
  const queryClient = useQueryClient();
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const [clientId, setClientId] = useState("");
  const [reviewed, setReviewed] = useState<Set<string>>(new Set());
  const [drafts, setDrafts] = useState<Record<string, GrantDraft>>({});
  const tools = detail.tools ?? [];
  const chosen = clientId || clients.data?.items[0]?.client_id || "";
  const current = { ...draftsFor(tools, chosen), ...drafts };
  const { grants, unread } = grantsFrom(detail.name, tools, current, reviewed);
  const save = useMutation({
    mutationFn: () => api.allowlistMcp(detail.connection_id, { client_id: chosen, tools: grants }),
    onSuccess: (updated) => {
      toast.success(
        `Allow-list saved for ${chosen}; grants are pinned to the descriptions you read.`,
      );
      setDrafts({});
      queryClient.setQueryData(["admin", "mcp", detail.connection_id], updated);
    },
  });
  if (tools.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        Discover the server&apos;s tools to review them.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      {tools.some((t) => t.changed) && (
        <Banner
          tone="danger"
          icon={<AlertTriangle />}
          title="A tool description changed since it was approved"
          testId="mcp-changed-banner"
        >
          Its grants are off until you read the new text and allow it again.
        </Banner>
      )}
      <div className="flex flex-col gap-1">
        <Label>Client</Label>
        <Select
          value={chosen}
          onValueChange={(v) => {
            setClientId(v);
            setDrafts({});
          }}
        >
          <SelectTrigger className="w-56" data-testid="mcp-client">
            <SelectValue placeholder="Choose a client" />
          </SelectTrigger>
          <SelectContent>
            {(clients.data?.items ?? []).map((c) => (
              <SelectItem key={c.client_id} value={c.client_id}>
                {c.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {tools.map((tool) => (
        <ToolReview
          key={tool.name}
          tool={tool}
          reviewed={reviewed}
          onReviewed={(read) =>
            setReviewed((prev) => {
              const next = new Set(prev);
              if (read) next.add(reviewKey(tool));
              else next.delete(reviewKey(tool));
              return next;
            })
          }
          draft={current[tool.name] ?? { allowed: false, approval: "approval_required" }}
          onDraft={(next) => setDrafts((prev) => ({ ...prev, [tool.name]: next }))}
        />
      ))}
      {unread.length > 0 && (
        <p className="text-xs text-amber-700">
          Read the description of {unread.join(", ")} before saving.
        </p>
      )}
      <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
      <div>
        <Button
          data-testid="mcp-save-allowlist"
          disabled={!chosen || unread.length > 0 || save.isPending}
          onClick={() => save.mutate()}
        >
          Save the allow-list for {chosen || "the client"}
        </Button>
      </div>
    </div>
  );
}

function ConnectionDetail({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: ["admin", "mcp", id], queryFn: () => api.mcpConnection(id) });
  const discover = useMutation({
    mutationFn: () => api.discoverMcp(id),
    onSuccess: (found) => {
      toast.success(`${found.tools.length} tools listed.`);
      void queryClient.invalidateQueries({ queryKey: ["admin", "mcp"] });
    },
    onError: (error) => toast.error(problemText(error)),
  });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-60 w-full" />;
  const d = query.data;
  return (
    <Card data-testid="mcp-detail">
      <CardHeader className="pb-2">
        <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
          <span className="font-mono">{d.name}</span>
          <ToneBadge
            tone={
              d.status === "disabled" ? "danger" : d.status === "discovered" ? "success" : "neutral"
            }
          >
            {d.status}
          </ToneBadge>
          <span className="text-xs font-normal text-muted-foreground">{d.url}</span>
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
          <span>
            Credential:{" "}
            {d.credential_ref ? <span className="font-mono">{d.credential_ref}</span> : "none"}
          </span>
          <span>
            Last discovered:{" "}
            {d.discovered_at ? new Date(d.discovered_at).toLocaleString("en-GB") : "never"}
          </span>
          <Button
            size="sm"
            variant="outline"
            data-testid="mcp-discover"
            disabled={discover.isPending}
            onClick={() => discover.mutate()}
          >
            <RefreshCw /> Discover tools
          </Button>
        </div>
        <Allowlist key={`${d.connection_id}-${d.discovered_at ?? ""}`} detail={d} />
      </CardContent>
    </Card>
  );
}

export function McpView() {
  const query = useQuery({ queryKey: ["admin", "mcp"], queryFn: () => api.mcpConnections() });
  const [selected, setSelected] = useState<string | null>(null);
  const chosen = selected ?? query.data?.items[0]?.connection_id ?? null;
  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">MCP connections</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          External tool servers. Read every tool description before allowing it; a changed
          description turns the tool off until you approve it again.
        </p>
      </div>
      <Register onCreated={setSelected} />
      {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
      {query.data && query.data.items.length > 0 && (
        <div className="flex flex-wrap gap-2" data-testid="mcp-connections">
          {query.data.items.map((c) => (
            <Button
              key={c.connection_id}
              size="sm"
              variant={chosen === c.connection_id ? "default" : "outline"}
              onClick={() => setSelected(c.connection_id)}
            >
              {c.name}
            </Button>
          ))}
        </div>
      )}
      {chosen && <ConnectionDetail key={chosen} id={chosen} />}
    </section>
  );
}
