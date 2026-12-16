"use client";

// Knowledge (SPEC-20 commit 5, R20-3, R20-4; architecture section 20, ASI06). A policy upload
// takes the same path as any untrusted file: `POST /intake/upload` with `purpose=policy`, the scan
// worker, then ingestion. The list shows scan and ingestion status per version; only active
// versions are searched. The test search shows the ranked chunks with their scores. An active
// client policy version can be drafted into the client's rules (SPEC-36): the draft opens on the
// Rules page, where a person reviews it and saves it through the rules form.
import type { IngestionStatus, KnowledgeDocument, UserRole } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, FileSearch, Sparkles, Trash2, Upload } from "lucide-react";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { toast } from "sonner";

import { FieldProblems } from "@/components/admin/json-editor";
import { PageHeader } from "@/components/common/page-header";
import { PolicyViewer } from "@/components/knowledge/policy-viewer";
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
import { Switch } from "@/components/ui/switch";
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

import { KnowledgeTestDrawer, type ClientOption } from "./knowledge-test-drawer";

const STATUS_TONE: Record<IngestionStatus, "info" | "warning" | "success" | "danger"> = {
  scanning: "info",
  ingesting: "warning",
  ready: "success",
  failed: "danger",
};
const STATUS_TEXT: Record<IngestionStatus, string> = {
  scanning: "Scanning",
  ingesting: "Ingesting",
  ready: "Ready",
  failed: "Failed",
};

/** Scopes to pick from. The compliance lead and admins upload shared policies (SPEC-31). */
function useScopes(withShared: boolean) {
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const scopes = [
    ...(withShared ? [{ value: "shared", label: "Shared (country and agency)" }] : []),
    ...(clients.data?.items ?? []).map((c) => ({ value: c.client_id, label: c.name })),
  ];
  return scopes;
}

function UploadCard({ role }: { role: UserRole }) {
  const queryClient = useQueryClient();
  const scopes = useScopes(role === "compliance_lead" || role === "admin");
  const [scope, setScope] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [version, setVersion] = useState("");
  // Empty: read the date from the document. Filled: used when the document states none.
  const [effectiveDate, setEffectiveDate] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const upload = useMutation({
    mutationFn: () =>
      api.uploadPolicy(scope, file as File, { version: version.trim(), effectiveDate }),
    onSuccess: (result) => {
      const refused = result.files.filter((f) => f.status === "rejected_at_intake");
      if (refused.length)
        toast.error(`${refused[0]?.filename}: ${refused[0]?.reason ?? "refused"}`);
      else toast.success("Uploaded; it is scanned, then ingested.");
      setFile(null);
      setVersion("");
      setEffectiveDate("");
      if (input.current) input.current.value = "";
      void queryClient.invalidateQueries({ queryKey: ["admin", "knowledge"] });
    },
  });
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Upload a policy version</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1">
            <Label>Scope</Label>
            <Select value={scope} onValueChange={setScope}>
              <SelectTrigger className="w-60" data-testid="upload-scope">
                <SelectValue placeholder="Who the policy is for" />
              </SelectTrigger>
              <SelectContent>
                {scopes.map((s) => (
                  <SelectItem key={s.value} value={s.value}>
                    {s.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="policy-file">File (PDF, DOCX or Markdown)</Label>
            <Input
              id="policy-file"
              ref={input}
              type="file"
              data-testid="upload-file"
              accept=".pdf,.docx,.md,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/markdown"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="policy-version">Version</Label>
            <Input
              id="policy-version"
              data-testid="upload-version"
              className="w-28"
              placeholder="1.0"
              value={version}
              onChange={(e) => setVersion(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="policy-effective">Effective from</Label>
            <Input
              id="policy-effective"
              type="date"
              data-testid="upload-effective"
              className="w-40"
              value={effectiveDate}
              onChange={(e) => setEffectiveDate(e.target.value)}
            />
          </div>
          <Button
            data-testid="upload-submit"
            disabled={!scope || !file || upload.isPending}
            onClick={() => upload.mutate()}
          >
            <Upload /> Upload
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">
          Version and effective date are used only when the document does not state its own (a
          &quot;Version:&quot; or &quot;Effective date:&quot; line near the top wins). Leave them
          empty to read them from the document; a policy with neither is refused and says so.
        </p>
        <FieldProblems problems={upload.isError ? problemsOf(upload.error) : []} />
        {upload.isError && problemsOf(upload.error).length === 0 && (
          <p className="text-sm text-destructive">{problemText(upload.error)}</p>
        )}
      </CardContent>
    </Card>
  );
}

/** Why a version cannot be deleted from this row, or null when it can (the API decides the rest:
 * a version a case decision relied on is refused with its reason). */
function deleteBlocker(d: KnowledgeDocument): string | null {
  if (d.status === "scanning" || d.status === "ingesting") return "Wait until it is processed.";
  if (d.active) return "Switch it off first.";
  return null;
}

function DeletePolicy({ doc }: { doc: KnowledgeDocument }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const remove = useMutation({
    mutationFn: () => api.deleteKnowledge(doc.document_id),
    onSuccess: () => {
      toast.success(`${doc.title} ${doc.version} deleted.`);
      setOpen(false);
      void queryClient.invalidateQueries({ queryKey: ["admin", "knowledge"] });
    },
    onError: (error) => {
      setOpen(false);
      toast.error(problemText(error), { duration: 10_000 });
    },
  });
  const blocker = deleteBlocker(doc);
  return (
    <>
      <span title={blocker ?? `Delete ${doc.title} ${doc.version}`}>
        <Button
          size="icon-sm"
          variant="ghost"
          aria-label={`Delete ${doc.title} ${doc.version}`}
          data-testid={`delete-policy-${doc.document_id}`}
          className="text-muted-foreground hover:text-destructive"
          disabled={blocker !== null}
          onClick={() => setOpen(true)}
        >
          <Trash2 />
        </Button>
      </span>
      <AlertDialog open={open} onOpenChange={setOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              Delete {doc.title} {doc.version}?
            </AlertDialogTitle>
            <AlertDialogDescription>
              Its indexed passages are removed from the agent&apos;s search at once, and its
              original file is deleted by the next nightly retention run. This cannot be undone. A
              version that any case decision relied on is kept so the decision stays explainable;
              switch it off instead.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              data-testid="delete-policy-confirm"
              variant="destructive"
              disabled={remove.isPending}
              onClick={(event) => {
                event.preventDefault();
                remove.mutate();
              }}
            >
              {remove.isPending ? "Deleting…" : "Delete version"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

/** Draft the client's rules from one active policy version (SPEC-36), then open the draft. */
function DraftRules({ doc }: { doc: KnowledgeDocument }) {
  const router = useRouter();
  const start = useMutation({
    mutationFn: () => api.startRuleDraft(doc.scope, [doc.document_id]),
    onSuccess: ({ draft_id }) =>
      router.push(
        `/admin/rules?client=${encodeURIComponent(doc.scope)}&draft=${encodeURIComponent(draft_id)}`,
      ),
    onError: (error) => toast.error(problemText(error)),
  });
  if (doc.scope === "shared" || !doc.active || doc.status !== "ready") return null;
  return (
    <Button
      size="sm"
      variant="outline"
      data-testid={`draft-rules-${doc.document_id}`}
      disabled={start.isPending}
      title="Draft this client's rules from this policy; you review and save them on the Rules page"
      onClick={() => start.mutate()}
    >
      <FileSearch /> Draft rules
    </Button>
  );
}

function Versions() {
  const queryClient = useQueryClient();
  const [opened, setOpened] = useState<string | null>(null);
  const query = useQuery({
    queryKey: ["admin", "knowledge"],
    queryFn: () => api.knowledge(),
    refetchInterval: (q) =>
      q.state.data?.items.some((d) => d.status === "scanning" || d.status === "ingesting")
        ? 3_000
        : 30_000,
  });
  const activate = useMutation({
    mutationFn: ({ id, active }: { id: string; active: boolean }) =>
      api.setKnowledgeActive(id, active),
    onSuccess: (doc) => {
      toast.success(`${doc.title} ${doc.version} is ${doc.active ? "active" : "inactive"}.`);
      void queryClient.invalidateQueries({ queryKey: ["admin", "knowledge"] });
    },
    onError: (error) => toast.error(problemText(error)),
  });
  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!query.data) return <Skeleton className="h-40 w-full" />;
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Policy versions</CardTitle>
      </CardHeader>
      <CardContent>
        <Table data-testid="knowledge-table">
          <TableHeader>
            <TableRow>
              <TableHead>Policy</TableHead>
              <TableHead>Version</TableHead>
              <TableHead>Scope</TableHead>
              <TableHead>Effective</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>Active</TableHead>
              <TableHead className="w-48" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.items.map((d) => (
              <TableRow key={d.document_id} data-testid={`knowledge-${d.document_id}`}>
                <TableCell className="font-medium">
                  {d.status === "ready" ? (
                    <button
                      type="button"
                      className="text-left hover:text-primary hover:underline"
                      onClick={() => setOpened(d.document_id)}
                    >
                      {d.title}
                    </button>
                  ) : (
                    d.title
                  )}
                </TableCell>
                <TableCell className="text-xs">{d.version}</TableCell>
                <TableCell className="text-xs">{d.scope}</TableCell>
                <TableCell className="text-xs">{d.effective_date}</TableCell>
                <TableCell>
                  <ToneBadge tone={STATUS_TONE[d.status]}>{STATUS_TEXT[d.status]}</ToneBadge>
                </TableCell>
                <TableCell>
                  <Switch
                    aria-label={`Active: ${d.title} ${d.version}`}
                    checked={d.active}
                    disabled={d.status !== "ready" || activate.isPending}
                    onCheckedChange={(active) => activate.mutate({ id: d.document_id, active })}
                  />
                </TableCell>
                <TableCell>
                  <div className="flex items-center justify-end gap-1">
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid={`open-policy-${d.document_id}`}
                      disabled={d.status !== "ready"}
                      onClick={() => setOpened(d.document_id)}
                    >
                      <Eye /> Open
                    </Button>
                    <DraftRules doc={d} />
                    <DeletePolicy doc={d} />
                  </div>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <PolicyViewer documentId={opened} onClose={() => setOpened(null)} />
      </CardContent>
    </Card>
  );
}

function TestKnowledgeCard({ role, clientIds }: { role: UserRole; clientIds: string[] }) {
  const [open, setOpen] = useState(false);
  const lead = role === "admin" || role === "compliance_lead";
  const clients = useQuery({
    queryKey: ["admin", "clients"],
    queryFn: () => api.clients(),
    enabled: lead,
  });
  // Coordinators have no client list endpoint: their assigned clients, by id.
  const options: ClientOption[] = lead
    ? (clients.data?.items ?? []).map((c) => ({
        client_id: c.client_id,
        name: c.name,
        country: c.country,
      }))
    : clientIds.map((id) => ({ client_id: id, name: id, country: "LK" as const }));
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Sparkles className="size-4 text-primary" /> Test knowledge
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted-foreground">
          Ask the knowledge agent what a client&apos;s policies and rules say, in plain words. It
          answers only from the documents you select, cites every claim, and shows what it did.
        </p>
        <Button data-testid="open-test-knowledge" onClick={() => setOpen(true)}>
          <Sparkles /> Test knowledge
        </Button>
      </CardContent>
      {open && (
        <KnowledgeTestDrawer open={open} onOpenChange={setOpen} role={role} clients={options} />
      )}
    </Card>
  );
}

export function KnowledgeView({ role, clientIds = [] }: { role: UserRole; clientIds?: string[] }) {
  const lead = role === "admin" || role === "compliance_lead";
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Knowledge"
        description="Policy documents the agent cites. Open one to read the original and the passages the agent searches. Uploads are scanned like any untrusted file before ingestion; only active versions are searched."
      />
      <TestKnowledgeCard role={role} clientIds={clientIds} />
      {lead && <UploadCard role={role} />}
      {lead && <Versions />}
    </section>
  );
}
