"use client";

// Knowledge (SPEC-20 commit 5, R20-3, R20-4; architecture section 20, ASI06). A policy upload
// takes the same path as any untrusted file: `POST /intake/upload` with `purpose=policy`, the scan
// worker, then ingestion. The list shows scan and ingestion status per version; only active
// versions are searched. The test search shows the ranked chunks with their scores.
import type {
  ContractType,
  Country,
  IngestionStatus,
  KnowledgeDocument,
  KnowledgeSearchResponse,
  UserRole,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, Search, Trash2, Upload } from "lucide-react";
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
const ANY = "__any";

/** Scopes to pick from. Only the compliance lead uploads shared policies (R20-3); anyone on
 * this screen may search them. */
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
  const scopes = useScopes(role === "compliance_lead");
  const [scope, setScope] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const upload = useMutation({
    mutationFn: () => api.uploadPolicy(scope, file as File),
    onSuccess: (result) => {
      const refused = result.files.filter((f) => f.status === "rejected_at_intake");
      if (refused.length)
        toast.error(`${refused[0]?.filename}: ${refused[0]?.reason ?? "refused"}`);
      else toast.success("Uploaded; it is scanned, then ingested.");
      setFile(null);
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
          <Button
            data-testid="upload-submit"
            disabled={!scope || !file || upload.isPending}
            onClick={() => upload.mutate()}
          >
            <Upload /> Upload
          </Button>
        </div>
        {role !== "compliance_lead" && (
          <p className="text-xs text-muted-foreground">
            Only the compliance lead may upload shared policies.
          </p>
        )}
        <FieldProblems problems={upload.isError ? problemsOf(upload.error) : []} />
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
              <TableHead className="w-32" />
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

function TestSearch() {
  const scopes = useScopes(true);
  const [scope, setScope] = useState("shared");
  const [text, setText] = useState("");
  const [country, setCountry] = useState<string>(ANY);
  const [contractType, setContractType] = useState<string>(ANY);
  const [asOf, setAsOf] = useState("");
  const [result, setResult] = useState<KnowledgeSearchResponse | null>(null);
  const search = useMutation({
    mutationFn: () =>
      api.searchKnowledge({
        scope,
        query: text.trim(),
        country: country === ANY ? null : (country as Country),
        contract_type: contractType === ANY ? null : (contractType as ContractType),
        as_of: asOf || null,
      }),
    onSuccess: setResult,
  });
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Test search</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <form
          className="flex flex-wrap items-end gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (text.trim()) search.mutate();
          }}
        >
          <div className="flex min-w-72 flex-1 flex-col gap-1">
            <Label htmlFor="search-query">Question</Label>
            <Input
              id="search-query"
              data-testid="search-query"
              placeholder="How recent must a police clearance be?"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label>Scope</Label>
            <Select value={scope} onValueChange={setScope}>
              <SelectTrigger className="w-48" data-testid="search-scope">
                <SelectValue />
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
            <Label>Country</Label>
            <Select value={country} onValueChange={setCountry}>
              <SelectTrigger className="w-28">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ANY}>Any</SelectItem>
                <SelectItem value="LK">LK</SelectItem>
                <SelectItem value="GB">GB</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1">
            <Label>Contract type</Label>
            <Select value={contractType} onValueChange={setContractType}>
              <SelectTrigger className="w-36">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ANY}>Any</SelectItem>
                <SelectItem value="contractor">Contractor</SelectItem>
                <SelectItem value="fixed_term">Fixed term</SelectItem>
                <SelectItem value="permanent">Permanent</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="search-asof">In effect on</Label>
            <Input
              id="search-asof"
              type="date"
              value={asOf}
              onChange={(e) => setAsOf(e.target.value)}
            />
          </div>
          <Button
            type="submit"
            data-testid="search-submit"
            disabled={!text.trim() || search.isPending}
          >
            <Search /> Search
          </Button>
        </form>
        <FieldProblems problems={search.isError ? problemsOf(search.error) : []} />
        {result && result.no_rule_found && (
          <p className="text-sm text-warning" data-testid="search-no-rule">
            No rule found: nothing scored high enough to cite.
          </p>
        )}
        {result && (
          <ol className="flex flex-col gap-2" data-testid="search-results">
            {result.chunks.map((c, i) => (
              <li key={c.chunk_id} className="rounded-md border p-3 text-sm">
                <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-semibold">#{i + 1}</span>
                  <ToneBadge tone="info">score {c.score.toFixed(3)}</ToneBadge>
                  <span>
                    {c.document_title} {c.document_version}
                  </span>
                  {c.section_path && c.section_path.length > 0 && (
                    <span className="text-muted-foreground">{c.section_path.join(" › ")}</span>
                  )}
                  {c.clause && <span className="font-mono">§{c.clause}</span>}
                  {c.page && <span className="text-muted-foreground">page {c.page}</span>}
                  <span className="text-muted-foreground">
                    {c.scope} · effective {c.effective_date}
                  </span>
                </div>
                <p className="whitespace-pre-wrap">{c.text}</p>
              </li>
            ))}
          </ol>
        )}
      </CardContent>
    </Card>
  );
}

export function KnowledgeView({ role }: { role: UserRole }) {
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Knowledge"
        description="Policy documents the agent cites. Open one to read the original and the passages the agent searches. Uploads are scanned like any untrusted file before ingestion; only active versions are searched."
      />
      <UploadCard role={role} />
      <Versions />
      <TestSearch />
    </section>
  );
}
