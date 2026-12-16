"use client";

// The case page (SPEC-17 commit 1, R17-2): why the case is where it is. Route and priority with
// time left; the documents with evidence boxes; extracted values with confidence badges; the
// requirement checklist; reasons with their citations; the timeline; every version used; cost and
// tokens per run and in total; failed files; banners; the case record download and a trace link.
// SPEC-35: the Ask drawer (the case copilot), "Check again" and "Read again" on a document.
import type { CaseDetail, UserRole } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, ExternalLink, Gavel, RotateCcw, Sparkles } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { AgentStepsTab } from "@/components/agent-run/agent-run-trail";
import { DocumentViewer, type Highlight } from "@/components/case/document-viewer";
import { AskDrawer } from "@/components/case-chat/ask-drawer";
import { ReadAgainButton, RescanMenu } from "@/components/case-chat/rescan-controls";
import { ClientActionsPanel } from "@/components/case/client-actions";
import { CaseBanners, Checklist, money, ReasonList } from "@/components/case/parts";
import { PageHeader } from "@/components/common/page-header";
import { StateBadge, ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useCaseStream } from "@/hooks/use-case-stream";
import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { STATE_LABEL, startText, timeLeft } from "@/lib/cases";
import { confidenceText, confidenceTone, fieldsOf } from "@/lib/fields";

function Versions({ detail }: { detail: CaseDetail }) {
  const v = detail.versions;
  const rows: [string, string][] = [
    ["Rule set", String(v?.rule_set_version ?? detail.rule_set_version ?? "—")],
    ["Settings", String(v?.settings_version ?? "—")],
    ...Object.entries(v?.model_snapshots ?? {}).map(([k, s]): [string, string] => [
      `Model ${k}`,
      s,
    ]),
    ...Object.entries(v?.prompt_versions ?? {}).map(([k, s]): [string, string] => [
      `Prompt ${k}`,
      `v${s}`,
    ]),
    ...Object.entries(v?.index_versions ?? {}).map(([k, s]): [string, string] => [`Index ${k}`, s]),
    ...Object.entries(v?.policy_versions ?? {}).map(([k, s]): [string, string] => [
      `Policy ${k}`,
      s,
    ]),
    ...Object.entries(v?.tool_versions ?? {}).map(([k, s]): [string, string] => [`Tool ${k}`, s]),
  ];
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm" data-testid="versions">
      {rows.map(([k, value]) => (
        <div key={k} className="contents">
          <dt className="text-muted-foreground">{k}</dt>
          <dd className="font-mono text-xs break-all">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Runs({ detail }: { detail: CaseDetail }) {
  const runs = detail.runs ?? [];
  return (
    <div className="flex flex-col gap-2" data-testid="cost">
      <p className="text-sm">
        Total: <strong>{money(detail.cost?.cost_usd)}</strong> · {detail.cost?.tokens_in ?? 0}{" "}
        tokens in · {detail.cost?.tokens_out ?? 0} out · {detail.cost?.model_calls ?? 0} model calls
      </p>
      {runs.length > 0 && (
        <table className="w-full text-xs">
          <thead className="text-left text-muted-foreground">
            <tr>
              <th className="py-1">Run</th>
              <th>Outcome</th>
              <th>Tokens</th>
              <th>Calls</th>
              <th>Cost</th>
              <th>Time</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.run_id} className="border-t">
                <td className="py-1">{new Date(run.started_at).toLocaleString()}</td>
                <td>
                  {run.outcome ?? "—"}
                  {run.degraded ? " (degraded)" : ""}
                  {run.budget_hit ? ` (budget: ${run.budget_hit})` : ""}
                </td>
                <td>
                  {run.tokens_in} / {run.tokens_out}
                </td>
                <td>
                  {run.model_calls} model, {run.tool_calls} tool
                </td>
                <td>{money(run.cost_usd)}</td>
                <td>{(run.duration_ms / 1000).toFixed(1)}s</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function Reopen({ caseId }: { caseId: string }) {
  const [reason, setReason] = useState("");
  const client = useQueryClient();
  const reopen = useMutation({
    mutationFn: () => api.reopen(caseId, reason),
    onSuccess: () => {
      toast.success("The case is being checked again.");
      void client.invalidateQueries({ queryKey: ["case", caseId] });
    },
    onError: (error) => toast.error(error instanceof ApiError ? error.message : "Not reopened."),
  });
  return (
    <div className="flex flex-col gap-2">
      <Textarea
        placeholder="Why reopen? (kept in the audit log)"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      <Button
        variant="outline"
        disabled={!reason.trim() || reopen.isPending}
        onClick={() => reopen.mutate()}
      >
        <RotateCcw /> Reopen the case
      </Button>
    </div>
  );
}

async function downloadRecord(caseId: string) {
  try {
    const record = await api.caseRecord(caseId);
    const blob = new Blob([JSON.stringify(record, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${caseId}.json`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (error) {
    toast.error(error instanceof ApiError ? error.message : "The record could not be downloaded.");
  }
}

export function CaseView({ caseId, role }: { caseId: string; role: UserRole }) {
  useCaseStream();
  const query = useQuery({
    queryKey: ["case", caseId],
    queryFn: ({ signal }) => api.case(caseId, signal),
  });
  const [selected, setSelected] = useState<string | null>(null);
  const [highlight, setHighlight] = useState<Highlight | null>(null);
  // `?tab=agent` (the Live card's "Open agent steps") opens that tab (SPEC-33).
  const [tab, setTab] = useState(useSearchParams().get("tab") === "agent" ? "agent" : "fields");
  const [asking, setAsking] = useState(false);
  const detail = query.data;
  const fields = useMemo(
    () => (detail?.extractions ?? []).flatMap(fieldsOf),
    [detail?.extractions],
  );

  if (query.isError) {
    return (
      <p className="text-sm text-destructive">
        {query.error instanceof ApiError && query.error.status === 404
          ? "No such case, or it is not one of your clients'."
          : "The case could not be loaded."}
      </p>
    );
  }
  if (!detail) return <Skeleton className="h-96 w-full" />;

  const documents = detail.documents ?? [];
  const current = documents.find((d) => d.document_id === selected) ?? documents[0];
  const docFields = fields.filter((f) => f.documentId === current?.document_id);
  const left = timeLeft(detail.review_due_at);
  const openDocument = (id: string) => {
    const found = documents.find((d) => d.document_id === id || d.file_id === id);
    if (found) setSelected(found.document_id);
  };

  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        mono
        back={{ href: "/inbox", label: "Inbox" }}
        title={detail.case_id}
        badges={
          <>
            <StateBadge state={detail.state} />
            {detail.priority === "urgent" ? (
              <ToneBadge tone="danger">Urgent</ToneBadge>
            ) : (
              <ToneBadge tone="neutral">Normal</ToneBadge>
            )}
            {detail.sender_verified === true && (
              <ToneBadge tone="success">Sender verified</ToneBadge>
            )}
            {detail.sender_verified === false && (
              <ToneBadge tone="warning">Sender not verified</ToneBadge>
            )}
            {detail.final_route && detail.final_route !== detail.state && (
              <span className="text-xs text-muted-foreground">
                route: {STATE_LABEL[detail.final_route]}
              </span>
            )}
          </>
        }
        description={
          <>
            {detail.candidate_name ?? "Unknown candidate"} · {detail.role ?? "role not known"} at{" "}
            {detail.client_name ?? "no client yet"}
            {detail.start_date ? ` · starts ${detail.start_date}` : ""}
            {startText(detail.working_days_to_start)
              ? ` (${startText(detail.working_days_to_start)})`
              : ""}
            {left ? ` · review ${left}` : ""} · lane {detail.lane}
            {detail.closed_reason && (
              <span className="mt-1 block text-foreground">Closed: {detail.closed_reason}</span>
            )}
          </>
        }
        actions={
          <>
            {detail.state === "needs_review" && (
              <Button asChild>
                <Link href={`/cases/${detail.case_id}/review`}>
                  <Gavel /> Review
                </Link>
              </Button>
            )}
            {(detail.pending_approvals ?? 0) > 0 && (
              <Button variant="outline" asChild>
                <Link href={`/approvals?case=${detail.case_id}`}>
                  {detail.pending_approvals} waiting for approval
                </Link>
              </Button>
            )}
            <Button data-testid="ask-case" onClick={() => setAsking(true)}>
              <Sparkles /> Ask
            </Button>
            <RescanMenu detail={detail} role={role} />
            <Button variant="outline" onClick={() => void downloadRecord(detail.case_id)}>
              <Download /> Case record
            </Button>
            {detail.trace_url && (
              <Button variant="ghost" asChild>
                <a href={detail.trace_url} target="_blank" rel="noreferrer noopener">
                  <ExternalLink /> Trace
                </a>
              </Button>
            )}
          </>
        }
      />

      <CaseBanners detail={detail} />

      <div className="grid gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-2">
            <CardTitle>Documents</CardTitle>
            <ReadAgainButton detail={detail} role={role} document={current} />
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <DocumentViewer
              caseId={detail.case_id}
              documents={documents}
              selected={current?.document_id ?? null}
              onSelect={setSelected}
              highlight={highlight}
            />
            {(detail.failed_files ?? []).length > 0 && (
              <div
                className="rounded-lg border border-destructive/40 p-3 text-sm"
                data-testid="failed-files"
              >
                <p className="font-medium">Files that could not be used</p>
                <ul className="mt-1 list-disc pl-5">
                  {(detail.failed_files ?? []).map((f) => (
                    <li key={f.file_id}>
                      {f.filename}: {f.reason.replaceAll("_", " ")}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </CardContent>
        </Card>

        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="fields">Values</TabsTrigger>
            <TabsTrigger value="checklist">Checklist</TabsTrigger>
            <TabsTrigger value="agent">Agent steps</TabsTrigger>
            <TabsTrigger value="reasons">Reasons ({(detail.reasons ?? []).length})</TabsTrigger>
            <TabsTrigger value="history">History</TabsTrigger>
            <TabsTrigger value="handoff" data-testid="tab-handoff">
              Hand-off
            </TabsTrigger>
            <TabsTrigger value="run">Versions and cost</TabsTrigger>
          </TabsList>
          <TabsContent value="fields">
            {docFields.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                Nothing was read from this document yet.
              </p>
            ) : (
              <ul className="divide-y rounded-lg border" data-testid="fields">
                {docFields.map((field) => (
                  <li key={field.path}>
                    <button
                      type="button"
                      data-testid={`field-${field.path}`}
                      onClick={() =>
                        setHighlight({
                          documentId: field.documentId,
                          fileId: field.fileId,
                          page: field.page,
                          bbox: field.bbox,
                          label: field.label,
                        })
                      }
                      className="flex w-full items-start justify-between gap-3 px-3 py-2 text-left text-sm hover:bg-muted/50"
                    >
                      <span>
                        <span className="block text-xs text-muted-foreground">{field.label}</span>
                        <span>{field.value}</span>
                      </span>
                      <ToneBadge tone={confidenceTone(field)}>{confidenceText(field)}</ToneBadge>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </TabsContent>
          <TabsContent value="checklist">
            <Checklist items={detail.items ?? []} />
            {(detail.rtw_checks ?? []).map((check) => (
              <p key={check.checked_at} className="mt-2 text-sm">
                Right-to-work check: {check.result.replaceAll("_", " ")} by{" "}
                {check.method.replaceAll("_", " ")} on{" "}
                {new Date(check.checked_at).toLocaleDateString()} (ref. {check.reference})
              </p>
            ))}
          </TabsContent>
          <TabsContent value="agent" id="agent-steps">
            <AgentStepsTab caseId={detail.case_id} ranAgent={(detail.runs ?? []).length > 0} />
          </TabsContent>
          <TabsContent value="reasons">
            <ReasonList reasons={detail.reasons ?? []} onDocument={openDocument} />
          </TabsContent>
          <TabsContent value="history">
            <ol className="flex flex-col gap-2 border-l pl-4" data-testid="timeline">
              {(detail.timeline ?? []).map((event) => (
                <li key={event.seq} className="text-sm">
                  <p className="text-xs text-muted-foreground">
                    {new Date(event.at).toLocaleString()} · {event.actor}
                    {event.state ? ` · ${STATE_LABEL[event.state]}` : ""}
                  </p>
                  <p>{event.summary}</p>
                </li>
              ))}
            </ol>
          </TabsContent>
          <TabsContent value="handoff">
            <ClientActionsPanel
              caseId={detail.case_id}
              role={role}
              triage={Boolean(detail.triage)}
            />
          </TabsContent>
          <TabsContent value="run" className="flex flex-col gap-4">
            <Versions detail={detail} />
            <Runs detail={detail} />
            {role === "admin" && detail.state === "closed" && <Reopen caseId={detail.case_id} />}
          </TabsContent>
        </Tabs>
      </div>
      <AskDrawer caseId={detail.case_id} role={role} open={asking} onOpenChange={setAsking} />
    </section>
  );
}
