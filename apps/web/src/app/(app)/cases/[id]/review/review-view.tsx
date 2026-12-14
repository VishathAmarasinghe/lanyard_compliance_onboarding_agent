"use client";

// The review screen (SPEC-17 commit 3, R17-3; architecture section 15). It is a security control
// against rubber-stamping (ASI09): one decision card per reason, the document beside the rule
// text, a reason code to reject, a plain list of what the agent could not verify, a degraded
// banner, and no "approve all". Coordinator actions live here too: the UK right-to-work check,
// correcting an extracted value with a reason, choosing the placement for a triage case, and
// naming an unknown document. SPEC-35: the Ask drawer, "Ask about this reason" on each reason,
// and the copilot's suggestion as a chip. A suggestion never pre-selects a decision: only the
// reviewer's click on its card fills that one reason, and the reviewer submits the form.
import type {
  CaseActionProposal,
  CaseDetail,
  CaseReviewDecision,
  DocumentSuggestion,
  DocumentSummary,
  DocumentType,
  Reason,
  RtwMethod,
  RtwResult,
  SupportingKind,
  UserRole,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, MessageCircleQuestion, Pencil, Send, Sparkles, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { DocumentViewer, type Highlight } from "@/components/case/document-viewer";
import { AskDrawer } from "@/components/case-chat/ask-drawer";
import { suggestionsOf, type Suggestion } from "@/components/case-chat/model";
import { Banner, CaseBanners, Citations } from "@/components/case/parts";
import { PageHeader } from "@/components/common/page-header";
import { StateBadge, ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { DOCUMENT_TYPE_LABEL, documentLabel, SUPPORTING_KIND_LABEL } from "@/lib/documents";
import { ApiError } from "@/lib/api/errors";
import { confidenceText, confidenceTone, fieldsOf, type FieldView } from "@/lib/fields";
import {
  canSubmit,
  decided,
  EMPTY,
  problemOf,
  reasonKey,
  REJECT_CODES,
  SYSTEM_CODES,
  VERIFIER_CODES,
  toDecisions,
  type DraftDecision,
} from "@/lib/review";

const DOCUMENT_TYPES: DocumentType[] = [
  "passport",
  "nic",
  "brp",
  "share_code_result",
  "right_to_work_evidence",
  "degree_certificate",
  "police_clearance",
  "signed_nda",
  "background_check_consent",
  "bank_details",
  "offer_contract",
  "emergency_contact",
];

const SUPPORTING_KINDS: SupportingKind[] = [
  "cover_letter",
  "cv",
  "academic_transcript",
  "reference_letter",
  "service_letter",
  "professional_certificate",
  "other",
];

function problemText(error: unknown): string {
  if (error instanceof ApiError) {
    const details = error.problem?.errors?.map((e) => e.message).join("; ");
    return details ? `${error.message} (${details})` : error.message;
  }
  return "Something went wrong; try again.";
}

function useDecision(caseId: string, after?: () => void) {
  const client = useQueryClient();
  return {
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["case", caseId] });
      void client.invalidateQueries({ queryKey: ["cases"] });
      after?.();
    },
    onError: (error: unknown) => toast.error(problemText(error)),
  };
}

function DecisionCard({
  caseId,
  reason,
  index,
  draft,
  onChange,
  onDocument,
  suggestion,
  onAsk,
}: {
  caseId: string;
  reason: Reason;
  index: number;
  draft: DraftDecision;
  onChange: (next: DraftDecision) => void;
  onDocument: (id: string) => void;
  suggestion?: Suggestion;
  onAsk: (question: string) => void;
}) {
  const problem = problemOf(draft);
  const choice = (decision: DraftDecision["decision"], label: string, icon: React.ReactNode) => (
    <Button
      type="button"
      size="sm"
      variant={draft.decision === decision ? "default" : "outline"}
      aria-pressed={draft.decision === decision}
      data-testid={`decide-${index}-${decision}`}
      onClick={() => onChange({ ...draft, decision })}
    >
      {icon} {label}
    </Button>
  );
  return (
    <Card data-testid={`reason-card-${index}`} className={problem ? "" : "border-success/50"}>
      <CardHeader className="pb-2">
        <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
          <span className="font-mono">{reason.code}</span>
          {SYSTEM_CODES.has(reason.code) && <ToneBadge tone="warning">System issue</ToneBadge>}
          {!problem && <ToneBadge tone="success">Decided</ToneBadge>}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <p>{reason.text}</p>
        <Citations reason={reason} onDocument={onDocument} />
        {suggestion && (
          <p
            className="flex items-start gap-1.5 rounded-md bg-brand-tint px-2.5 py-1.5 text-xs"
            data-testid={`copilot-suggestion-${index}`}
          >
            <Sparkles className="mt-0.5 size-3.5 shrink-0 text-primary" />
            <span>
              Copilot suggests: <strong>{suggestion.decision}</strong>
              {suggestion.rejectReasonCode ? ` (${suggestion.rejectReasonCode})` : ""}
              {suggestion.note ? `, ${suggestion.note}` : ""}. A suggestion only; you decide.
            </span>
          </p>
        )}
        <button
          type="button"
          className="flex w-fit items-center gap-1 text-xs text-primary underline-offset-2 hover:underline"
          data-testid={`ask-reason-${index}`}
          onClick={() => onAsk(`Explain reason ${index + 1}: ${reason.code}`)}
        >
          <MessageCircleQuestion className="size-3.5" /> Ask about this reason
        </button>
        {VERIFIER_CODES.has(reason.code) && (
          <Link
            href={`/cases/${encodeURIComponent(caseId)}?tab=agent#second-check`}
            className="text-xs underline"
            data-testid={`second-check-link-${index}`}
          >
            See the second check&apos;s reasoning
          </Link>
        )}
        <div className="flex flex-wrap gap-2">
          {choice("approve", "Approve", <Check />)}
          {choice("edit", "Edit", <Pencil />)}
          {choice("reject", "Reject", <X />)}
        </div>
        {draft.decision === "reject" && (
          <div className="flex flex-col gap-1">
            <Label>Reason for rejecting</Label>
            <Select
              value={draft.rejectReasonCode}
              onValueChange={(v) => onChange({ ...draft, rejectReasonCode: v })}
            >
              <SelectTrigger data-testid={`reject-code-${index}`}>
                <SelectValue placeholder="Choose a reason" />
              </SelectTrigger>
              <SelectContent>
                {REJECT_CODES.map((r) => (
                  <SelectItem key={r.code} value={r.code}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
        {draft.decision !== null && draft.decision !== "approve" && (
          <Textarea
            placeholder={
              draft.decision === "edit" ? "What should change?" : "Anything to add (optional)"
            }
            value={draft.note}
            onChange={(e) => onChange({ ...draft, note: e.target.value })}
            data-testid={`note-${index}`}
          />
        )}
        {problem && draft.decision !== null && <p className="text-xs text-warning">{problem}</p>}
      </CardContent>
    </Card>
  );
}

function NotVerified({ detail }: { detail: CaseDetail }) {
  const items = (detail.items ?? []).filter((i) => i.status !== "satisfied");
  const system = (detail.reasons ?? []).filter((r) => SYSTEM_CODES.has(r.code));
  return (
    <Card data-testid="not-verified">
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">What the agent could not verify</CardTitle>
      </CardHeader>
      <CardContent className="text-sm">
        {items.length === 0 && system.length === 0 ? (
          <p className="text-muted-foreground">Every required item has a verified reading.</p>
        ) : (
          <ul className="list-disc pl-5">
            {items.map((item) => (
              <li key={item.requirement_id}>
                <span className="font-mono text-xs">{item.requirement_id}</span>:{" "}
                {item.status.replaceAll("_", " ")}
              </li>
            ))}
            {system.map((r, i) => (
              <li key={`s${i}`}>{r.text}</li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

function RtwForm({ caseId }: { caseId: string }) {
  const [method, setMethod] = useState<RtwMethod>("online_share_code");
  const [result, setResult] = useState<RtwResult>("permitted");
  const [checkedOn, setCheckedOn] = useState(new Date().toISOString().slice(0, 10));
  const [reference, setReference] = useState("");
  const [followUp, setFollowUp] = useState("");
  const mutation = useMutation({
    mutationFn: () =>
      api.rtwCheck(caseId, {
        method,
        result,
        checked_at: new Date(`${checkedOn}T12:00:00Z`).toISOString(),
        reference,
        follow_up_date: followUp || null,
      }),
    ...useDecision(caseId, () =>
      toast.success("Right-to-work check recorded; the case is checked again."),
    ),
  });
  return (
    <Card data-testid="rtw-form">
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">UK right-to-work check</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm sm:grid-cols-2">
        <p className="text-xs text-muted-foreground sm:col-span-2">
          Record the result of the official check you made. Lanyard never performs the check itself.
        </p>
        <div className="flex flex-col gap-1">
          <Label>Method</Label>
          <Select value={method} onValueChange={(v) => setMethod(v as RtwMethod)}>
            <SelectTrigger data-testid="rtw-method">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="online_share_code">Online check with a share code</SelectItem>
              <SelectItem value="manual_document">Manual document check</SelectItem>
              <SelectItem value="employer_checking_service">Employer Checking Service</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label>Result</Label>
          <Select value={result} onValueChange={(v) => setResult(v as RtwResult)}>
            <SelectTrigger data-testid="rtw-result">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="permitted">Permitted</SelectItem>
              <SelectItem value="permitted_time_limited">Permitted, time-limited</SelectItem>
              <SelectItem value="not_permitted">Not permitted</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="rtw-date">Checked on</Label>
          <Input
            id="rtw-date"
            type="date"
            value={checkedOn}
            onChange={(e) => setCheckedOn(e.target.value)}
          />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="rtw-ref">Reference</Label>
          <Input
            id="rtw-ref"
            data-testid="rtw-reference"
            value={reference}
            onChange={(e) => setReference(e.target.value)}
            placeholder="Check reference or share code"
          />
        </div>
        {result === "permitted_time_limited" && (
          <div className="flex flex-col gap-1">
            <Label htmlFor="rtw-follow">Check again on</Label>
            <Input
              id="rtw-follow"
              type="date"
              value={followUp}
              onChange={(e) => setFollowUp(e.target.value)}
            />
          </div>
        )}
        <div className="sm:col-span-2">
          <Button
            data-testid="rtw-submit"
            disabled={!reference.trim() || mutation.isPending}
            onClick={() => mutation.mutate()}
          >
            Record the check
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function CorrectField({ caseId, field }: { caseId: string; field: FieldView }) {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState(field.raw === null ? "" : String(field.raw));
  const [reason, setReason] = useState("");
  const mutation = useMutation({
    mutationFn: () =>
      api.correct(caseId, {
        document_id: field.documentId,
        field_path: field.path,
        new_value: value.trim() === "" ? null : value.trim(),
        reason,
      }),
    ...useDecision(caseId, () => {
      toast.success(`${field.label} corrected; the checks that use it run again.`);
      setOpen(false);
    }),
  });
  if (!open) {
    return (
      <Button
        size="xs"
        variant="ghost"
        data-testid={`correct-${field.path}`}
        onClick={() => setOpen(true)}
      >
        <Pencil /> Correct
      </Button>
    );
  }
  return (
    <div
      className="mt-2 flex flex-col gap-2 rounded-md border bg-muted/30 p-2"
      data-testid={`correction-${field.path}`}
    >
      <p className="text-xs">
        Was: <span className="font-mono">{field.value}</span>
      </p>
      <Input
        aria-label="New value"
        data-testid="correction-value"
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />
      <Textarea
        aria-label="Reason"
        data-testid="correction-reason"
        placeholder="Why is the reading wrong? (required)"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      <div className="flex gap-2">
        <Button
          size="sm"
          data-testid="correction-save"
          disabled={!reason.trim() || mutation.isPending}
          onClick={() => mutation.mutate()}
        >
          Save the correction
        </Button>
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function Triage({ detail }: { detail: CaseDetail }) {
  const [placement, setPlacement] = useState<string>("");
  const mutation = useMutation({
    mutationFn: () =>
      api.review(detail.case_id, { kind: "assign_placement", placement_id: placement }),
    ...useDecision(detail.case_id, () =>
      toast.success("Placement chosen; the case is checked now."),
    ),
  });
  const options = detail.triage_options ?? [];
  return (
    <Card data-testid="triage-panel">
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Choose the placement</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-2 text-sm">
        {detail.sender_verified === false && (
          <p className="text-warning" data-testid="sender-not-verified">
            Sender could not be verified (SPF/DKIM). Check who really sent this before choosing.
          </p>
        )}
        {options.length === 0 && (
          <p className="text-muted-foreground">No active placement fitted the email.</p>
        )}
        {options.map((o) => (
          <label key={o.placement_id} className="flex items-center gap-2 rounded border px-3 py-2">
            <input
              type="radio"
              name="placement"
              value={o.placement_id}
              checked={placement === o.placement_id}
              onChange={() => setPlacement(o.placement_id)}
            />
            {o.client_name ?? o.client_id}: {o.role ?? "role"} from {o.start_date ?? "?"}
          </label>
        ))}
        <Button
          data-testid="assign-placement"
          disabled={!placement || mutation.isPending}
          onClick={() => mutation.mutate()}
        >
          Continue as this placement
        </Button>
      </CardContent>
    </Card>
  );
}

/** A choice in the type picker: a required-document type (read again with that schema), or a
 * supporting kind (filed, never read again; `other` takes a person's label). SPEC-37. */
type Choice = { type: DocumentType } | { kind: SupportingKind };

function choiceOf(value: string): Choice | null {
  const [what, name] = value.split(":");
  if (what === "type" && name) return { type: name as DocumentType };
  if (what === "kind" && name) return { kind: name as SupportingKind };
  return null;
}

function UnknownDocument({
  caseId,
  document,
  suggestion,
}: {
  caseId: string;
  document: DocumentSummary;
  suggestion: DocumentSuggestion | undefined;
}) {
  const [value, setValue] = useState("");
  const [label, setLabel] = useState("");
  const choice = choiceOf(value);
  const needsLabel = choice !== null && "kind" in choice && choice.kind === "other";
  const trimmed = label.trim();
  const mutation = useMutation({
    mutationFn: (decision: CaseReviewDecision) => api.review(caseId, decision),
    ...useDecision(caseId, () => toast.success("Your answer was sent; the case moves on.")),
  });
  const file = (kind: SupportingKind, text: string | null) =>
    mutation.mutate({
      kind: "file_as_supporting",
      document_id: document.document_id,
      supporting_kind: kind,
      label: kind === "other" ? text : null,
    });
  const submit = () => {
    if (!choice) return;
    if ("type" in choice) {
      mutation.mutate({
        kind: "set_document_type",
        document_id: document.document_id,
        document_type: choice.type,
      });
    } else {
      file(choice.kind, trimmed);
    }
  };
  return (
    <div className="flex flex-col gap-2 rounded-lg border p-2" data-testid="unknown-document">
      <span className="text-xs text-muted-foreground">
        {document.filename} · {documentLabel(document)}
      </span>
      {suggestion && (
        <div className="flex flex-col gap-1 rounded-md bg-muted/40 p-2" data-testid="suggestion">
          <span className="flex flex-wrap items-center gap-2">
            <Sparkles className="size-3.5" />
            <span>
              Suggested: <strong>{suggestion.label}</strong>
            </span>
            {suggestion.sensitive && <ToneBadge tone="warning">Sensitive</ToneBadge>}
          </span>
          <span className="text-xs text-muted-foreground">{suggestion.reason}</span>
          <span className="flex flex-wrap gap-2">
            <Button
              size="sm"
              disabled={mutation.isPending}
              onClick={() =>
                file(suggestion.kind ?? "other", suggestion.kind ? null : suggestion.label)
              }
            >
              File as {suggestion.kind ? SUPPORTING_KIND_LABEL[suggestion.kind] : "supporting"}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={mutation.isPending}
              onClick={() =>
                mutation.mutate({
                  kind: "leave_document_unknown",
                  document_id: document.document_id,
                })
              }
            >
              Leave unknown
            </Button>
          </span>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Select value={value} onValueChange={setValue}>
          <SelectTrigger className="w-64" aria-label="Set type">
            <SelectValue placeholder="Set type…" />
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              <SelectLabel>Required documents (read again)</SelectLabel>
              {DOCUMENT_TYPES.map((t) => (
                <SelectItem key={t} value={`type:${t}`}>
                  {DOCUMENT_TYPE_LABEL[t]}
                </SelectItem>
              ))}
            </SelectGroup>
            <SelectGroup>
              <SelectLabel>Supporting documents (kept on file)</SelectLabel>
              {SUPPORTING_KINDS.map((k) => (
                <SelectItem key={k} value={`kind:${k}`}>
                  {SUPPORTING_KIND_LABEL[k]}
                </SelectItem>
              ))}
            </SelectGroup>
          </SelectContent>
        </Select>
        {needsLabel && (
          <Input
            className="w-56"
            maxLength={60}
            aria-label="What it is"
            placeholder="What it is, e.g. Proof of address"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
          />
        )}
        <Button
          size="sm"
          disabled={!choice || (needsLabel && !trimmed) || mutation.isPending}
          onClick={submit}
        >
          {choice && "kind" in choice ? "File as supporting" : "Read as this type"}
        </Button>
      </div>
    </div>
  );
}

function UnknownDocuments({ detail }: { detail: CaseDetail }) {
  const unknown = (detail.documents ?? []).filter((d) => d.document_type === "unknown");
  if (unknown.length === 0) return null;
  const suggestions = new Map(
    (detail.document_suggestions ?? []).map((s) => [s.document_id, s] as const),
  );
  return (
    <Card data-testid="unknown-documents">
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Name the unknown documents</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-2 text-sm">
        {unknown.map((d) => (
          <UnknownDocument
            key={d.document_id}
            caseId={detail.case_id}
            document={d}
            suggestion={suggestions.get(d.document_id)}
          />
        ))}
      </CardContent>
    </Card>
  );
}

function OtherActions({ detail }: { detail: CaseDetail }) {
  const router = useRouter();
  const [note, setNote] = useState("");
  const [requested, setRequested] = useState<string[]>([]);
  const [rejectCode, setRejectCode] = useState("");
  const done = () => router.push(`/cases/${detail.case_id}`);
  const ask = useMutation({
    mutationFn: () =>
      api.review(detail.case_id, {
        kind: "ask_for_more",
        requirement_ids: requested,
        note: note || null,
      }),
    ...useDecision(detail.case_id, () => {
      toast.success("A request to the candidate was drafted; it waits for approval.");
      done();
    }),
  });
  const withdraw = useMutation({
    mutationFn: () => api.review(detail.case_id, { kind: "withdraw", note: note || null }),
    ...useDecision(detail.case_id, done),
  });
  const reject = useMutation({
    mutationFn: () =>
      api.review(detail.case_id, { kind: "reject", reason_code: rejectCode, note: note || null }),
    ...useDecision(detail.case_id, done),
  });
  const open = (detail.items ?? []).filter((i) => i.status !== "satisfied");
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Other decisions</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        {open.length > 0 && (
          <div className="flex flex-col gap-1">
            <Label>Ask the candidate for</Label>
            {open.map((item) => (
              <label key={item.requirement_id} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={requested.includes(item.requirement_id)}
                  onChange={(e) =>
                    setRequested(
                      e.target.checked
                        ? [...requested, item.requirement_id]
                        : requested.filter((r) => r !== item.requirement_id),
                    )
                  }
                />
                <span className="font-mono text-xs">{item.requirement_id}</span>
              </label>
            ))}
          </div>
        )}
        <Textarea
          placeholder="Note for the draft or the history"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            data-testid="ask-for-more"
            disabled={requested.length === 0 || ask.isPending}
            onClick={() => ask.mutate()}
          >
            <Send /> Ask for more
          </Button>
          <Button variant="outline" disabled={withdraw.isPending} onClick={() => withdraw.mutate()}>
            Candidate withdrew
          </Button>
          <Select value={rejectCode} onValueChange={setRejectCode}>
            <SelectTrigger className="w-56">
              <SelectValue placeholder="Reject the case because…" />
            </SelectTrigger>
            <SelectContent>
              {REJECT_CODES.map((r) => (
                <SelectItem key={r.code} value={r.code}>
                  {r.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            variant="destructive"
            disabled={!rejectCode || reject.isPending}
            onClick={() => reject.mutate()}
          >
            Reject and close
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

export function ReviewView({ caseId, role }: { caseId: string; role: UserRole }) {
  const router = useRouter();
  const query = useQuery({
    queryKey: ["case", caseId],
    queryFn: ({ signal }) => api.case(caseId, signal),
  });
  const [drafts, setDrafts] = useState<Record<string, DraftDecision>>({});
  const [asking, setAsking] = useState(false);
  const [prefill, setPrefill] = useState<{ text: string; nonce: number } | null>(null);
  const chats = useQuery({
    queryKey: ["case-chats", caseId],
    queryFn: ({ signal }) => api.caseChats(caseId, signal),
  });
  const suggestions = useMemo(() => suggestionsOf(chats.data?.items ?? []), [chats.data]);
  const [selected, setSelected] = useState<string | null>(null);
  const [highlight, setHighlight] = useState<Highlight | null>(null);
  const detail = query.data;
  const reasons = useMemo(() => detail?.reasons ?? [], [detail?.reasons]);
  const fields = useMemo(
    () => (detail?.extractions ?? []).flatMap(fieldsOf),
    [detail?.extractions],
  );
  const submit = useMutation({
    mutationFn: () =>
      api.review(caseId, {
        kind: "decide_reasons",
        decisions: toDecisions(
          reasons,
          drafts,
          new Map(
            [...suggestions].map(([i, s]) => [i, { actionId: s.actionId, suggestion: s.decision }]),
          ),
        ),
      }),
    ...useDecision(caseId, () => {
      toast.success("Your decisions were sent; the case moves on in a moment.");
      router.push(`/cases/${caseId}`);
    }),
  });

  if (query.isError) return <p className="text-sm text-destructive">{problemText(query.error)}</p>;
  if (!detail) return <Skeleton className="h-96 w-full" />;
  const documents = detail.documents ?? [];
  const openDocument = (id: string) => {
    const found = documents.find((d) => d.document_id === id || d.file_id === id);
    if (found) setSelected(found.document_id);
  };
  const leadOnly = detail.security_flag && role === "coordinator";
  const askAbout = (text: string) => {
    setPrefill({ text, nonce: Date.now() });
    setAsking(true);
  };
  // A decision card the reviewer confirmed fills that one reason; nothing is submitted.
  const applyDecision = (card: CaseActionProposal) => {
    const action = card.action;
    if (action.kind !== "decide_reason") return;
    const reason = reasons[action.reason_index];
    if (!reason || reason.code !== action.reason_code) {
      toast.error("That reason is no longer in the review packet.");
      return;
    }
    setDrafts((current) => ({
      ...current,
      [reasonKey(reason, action.reason_index)]: {
        decision: action.decision,
        rejectReasonCode: action.reject_reason_code ?? "",
        note: action.note ?? "",
      },
    }));
  };
  const isUk = (detail.placement?.country ?? null) === "GB";
  const reviewable = detail.state === "needs_review" && !detail.triage;

  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        mono
        back={{ href: `/cases/${detail.case_id}`, label: "Back to the case" }}
        title={`Review ${detail.case_id}`}
        badges={<StateBadge state={detail.state} />}
        description={`${detail.candidate_name ?? "Unknown candidate"} · ${detail.role ?? "role not known"} at ${detail.client_name ?? "no client yet"} · decide every reason on its own.`}
        actions={
          <Button data-testid="ask-case" onClick={() => setAsking(true)}>
            <Sparkles /> Ask
          </Button>
        }
      />
      <CaseBanners detail={detail} />
      {leadOnly && (
        <Banner tone="danger" icon={<X />} title="Only the compliance lead may decide this case" />
      )}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="flex flex-col gap-3 lg:sticky lg:top-4 lg:self-start">
          <DocumentViewer
            caseId={detail.case_id}
            documents={documents}
            selected={selected}
            onSelect={setSelected}
            highlight={highlight}
          />
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm">Extracted values</CardTitle>
            </CardHeader>
            <CardContent>
              <ul className="divide-y text-sm">
                {fields
                  .filter(
                    (f) =>
                      !selected ||
                      f.documentId === selected ||
                      !documents.some((d) => d.document_id === selected),
                  )
                  .map((field) => (
                    <li key={`${field.documentId}:${field.path}`} className="py-1.5">
                      <div className="flex items-start justify-between gap-2">
                        <button
                          type="button"
                          className="text-left"
                          data-testid={`field-${field.path}`}
                          onClick={() => {
                            setSelected(field.documentId);
                            setHighlight({
                              documentId: field.documentId,
                              fileId: field.fileId,
                              page: field.page,
                              bbox: field.bbox,
                              label: field.label,
                            });
                          }}
                        >
                          <span className="block text-xs text-muted-foreground">{field.label}</span>
                          {field.value}
                        </button>
                        <span className="flex items-center gap-1">
                          <ToneBadge tone={confidenceTone(field)}>
                            {confidenceText(field)}
                          </ToneBadge>
                          {!leadOnly && detail.state !== "closed" && (
                            <CorrectField caseId={detail.case_id} field={field} />
                          )}
                        </span>
                      </div>
                    </li>
                  ))}
              </ul>
            </CardContent>
          </Card>
        </div>

        <div className="flex flex-col gap-3">
          {detail.triage && <Triage detail={detail} />}
          <UnknownDocuments detail={detail} />
          <NotVerified detail={detail} />
          {isUk && detail.state !== "closed" && <RtwForm caseId={detail.case_id} />}
          {reviewable && !leadOnly && (
            <>
              {reasons.map((reason, index) => (
                <DecisionCard
                  key={reasonKey(reason, index)}
                  caseId={detail.case_id}
                  reason={reason}
                  index={index}
                  draft={drafts[reasonKey(reason, index)] ?? EMPTY}
                  onChange={(next) => setDrafts({ ...drafts, [reasonKey(reason, index)]: next })}
                  onDocument={openDocument}
                  suggestion={suggestions.get(index)}
                  onAsk={askAbout}
                />
              ))}
              <div className="sticky bottom-0 flex items-center justify-between gap-3 rounded-lg border bg-background p-3">
                <span className="text-sm text-muted-foreground" data-testid="decided-count">
                  {decided(reasons, drafts)} of {reasons.length} reasons decided
                </span>
                <Button
                  data-testid="submit-decisions"
                  disabled={!canSubmit(reasons, drafts) || submit.isPending}
                  onClick={() => submit.mutate()}
                >
                  Send decisions
                </Button>
              </div>
              <OtherActions detail={detail} />
            </>
          )}
          {!reviewable && !detail.triage && (
            <p className="text-sm text-muted-foreground">
              This case is not waiting for a review decision right now. You can still record a
              right-to-work check or correct a value.
            </p>
          )}
        </div>
      </div>
      <AskDrawer
        caseId={detail.case_id}
        role={role}
        open={asking}
        onOpenChange={setAsking}
        prefill={prefill}
        onApplyDecision={applyDecision}
      />
    </section>
  );
}
