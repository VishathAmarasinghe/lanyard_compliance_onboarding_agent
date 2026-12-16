"use client";

// Outside assistants (SPEC-32 section 9): tokens for Lanyard's own read-only MCP server, one per
// client. A token is shown once, with the setup lines for Claude Code, Cursor and any MCP client;
// only its hash is stored. Revoking stops it within a minute (at once when the server hears it).
import type { McpClientTokenCreated } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { snippets } from "@/lib/mcp";

function when(value: string | null | undefined): string {
  return value ? new Date(value).toLocaleString() : "never";
}

async function copy(text: string) {
  await navigator.clipboard.writeText(text);
  toast.success("Copied.");
}

export function OutsideAssistants() {
  const queryClient = useQueryClient();
  const tokens = useQuery({
    queryKey: ["admin", "mcp-tokens"],
    queryFn: () => api.mcpClientTokens(),
  });
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const [clientId, setClientId] = useState("");
  const [label, setLabel] = useState("");
  const [issued, setIssued] = useState<McpClientTokenCreated | null>(null);
  const issue = useMutation({
    mutationFn: () => api.issueMcpClientToken({ client_id: clientId, label: label.trim() }),
    onSuccess: (created) => {
      setIssued(created);
      setLabel("");
      void queryClient.invalidateQueries({ queryKey: ["admin", "mcp-tokens"] });
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api.revokeMcpClientToken(id),
    onSuccess: () => {
      toast.success("Revoked: the token stops working within a minute.");
      void queryClient.invalidateQueries({ queryKey: ["admin", "mcp-tokens"] });
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const names = new Map((clients.data?.items ?? []).map((c) => [c.client_id, c.name]));
  return (
    <div className="flex flex-col gap-4" data-testid="mcp-outside-assistants">
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm">Issue a token</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <p className="text-sm text-muted-foreground">
            An assistant with this token can read the status of one client&apos;s cases and look up
            its policies through Lanyard&apos;s read-only MCP server. It can change nothing.
          </p>
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="flex flex-col gap-1">
              <Label>Client</Label>
              <Select value={clientId} onValueChange={setClientId}>
                <SelectTrigger data-testid="mcp-token-client" className="w-full">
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
            <div className="flex flex-col gap-1 sm:col-span-2">
              <Label htmlFor="mcp-token-label">Label</Label>
              <Input
                id="mcp-token-label"
                data-testid="mcp-token-label"
                placeholder="Lumio HR's Claude"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
              />
            </div>
          </div>
          <Button
            className="self-start"
            data-testid="mcp-token-issue"
            disabled={!clientId || !label.trim() || issue.isPending}
            onClick={() => issue.mutate()}
          >
            <KeyRound className="size-4" /> Issue token
          </Button>
        </CardContent>
      </Card>

      {tokens.isPending && <Skeleton className="h-32 w-full" />}
      {tokens.error && <p className="text-sm text-destructive">{problemText(tokens.error)}</p>}
      {tokens.data && (
        <div className="rounded-xl border bg-card">
          <Table data-testid="mcp-token-table">
            <TableHeader>
              <TableRow>
                <TableHead>Label</TableHead>
                <TableHead>Client</TableHead>
                <TableHead>Issued</TableHead>
                <TableHead>Last used</TableHead>
                <TableHead className="w-28" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {tokens.data.items.length === 0 && (
                <TableRow>
                  <TableCell colSpan={5} className="text-sm text-muted-foreground">
                    No tokens yet.
                  </TableCell>
                </TableRow>
              )}
              {tokens.data.items.map((t) => (
                <TableRow key={t.token_id}>
                  <TableCell>{t.label}</TableCell>
                  <TableCell>{names.get(t.client_id) ?? t.client_id}</TableCell>
                  <TableCell className="text-xs">
                    {when(t.created_at)}
                    {t.created_by ? ` by ${t.created_by}` : ""}
                  </TableCell>
                  <TableCell className="text-xs">{when(t.last_used_at)}</TableCell>
                  <TableCell>
                    {t.revoked_at ? (
                      <span className="text-xs text-muted-foreground">Revoked</span>
                    ) : (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={revoke.isPending}
                        onClick={() => revoke.mutate(t.token_id)}
                      >
                        Revoke
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      <Dialog open={issued !== null} onOpenChange={(open) => !open && setIssued(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>Copy the token now</DialogTitle>
            <DialogDescription>
              It is shown only once; Lanyard keeps a hash. Give it only to the assistant of{" "}
              {issued ? (names.get(issued.client_id) ?? issued.client_id) : ""}.
            </DialogDescription>
          </DialogHeader>
          {issued && (
            <div className="flex flex-col gap-3">
              <div className="flex items-center gap-2">
                <code
                  className="flex-1 overflow-x-auto rounded-md border bg-muted/40 p-2 text-xs"
                  data-testid="mcp-token-value"
                >
                  {issued.token}
                </code>
                <Button size="sm" variant="outline" onClick={() => void copy(issued.token)}>
                  <Copy className="size-4" /> Copy
                </Button>
              </div>
              {snippets(issued.endpoint, issued.token).map((s) => (
                <div key={s.label} className="flex flex-col gap-1">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium">{s.label}</span>
                    <Button size="sm" variant="ghost" onClick={() => void copy(s.text)}>
                      <Copy className="size-4" />
                    </Button>
                  </div>
                  <pre className="overflow-x-auto rounded-md border bg-muted/40 p-2 text-xs whitespace-pre-wrap break-all">
                    {s.text}
                  </pre>
                </div>
              ))}
            </div>
          )}
          <DialogFooter>
            <Button onClick={() => setIssued(null)}>Done</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
