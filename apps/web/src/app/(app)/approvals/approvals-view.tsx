"use client";

// The approvals queue (SPEC-17 commit 4, R17-4; SPEC-16 R16-4). Outbound actions wait here for a
// person: preview each email, edit it in a sheet, approve or reject with a reason. Drafted
// candidate requests rendered from a template can be batch-approved, but only after every selected
// item's preview has been on screen; sign-off requests and writes to a client's system always
// need their own decision. Per-reason case review is never batched (that is the review screen).
//
// SPEC-30: a decided card leaves the list at once (optimistic), and stays out on refetch while
// the workflow catches up; a 409 (already decided, or replaced by a newer draft) removes it
// quietly with "Already handled".
import type { ApprovalSummary, EmailPurpose } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Eye, Layers, Pencil, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { PageHeader } from "@/components/common/page-header";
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
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { ApiError, problemText } from "@/lib/api/errors";
import {
  ACTION_LABEL,
  APPROVAL_REJECT_CODES,
  canBatch,
  clientsIn,
  decisionProblem,
  pruneSelection,
  PURPOSE_LABEL,
  selectable,
} from "@/lib/approvals";

const ALL = "__all";
const PURPOSES = Object.keys(PURPOSE_LABEL) as EmailPurpose[];

function EmailPreviewBlock({ item }: { item: ApprovalSummary }) {
  const p = item.preview;
  const cc = p?.cc ?? [];
  if (!p) {
    return (
      <p className="text-sm text-muted-foreground">
        {item.summary ?? "No preview for this action."}
      </p>
    );
  }
  return (
    <div
      className="rounded-md border bg-muted/30 p-3 text-sm"
      data-testid={`preview-${item.approval_id}`}
    >
      <p>
        <span className="text-muted-foreground">To:</span> {p.to.join(", ")}
        {cc.length > 0 && (
          <>
            {" "}
            · <span className="text-muted-foreground">Cc:</span> {cc.join(", ")}
          </>
        )}
      </p>
      <p className="font-medium">{p.subject}</p>
      <pre className="mt-2 font-sans text-sm whitespace-pre-wrap">{p.body_text}</pre>
    </div>
  );
}

/** Marks an item as previewed once the reader reached the end of its preview: a sentinel after
 * the preview must scroll into view, so a preview taller than the panel still counts only when
 * it was scrolled through. */
function Seen({
  id,
  onSeen,
  children,
}: {
  id: string;
  onSeen: (id: string) => void;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    if (typeof IntersectionObserver === "undefined") {
      onSeen(id);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          onSeen(id);
          observer.disconnect();
        }
      },
      { threshold: 1 },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [id, onSeen]);
  return (
    <div>
      {children}
      <div ref={ref} aria-hidden className="h-1" data-testid={`seen-${id}`} />
    </div>
  );
}

function useInvalidate() {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: ["approvals"] });
    void client.invalidateQueries({ queryKey: ["cases"] });
  };
}

type Handled = (ids: readonly string[]) => void;

/** Drop decided approvals from every cached list at once, then refetch (SPEC-30). */
function useDrop(onHandled: Handled) {
  const client = useQueryClient();
  const invalidate = useInvalidate();
  return (ids: readonly string[]) => {
    const gone = new Set(ids);
    onHandled(ids);
    client.setQueriesData<{ items: ApprovalSummary[]; next_cursor: string | null }>(
      { queryKey: ["approvals"] },
      (data) =>
        data ? { ...data, items: data.items.filter((i) => !gone.has(i.approval_id)) } : data,
    );
    invalidate();
  };
}

/** A 409 means someone (or a newer draft) already handled it: remove it quietly. */
function handledElsewhere(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409;
}

function EditSheet({
  item,
  onClose,
  onHandled,
}: {
  item: ApprovalSummary | null;
  onClose: () => void;
  onHandled: Handled;
}) {
  const [subject, setSubject] = useState(item?.preview?.subject ?? "");
  const [body, setBody] = useState(item?.preview?.body_text ?? "");
  const [note, setNote] = useState("");
  const drop = useDrop(onHandled);
  const mutation = useMutation({
    mutationFn: () =>
      api.decideApproval(item?.approval_id ?? "", {
        decision: "edit",
        edited_email: { subject: subject.trim(), body_text: body },
        reject_reason_code: null,
        note: note.trim() || null,
      }),
    onSuccess: () => {
      toast.success("The edited email is approved and will be sent once.");
      if (item) drop([item.approval_id]);
      onClose();
    },
    onError: (error) => {
      if (item && handledElsewhere(error)) {
        toast.info("Already handled");
        drop([item.approval_id]);
        onClose();
        return;
      }
      toast.error(problemText(error));
    },
  });
  const problem = decisionProblem("edit", { subject, body, rejectCode: "", note });
  return (
    <Sheet open={item !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="w-full sm:max-w-xl" data-testid="edit-sheet">
        <SheetHeader>
          <SheetTitle>Edit the email</SheetTitle>
          <SheetDescription>
            Recipients cannot be changed. Saving approves the edited email; it is sent once, as you
            wrote it.
          </SheetDescription>
        </SheetHeader>
        <div className="flex flex-col gap-3 px-4">
          <p className="text-sm">
            <span className="text-muted-foreground">To:</span> {item?.preview?.to.join(", ")}
          </p>
          <div className="flex flex-col gap-1">
            <Label htmlFor="edit-subject">Subject</Label>
            <Input
              id="edit-subject"
              data-testid="edit-subject"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="edit-body">Body</Label>
            <Textarea
              id="edit-body"
              data-testid="edit-body"
              className="min-h-72 font-mono text-xs"
              value={body}
              onChange={(e) => setBody(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="edit-note">Note for the history (optional)</Label>
            <Input id="edit-note" value={note} onChange={(e) => setNote(e.target.value)} />
          </div>
          {problem && <p className="text-xs text-warning">{problem}</p>}
        </div>
        <SheetFooter>
          <Button
            data-testid="edit-save"
            disabled={problem !== null || mutation.isPending}
            onClick={() => mutation.mutate()}
          >
            Approve the edited email
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}

function ApprovalCard({
  item,
  selected,
  onSelect,
  onEdit,
  onHandled,
}: {
  item: ApprovalSummary;
  selected: boolean;
  onSelect: (checked: boolean) => void;
  onEdit: () => void;
  onHandled: Handled;
}) {
  const [open, setOpen] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [rejectCode, setRejectCode] = useState("");
  const [note, setNote] = useState("");
  const drop = useDrop(onHandled);
  const decide = useMutation({
    mutationFn: (decision: "approve" | "reject") =>
      api.decideApproval(item.approval_id, {
        decision,
        edited_email: null,
        reject_reason_code: decision === "reject" ? rejectCode : null,
        note: note.trim() || null,
      }),
    onSuccess: (_, decision) => {
      toast.success(
        decision === "approve" ? "Approved; it runs once." : "Rejected; nothing is sent.",
      );
      drop([item.approval_id]);
    },
    onError: (error) => {
      if (handledElsewhere(error)) {
        toast.info("Already handled");
        drop([item.approval_id]);
        return;
      }
      toast.error(problemText(error));
    },
  });
  const canSelect = selectable(item);
  const rejectProblem = decisionProblem("reject", { subject: "", body: "", rejectCode, note });
  return (
    <Card data-testid={`approval-${item.approval_id}`}>
      <CardHeader className="pb-2">
        <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
          <input
            type="checkbox"
            aria-label={
              canSelect ? "Select for batch approval" : "This action needs its own approval"
            }
            title={
              canSelect
                ? "Select for batch approval"
                : "Sign-off requests, client-system writes and free-text emails need their own approval"
            }
            data-testid={`select-${item.approval_id}`}
            disabled={!canSelect}
            checked={selected}
            onChange={(e) => onSelect(e.target.checked)}
          />
          <span>{item.candidate_name ?? "Candidate"}</span>
          <Link
            href={`/cases/${item.case_id}`}
            className="font-mono text-xs text-muted-foreground underline"
          >
            {item.case_id}
          </Link>
          {item.client_id && <ToneBadge tone="neutral">{item.client_id}</ToneBadge>}
          <ToneBadge tone={item.action_type === "send_email" ? "info" : "warning"}>
            {item.email_purpose
              ? PURPOSE_LABEL[item.email_purpose]
              : ACTION_LABEL[item.action_type]}
          </ToneBadge>
          {item.templated && <ToneBadge tone="neutral">From a template</ToneBadge>}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        {item.summary && <p>{item.summary}</p>}
        {open && <EmailPreviewBlock item={item} />}
        <div className="flex flex-wrap gap-2">
          {item.preview && (
            <Button
              size="sm"
              variant="outline"
              data-testid={`toggle-preview-${item.approval_id}`}
              onClick={() => setOpen(!open)}
            >
              <Eye /> {open ? "Hide preview" : "Preview"}
            </Button>
          )}
          {item.action_type === "send_email" && item.preview && (
            <Button
              size="sm"
              variant="outline"
              data-testid={`edit-${item.approval_id}`}
              onClick={onEdit}
            >
              <Pencil /> Edit
            </Button>
          )}
          <Button
            size="sm"
            data-testid={`approve-${item.approval_id}`}
            disabled={decide.isPending || (!!item.preview && !open)}
            title={item.preview && !open ? "Open the preview first" : undefined}
            onClick={() => decide.mutate("approve")}
          >
            <Check /> Approve
          </Button>
          <Button
            size="sm"
            variant="outline"
            data-testid={`reject-${item.approval_id}`}
            onClick={() => setRejecting(!rejecting)}
          >
            <X /> Reject
          </Button>
        </div>
        {rejecting && (
          <div className="flex flex-col gap-2 rounded-md border p-3">
            <Select value={rejectCode} onValueChange={setRejectCode}>
              <SelectTrigger className="w-72" data-testid={`reject-code-${item.approval_id}`}>
                <SelectValue placeholder="Why reject?" />
              </SelectTrigger>
              <SelectContent>
                {APPROVAL_REJECT_CODES.map((r) => (
                  <SelectItem key={r.code} value={r.code}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Textarea
              placeholder="Note (required for Other)"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
            <div>
              <Button
                size="sm"
                variant="destructive"
                disabled={rejectProblem !== null || decide.isPending}
                onClick={() => decide.mutate("reject")}
              >
                Reject this action
              </Button>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function BatchPanel({
  items,
  selected,
  previewed,
  onSeen,
  onDone,
  onHandled,
}: {
  items: ApprovalSummary[];
  selected: Set<string>;
  previewed: Set<string>;
  onSeen: (id: string) => void;
  onDone: () => void;
  onHandled: Handled;
}) {
  const drop = useDrop(onHandled);
  const chosen = items.filter((i) => selected.has(i.approval_id));
  const batch = useMutation({
    mutationFn: () => api.batchApprove([...selected]),
    onSuccess: (result) => {
      toast.success(`${result.approval_ids.length} requests approved; each is sent once.`);
      drop(result.approval_ids);
      onDone();
    },
    onError: (error) => toast.error(problemText(error)),
  });
  if (chosen.length === 0) return null;
  const seen = chosen.filter((i) => previewed.has(i.approval_id)).length;
  const ready = canBatch(items, selected, previewed);
  return (
    <Card data-testid="batch-panel" className="border-sky-300">
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Layers className="size-4" /> Batch approval: read each preview
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div
          className="flex max-h-[28rem] flex-col gap-3 overflow-y-auto pr-1"
          data-testid="batch-previews"
        >
          {chosen.map((item) => (
            <Seen key={item.approval_id} id={item.approval_id} onSeen={onSeen}>
              <p className="mb-1 text-xs text-muted-foreground">
                {item.candidate_name} · {item.case_id}{" "}
                {previewed.has(item.approval_id) ? "· read" : ""}
              </p>
              <EmailPreviewBlock item={item} />
            </Seen>
          ))}
        </div>
        <div className="flex items-center justify-between gap-3">
          <span className="text-sm text-muted-foreground" data-testid="batch-seen">
            {seen} of {chosen.length} previews shown
          </span>
          <Button
            data-testid="batch-approve"
            disabled={!ready || batch.isPending}
            onClick={() => batch.mutate()}
          >
            Approve {chosen.length} requests
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

export function ApprovalsView() {
  const [clientId, setClientId] = useState<string>(ALL);
  const [purpose, setPurpose] = useState<string>(ALL);
  const [previewed, setPreviewed] = useState<Set<string>>(new Set());
  const [editing, setEditing] = useState<ApprovalSummary | null>(null);
  const all = useQuery({ queryKey: ["approvals", "all"], queryFn: () => api.approvals({}) });
  const filters = {
    client_id: clientId === ALL ? null : clientId,
    email_purpose: purpose === ALL ? null : (purpose as EmailPurpose),
  };
  const query = useQuery({
    queryKey: ["approvals", filters],
    queryFn: () => api.approvals(filters),
    refetchInterval: 15_000,
  });
  // Decided in this session: kept off the list until the workflow has caught up (SPEC-30).
  const [handled, setHandled] = useState<ReadonlySet<string>>(new Set());
  const onHandled = useMemo<Handled>(
    () => (ids) =>
      setHandled((current) => {
        const next = new Set(current);
        for (const id of ids) next.add(id);
        return next;
      }),
    [],
  );
  const items = useMemo(
    () => (query.data?.items ?? []).filter((i) => !handled.has(i.approval_id)),
    [query.data, handled],
  );
  const clients = useMemo(() => clientsIn(all.data?.items ?? []), [all.data]);

  // A refresh or a filter change can drop selected items from the queue: only what is still
  // selectable on screen counts as selected.
  const [picked, setSelected] = useState<Set<string>>(new Set());
  const selected = useMemo(() => pruneSelection(items, picked), [items, picked]);

  const onSeen = useMemo(
    () => (id: string) =>
      setPreviewed((current) => (current.has(id) ? current : new Set(current).add(id))),
    [],
  );
  const selectableIds = items.filter(selectable).map((i) => i.approval_id);

  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Approvals"
        description="Outbound actions waiting for you. Preview before you approve; edits are sent exactly as written."
      />
      <div className="flex flex-wrap items-end gap-3 rounded-xl border bg-card px-4 py-3">
        <div className="flex flex-col gap-1">
          <Label>Client</Label>
          <Select value={clientId} onValueChange={setClientId}>
            <SelectTrigger className="w-48" data-testid="filter-client">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All clients</SelectItem>
              {clients.map((c) => (
                <SelectItem key={c} value={c}>
                  {c}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label>Template</Label>
          <Select value={purpose} onValueChange={setPurpose}>
            <SelectTrigger className="w-56" data-testid="filter-purpose">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All templates</SelectItem>
              {PURPOSES.map((p) => (
                <SelectItem key={p} value={p}>
                  {PURPOSE_LABEL[p]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {selectableIds.length > 0 && (
          <Button
            variant="outline"
            data-testid="select-all-batchable"
            onClick={() => setSelected(new Set(selectableIds))}
          >
            Select the {selectableIds.length} batchable requests
          </Button>
        )}
        {selected.size > 0 && (
          <Button variant="ghost" onClick={() => setSelected(new Set())}>
            Clear selection
          </Button>
        )}
      </div>

      {query.isError && <p className="text-sm text-destructive">{problemText(query.error)}</p>}
      {query.isPending && <Skeleton className="h-40 w-full" />}
      {query.data && items.length === 0 && (
        <p
          className="rounded-xl border border-dashed bg-card px-4 py-10 text-center text-sm text-muted-foreground"
          data-testid="approvals-empty"
        >
          Nothing is waiting for approval.
        </p>
      )}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,26rem)]">
        <div className="flex flex-col gap-3" data-testid="approvals-list">
          {items.map((item) => (
            <ApprovalCard
              key={item.approval_id}
              item={item}
              selected={selected.has(item.approval_id)}
              onSelect={(checked) =>
                setSelected((current) => {
                  const next = new Set(current);
                  if (checked) next.add(item.approval_id);
                  else next.delete(item.approval_id);
                  return next;
                })
              }
              onEdit={() => setEditing(item)}
              onHandled={onHandled}
            />
          ))}
        </div>
        <div className="lg:sticky lg:top-4 lg:self-start">
          <BatchPanel
            items={items}
            selected={selected}
            previewed={previewed}
            onSeen={onSeen}
            onDone={() => setSelected(new Set())}
            onHandled={onHandled}
          />
        </div>
      </div>
      <EditSheet
        key={editing?.approval_id ?? "none"}
        item={editing}
        onClose={() => setEditing(null)}
        onHandled={onHandled}
      />
    </section>
  );
}
