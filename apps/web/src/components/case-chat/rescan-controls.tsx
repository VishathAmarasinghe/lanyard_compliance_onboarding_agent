"use client";

// Rescans on the case page (SPEC-35 section 5): check the whole case again (keeping or
// re-reading every reading) and read one document again. Each asks for a short reason, which
// goes to the audit log. The copilot proposes the same actions as cards; these buttons exist so
// it never does what a person can't. The API refuses them while a run is due, a client is
// deciding, or the case is closed.
import type { CaseDetail, DocumentSummary, UserRole } from "@lanyard/ts-common/contracts";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileSearch, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";

const RESCAN_STATES = new Set(["waiting_on_candidate", "needs_review", "ready"]);
const DECIDERS = new Set<UserRole>(["coordinator", "compliance_lead", "admin"]);

/** Why the case cannot be checked again now, or null when it can. */
export function rescanBlocked(detail: CaseDetail, role: UserRole): string | null {
  if (!DECIDERS.has(role)) return "Your account cannot act on cases.";
  if (detail.state === "checking" || detail.state === "received")
    return "A check is already running.";
  if (detail.state === "client_signoff") return "The client is deciding this case.";
  if (detail.state === "closed") return "The case is closed.";
  if (!RESCAN_STATES.has(detail.state)) return "Not possible right now.";
  if (detail.triage) return "Choose the placement first.";
  if (detail.security_flag && role === "coordinator")
    return "Only the compliance lead decides a frozen case.";
  return null;
}

type Pending =
  { kind: "case"; mode: "recheck" | "reread" } | { kind: "document"; document: DocumentSummary };

function ReasonDialog({
  pending,
  caseId,
  onClose,
}: {
  pending: Pending | null;
  caseId: string;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  const send = useMutation({
    mutationFn: () => {
      if (!pending) throw new Error("nothing to send");
      return pending.kind === "case"
        ? api.rescan(caseId, { mode: pending.mode, reason: reason.trim() })
        : api.rescanDocument(caseId, pending.document.document_id, reason.trim());
    },
    onSuccess: () => {
      toast.success("Sent: the case is checked again in a moment.");
      setReason("");
      onClose();
      void queryClient.invalidateQueries({ queryKey: ["case", caseId] });
    },
    onError: (error) => toast.error(problemText(error)),
  });
  const title =
    pending?.kind === "document"
      ? `Read ${pending.document.filename ?? "this document"} again`
      : pending?.mode === "reread"
        ? "Read every document again"
        : "Check the case again";
  const description =
    pending?.kind === "document"
      ? "Its reading is replaced and the case goes back to Checking; the other readings stay."
      : pending?.mode === "reread"
        ? "Every live document is read again, then the agent, the checks and the gate run."
        : "The agent, the checks and the gate run again with the current readings.";
  return (
    <Dialog open={pending !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent data-testid="rescan-dialog">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <Textarea
          placeholder="Why? (kept in the audit log)"
          value={reason}
          data-testid="rescan-reason"
          onChange={(e) => setReason(e.target.value)}
        />
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            data-testid="rescan-send"
            disabled={reason.trim().length < 3 || send.isPending}
            onClick={() => send.mutate()}
          >
            <RefreshCw /> {pending?.kind === "document" ? "Read again" : "Check again"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function RescanMenu({ detail, role }: { detail: CaseDetail; role: UserRole }) {
  const [pending, setPending] = useState<Pending | null>(null);
  const blocked = rescanBlocked(detail, role);
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="outline"
            disabled={blocked !== null}
            title={blocked ?? undefined}
            data-testid="rescan-menu"
          >
            <RefreshCw /> Check again
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem
            data-testid="rescan-recheck"
            onSelect={() => setPending({ kind: "case", mode: "recheck" })}
          >
            Check again with the current readings
          </DropdownMenuItem>
          <DropdownMenuItem
            data-testid="rescan-reread"
            onSelect={() => setPending({ kind: "case", mode: "reread" })}
          >
            Read every document again
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <ReasonDialog pending={pending} caseId={detail.case_id} onClose={() => setPending(null)} />
    </>
  );
}

export function ReadAgainButton({
  detail,
  role,
  document,
}: {
  detail: CaseDetail;
  role: UserRole;
  document: DocumentSummary | undefined;
}) {
  const [pending, setPending] = useState<Pending | null>(null);
  if (!document) return null;
  const blocked = rescanBlocked(detail, role);
  return (
    <>
      <Button
        size="sm"
        variant="ghost"
        disabled={blocked !== null}
        title={blocked ?? "Read this document again"}
        data-testid="read-again"
        onClick={() => setPending({ kind: "document", document })}
      >
        <FileSearch /> Read again
      </Button>
      <ReasonDialog pending={pending} caseId={detail.case_id} onClose={() => setPending(null)} />
    </>
  );
}
