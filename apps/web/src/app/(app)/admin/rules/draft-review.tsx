// Reviewing a rule draft from policy (SPEC-36, ADR-0055): a full-height side panel with the
// drafted requirements and the clauses they cite (open the clause in the policy viewer), the
// conflicts and policy notes, the changes against the rules in force, the boundary cases the gate
// judged and the past cases that would change, and the agent's trail. "Use this draft" opens it
// in the editor; saving there is the approval. Progress arrives as `rule_draft.changed` frames
// (use-case-stream.ts); a slow poll covers a dropped stream. Rendered by the Rules page's view.
import type {
  DraftCitation,
  DraftRequirement,
  Requirement,
  RuleDraftView,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, FileText, Loader2, Trash2, XCircle } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { StepLines } from "@/components/ai/step-lines";
import { PolicyViewer } from "@/components/knowledge/policy-viewer";
import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import {
  boundaryGroups,
  CHANGE,
  conversions,
  DRAFT_STATUS,
  fieldLabel,
  formRequirements,
  isLive,
  OUTCOME,
  replaySummary,
} from "@/lib/rule-drafts";
import { conditionWords, documentLabel } from "@/lib/rules";

export const when = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "";

export const documentsOf = (view: { documents?: { title: string; version: string }[] }) =>
  (view.documents ?? []).map((d) => `${d.title} ${d.version}`).join(", ");

type Open = (documentId: string, chunkIndex: number | null) => void;

function Citations({ items, onOpen }: { items: DraftCitation[]; onOpen: Open }) {
  return (
    <ul className="mt-2 flex flex-col gap-1 border-l-2 border-primary/20 pl-3">
      {items.map((c) => (
        <li key={`${c.chunk_id}-${c.quotes.join("|")}`} className="text-xs">
          <button
            type="button"
            className="text-left text-primary underline-offset-2 hover:underline disabled:text-muted-foreground disabled:no-underline"
            disabled={!c.document_id}
            onClick={() => c.document_id && onOpen(c.document_id, c.chunk_index ?? null)}
            data-testid="draft-citation"
          >
            {c.clause ? `Section ${c.clause}` : (c.section_path?.at(-1) ?? "Passage")} ·{" "}
            {c.document_title} {c.document_version}
          </button>
          <span className="block text-muted-foreground">
            {c.quotes.map((q) => `“${q}”`).join(" … ")}
          </span>
        </li>
      ))}
    </ul>
  );
}

function RequirementCard({
  draft,
  change,
  failing,
  onOpen,
}: {
  draft: DraftRequirement;
  change: keyof typeof CHANGE | undefined;
  failing: boolean;
  onOpen: Open;
}) {
  const r: Requirement = draft.requirement;
  const words = conditionWords(r);
  return (
    <li className="rounded-xl border bg-card px-4 py-3" data-testid="draft-requirement">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{r.title}</span>
        {change && <ToneBadge tone={CHANGE[change].tone}>{CHANGE[change].label}</ToneBadge>}
        {failing && <ToneBadge tone="danger">Does not behave as written</ToneBadge>}
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        {documentLabel(r.document_type)}
        {(r.contract_types?.length ?? 0) > 0 && <> · {r.contract_types?.join(", ")} only</>}
        {words.length > 0 && <> · {words.join(" · ")}</>}
      </p>
      {conversions(draft).length > 0 && (
        <p className="mt-1 text-xs">Read from the policy: {conversions(draft).join(", ")}</p>
      )}
      {draft.tightens && (
        <p className="mt-1 text-xs">
          Makes the {draft.tightens.layer} item “{draft.tightens.title}” stricter and keeps its ID.
        </p>
      )}
      {draft.rationale && <p className="mt-1 text-xs text-muted-foreground">{draft.rationale}</p>}
      <p className="mt-1 font-mono text-[11px] text-muted-foreground/70">{r.requirement_id}</p>
      <Citations items={draft.citations} onOpen={onOpen} />
    </li>
  );
}

function Requirements({ view, onOpen }: { view: RuleDraftView; onOpen: Open }) {
  const failing = new Set(view.backtest?.failing_requirements ?? []);
  const changes = new Map((view.diff ?? []).map((d) => [d.requirement_id, d.change]));
  const items = view.draft?.requirements ?? [];
  if (!items.length) {
    return (
      <p className="rounded-xl border bg-card px-4 py-6 text-center text-sm text-muted-foreground">
        The policy asks for nothing beyond the rules this client inherits.
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-2">
      {items.map((d) => (
        <RequirementCard
          key={d.requirement.requirement_id}
          draft={d}
          change={changes.get(d.requirement.requirement_id)}
          failing={failing.has(d.requirement.requirement_id)}
          onOpen={onOpen}
        />
      ))}
    </ul>
  );
}

function Notes({ view, onOpen }: { view: RuleDraftView; onOpen: Open }) {
  const conflicts = view.draft?.conflicts ?? [];
  const points = view.draft?.policy_points ?? [];
  return (
    <div className="flex flex-col gap-5">
      <section data-testid="draft-conflicts">
        <h3 className="mb-1 text-sm font-medium">
          Conflicts for you to decide ({conflicts.length})
        </h3>
        <p className="mb-2 text-xs text-muted-foreground">
          What the policy says that the rules cannot or must not follow. The rules in force stay as
          they are; follow these up with the client or by hand.
        </p>
        {conflicts.length === 0 ? (
          <p className="text-sm text-muted-foreground">None.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {conflicts.map((c, i) => (
              <li
                key={i}
                className="rounded-xl border border-warning/40 bg-warning/5 px-4 py-3 text-sm"
              >
                {c.text}
                <Citations items={c.citations ?? []} onOpen={onOpen} />
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h3 className="mb-1 text-sm font-medium">Policy notes ({points.length})</h3>
        <p className="mb-2 text-xs text-muted-foreground">
          Clauses that matter but are not documents to collect. They stay in the policy, where the
          case agent reads them.
        </p>
        {points.length === 0 ? (
          <p className="text-sm text-muted-foreground">None.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {points.map((p, i) => (
              <li key={i} className="rounded-xl border bg-card px-4 py-3 text-sm">
                {p.text}
                <Citations items={p.citations} onOpen={onOpen} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function Changes({ view }: { view: RuleDraftView }) {
  return (
    <div className="overflow-x-auto rounded-xl border bg-card">
      <Table data-testid="draft-diff">
        <TableHeader>
          <TableRow>
            <TableHead>Item</TableHead>
            <TableHead className="w-40">Change</TableHead>
            <TableHead>What changes</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {(view.diff ?? []).map((d) => (
            <TableRow key={`${d.change}-${d.requirement_id}`}>
              <TableCell>
                <span className="block">{d.title}</span>
                <span className="font-mono text-xs text-muted-foreground">{d.requirement_id}</span>
              </TableCell>
              <TableCell>
                <ToneBadge tone={CHANGE[d.change].tone}>{CHANGE[d.change].label}</ToneBadge>
              </TableCell>
              <TableCell className="text-xs">
                {(d.fields ?? []).map((f) => (
                  <span key={f.field} className="block">
                    {fieldLabel(f.field)}: {f.before ?? "—"} → {f.after ?? "—"}
                  </span>
                ))}
                {d.note && <span className="block text-muted-foreground">{d.note}</span>}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function Backtest({ view }: { view: RuleDraftView }) {
  const backtest = view.backtest;
  if (!backtest) return <p className="text-sm text-muted-foreground">No backtest yet.</p>;
  return (
    <div className="flex flex-col gap-5">
      <section>
        <h3 className="mb-1 text-sm font-medium">Boundary cases</h3>
        <p className="mb-2 text-xs text-muted-foreground">
          Synthetic documents at each rule&apos;s edges, judged by the gate&apos;s own code, today
          and with the draft. Every row must give what the policy says.
        </p>
        {(backtest.boundary?.length ?? 0) === 0 ? (
          <p className="text-sm text-muted-foreground">
            The draft adds or changes nothing to test.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-xl border bg-card">
            <Table data-testid="draft-boundary">
              <TableHeader>
                <TableRow>
                  <TableHead>Case</TableHead>
                  <TableHead>Expected</TableHead>
                  <TableHead>Today</TableHead>
                  <TableHead>With the draft</TableHead>
                  <TableHead className="w-10" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {boundaryGroups(backtest.boundary ?? []).flatMap((group) => [
                  <TableRow key={`h-${group.id}`} className="bg-muted/40">
                    <TableCell colSpan={5} className="font-mono text-xs">
                      {group.id}
                    </TableCell>
                  </TableRow>,
                  ...group.rows.map((row) => (
                    <TableRow key={`${group.id}-${row.kind}-${row.case}`}>
                      <TableCell className="text-xs">
                        {row.case}
                        {!row.passed && row.detail && (
                          <span className="block text-muted-foreground">{row.detail}</span>
                        )}
                      </TableCell>
                      <TableCell className="text-xs">{OUTCOME[row.expected].label}</TableCell>
                      <TableCell className="text-xs">{OUTCOME[row.current].label}</TableCell>
                      <TableCell>
                        <ToneBadge tone={OUTCOME[row.draft].tone}>
                          {OUTCOME[row.draft].label}
                        </ToneBadge>
                      </TableCell>
                      <TableCell>
                        {row.passed ? (
                          <CheckCircle2 className="size-4 text-success" aria-label="as written" />
                        ) : (
                          <XCircle
                            className="size-4 text-destructive"
                            aria-label="not as written"
                          />
                        )}
                      </TableCell>
                    </TableRow>
                  )),
                ])}
              </TableBody>
            </Table>
          </div>
        )}
      </section>
      {backtest.replay && (
        <section data-testid="draft-replay">
          <h3 className="mb-1 text-sm font-medium">Past cases</h3>
          <p className="text-sm text-muted-foreground">{replaySummary(view)}</p>
          {(backtest.replay.changes?.length ?? 0) > 0 && (
            <ul className="mt-2 flex flex-col gap-1 text-sm">
              {backtest.replay.changes?.map((c) => (
                <li key={`${c.case_id}-${c.requirement_id}`}>
                  <Link className="font-mono text-primary" href={`/cases/${c.case_id}`}>
                    {c.case_id}
                  </Link>
                  : {c.title} {OUTCOME[c.before].label.toLowerCase()} →{" "}
                  {OUTCOME[c.after].label.toLowerCase()}
                </li>
              ))}
            </ul>
          )}
          {backtest.replay.limited && (
            <p className="mt-1 text-xs text-muted-foreground">{backtest.replay.note}</p>
          )}
        </section>
      )}
    </div>
  );
}

export function DraftReviewSheet({
  draftId,
  clientLatest,
  canUse,
  onUse,
  onClose,
}: {
  draftId: string | null;
  clientLatest: Requirement[] | undefined;
  /** False while another edit is open: using a draft would replace it. */
  canUse: boolean;
  onUse: (requirements: Requirement[], draftId: string, label: string) => void;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [viewer, setViewer] = useState<{ id: string; chunk: number | null } | null>(null);
  const query = useQuery({
    queryKey: ["rule-draft", draftId],
    queryFn: ({ signal }) => api.ruleDraft(draftId!, signal),
    enabled: draftId !== null,
    // The stream refreshes this on every step; the poll covers a dropped stream.
    refetchInterval: (q) => (isLive(q.state.data?.summary.status) ? 4000 : false),
  });
  const discard = useMutation({
    mutationFn: () => api.discardRuleDraft(draftId!),
    onSuccess: (view) => {
      queryClient.setQueryData(["rule-draft", draftId], view);
      void queryClient.invalidateQueries({ queryKey: ["rule-drafts", view.summary.client_id] });
      toast.success("Draft discarded. It stays on record.");
      onClose();
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const view = query.data;
  const summary = view?.summary;
  const live = isLive(summary?.status);
  const conflicts = view?.draft?.conflicts?.length ?? 0;
  const notes = view?.draft?.policy_points?.length ?? 0;
  const steps = (view?.steps ?? []).map((s, i, all) => ({
    key: s.seq,
    label: s.label,
    detail: s.detail,
    running: live && i === all.length - 1,
  }));
  return (
    <Sheet open={draftId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent
        className="flex w-full flex-col gap-0 p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-3xl"
        data-testid="rule-draft-detail"
      >
        <SheetHeader className="border-b px-6 py-4">
          <SheetTitle className="flex flex-wrap items-center gap-2 pr-8">
            Draft from policy
            {summary && (
              <ToneBadge tone={DRAFT_STATUS[summary.status].tone}>
                {DRAFT_STATUS[summary.status].label}
              </ToneBadge>
            )}
          </SheetTitle>
          <SheetDescription>
            {summary
              ? `${documentsOf(summary)} · ${summary.requested_by_name ? `${summary.requested_by_name}, ` : ""}${when(summary.created_at)}`
              : "Loading…"}
          </SheetDescription>
        </SheetHeader>
        <div className="flex-1 overflow-y-auto px-6 py-4">
          {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
          {!view && !query.isError && <Skeleton className="h-64 w-full" />}
          {view && summary && (
            <div className="flex flex-col gap-4">
              {summary.status === "failed" && (
                <p className="text-sm text-destructive" data-testid="draft-error">
                  {summary.error ?? "The draft failed."}
                </p>
              )}
              {summary.status === "saved" && (
                <p className="rounded-lg bg-muted px-3 py-2 text-sm">
                  Saved as client version {summary.saved_version}
                  {summary.saved_by_name ? ` by ${summary.saved_by_name}` : ""}.
                </p>
              )}
              {live && (
                <div className="flex flex-col gap-2">
                  <p className="flex items-center gap-2 text-sm text-muted-foreground">
                    <Loader2 className="size-4 motion-safe:animate-spin" /> Reading the policy and
                    checking each requirement in code…
                  </p>
                  <StepLines steps={steps} live />
                </div>
              )}
              {view.backtest && !view.backtest.boundary_passed && (
                <div
                  className="flex gap-2 rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm"
                  data-testid="draft-flag"
                >
                  <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" />
                  <span>
                    A rule does not behave as written:{" "}
                    {view.backtest.failing_requirements?.join(", ")}. See Backtest before using it.
                  </span>
                </div>
              )}
              {view.draft?.summary && <p className="text-sm">{view.draft.summary}</p>}
              {view.draft && (
                <Tabs defaultValue="requirements">
                  <TabsList className="flex-wrap">
                    <TabsTrigger value="requirements">
                      Requirements ({view.draft.requirements?.length ?? 0})
                    </TabsTrigger>
                    <TabsTrigger value="notes" data-testid="draft-tab-notes">
                      Conflicts and notes ({conflicts + notes})
                    </TabsTrigger>
                    <TabsTrigger value="changes">Changes</TabsTrigger>
                    <TabsTrigger value="backtest">Backtest</TabsTrigger>
                    <TabsTrigger value="trail">What the agent did</TabsTrigger>
                  </TabsList>
                  <TabsContent value="requirements" className="pt-3">
                    <Requirements view={view} onOpen={(id, chunk) => setViewer({ id, chunk })} />
                  </TabsContent>
                  <TabsContent value="notes" className="pt-3">
                    <Notes view={view} onOpen={(id, chunk) => setViewer({ id, chunk })} />
                  </TabsContent>
                  <TabsContent value="changes" className="pt-3">
                    <Changes view={view} />
                  </TabsContent>
                  <TabsContent value="backtest" className="pt-3">
                    <Backtest view={view} />
                  </TabsContent>
                  <TabsContent value="trail" className="pt-3">
                    <StepLines steps={steps} live />
                    <p className="mt-2 text-xs text-muted-foreground">
                      {view.model_calls} model call{view.model_calls === 1 ? "" : "s"}
                      {view.cost_usd != null ? ` · $${view.cost_usd.toFixed(4)}` : ""}
                    </p>
                  </TabsContent>
                </Tabs>
              )}
            </div>
          )}
        </div>
        <SheetFooter className="flex-row flex-wrap items-center justify-end gap-2 border-t px-6 py-3">
          {summary && (summary.status === "ready" || summary.status === "failed") && (
            <Button
              variant="outline"
              className="mr-auto"
              disabled={discard.isPending}
              onClick={() => discard.mutate()}
              data-testid="draft-discard"
            >
              <Trash2 /> Discard
            </Button>
          )}
          <Button variant="ghost" onClick={onClose}>
            Close
          </Button>
          {summary?.status === "ready" && view?.draft && (
            <Button
              data-testid="draft-open-in-form"
              disabled={!canUse}
              title={canUse ? undefined : "Finish or cancel the edit that is open first"}
              onClick={() =>
                onUse(formRequirements(view, clientLatest), summary.draft_id, documentsOf(summary))
              }
            >
              <FileText /> Use this draft
            </Button>
          )}
        </SheetFooter>
        <PolicyViewer
          documentId={viewer?.id ?? null}
          focusChunk={viewer?.chunk ?? null}
          onClose={() => setViewer(null)}
        />
      </SheetContent>
    </Sheet>
  );
}
