"use client";

// The client sign-off page (SPEC-18 commit 5, R18-6; architecture section 10, flow 4). It shows
// only the case summary and the names of the documents this client may see, never identity
// numbers. Approve moves the case to Ready; reject needs a comment and returns the case to the
// agency's review. The link stops working after one decision.
import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCircle2, FileText, XCircle } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api/client";
import { ApiError, problemText } from "@/lib/api/errors";

function Unusable({ error }: { error: unknown }) {
  const gone = error instanceof ApiError && error.status === 410;
  const invalid = error instanceof ApiError && error.status === 404;
  return (
    <div className="rounded-xl border bg-background p-8" data-testid="signoff-unusable">
      <h1 className="text-xl font-semibold">
        {gone
          ? "This link was already used or has expired"
          : invalid
            ? "This link is not valid"
            : "Something went wrong"}
      </h1>
      <p className="mt-2 text-sm text-muted-foreground">
        {gone || invalid
          ? "Sign-off links work once and for a limited time. If you still need to decide, ask the agency for a new link."
          : problemText(error)}
      </p>
    </div>
  );
}

export function SignoffView({ token }: { token: string }) {
  const [comment, setComment] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const view = useQuery({
    queryKey: ["signoff", token],
    queryFn: () => api.signoff(token),
    retry: false,
  });
  const decide = useMutation({
    mutationFn: (decision: "approve" | "reject") =>
      api.decideSignoff(token, { decision, comment: comment.trim() || null }),
  });

  if (view.isPending) return <Skeleton className="h-96 w-full" />;
  if (view.isError) return <Unusable error={view.error} />;
  if (decide.isSuccess) {
    const approved = decide.data.decision === "approve";
    return (
      <div className="rounded-xl border bg-background p-8" data-testid="signoff-done">
        <h1 className="flex items-center gap-2 text-xl font-semibold">
          {approved ? (
            <CheckCircle2 className="text-emerald-600" />
          ) : (
            <XCircle className="text-rose-600" />
          )}
          {approved
            ? "Thank you, the placement is signed off"
            : "Thank you, the agency will follow up"}
        </h1>
        <p className="mt-2 text-sm text-muted-foreground">
          You can close this page. The link no longer works.
        </p>
      </div>
    );
  }
  const v = view.data;
  const start = new Date(`${v.start_date}T00:00:00Z`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
  const expires = new Date(v.expires_at).toLocaleString("en-GB", {
    dateStyle: "medium",
    timeStyle: "short",
  });
  return (
    <article
      className="flex flex-col gap-6 rounded-xl border bg-background p-8"
      data-testid="signoff-view"
    >
      <header>
        <p className="text-sm text-muted-foreground">{v.client_name} · onboarding sign-off</p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight">{v.candidate_name}</h1>
        <p className="mt-1 text-sm">
          {v.role}, starting {start}
        </p>
      </header>
      <section>
        <h2 className="text-sm font-medium">What the agency checked</h2>
        <ul className="mt-2 divide-y rounded-lg border text-sm" data-testid="signoff-summary">
          {v.summary.map((line) => (
            <li key={line} className="px-3 py-2">
              {line}
            </li>
          ))}
        </ul>
      </section>
      {v.documents.length > 0 && (
        <section>
          <h2 className="text-sm font-medium">Documents on file you may see</h2>
          <ul className="mt-2 flex flex-col gap-1 text-sm">
            {v.documents.map((d) => (
              <li key={d.document_id} className="flex items-center gap-2">
                <FileText className="size-4 text-muted-foreground" />{" "}
                {d.document_type.replaceAll("_", " ")}: {d.filename}
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className="flex flex-col gap-3 border-t pt-4">
        {rejecting && (
          <div className="flex flex-col gap-1">
            <Label htmlFor="signoff-comment">Why do you reject? (required)</Label>
            <Textarea
              id="signoff-comment"
              data-testid="signoff-comment"
              value={comment}
              onChange={(e) => setComment(e.target.value)}
            />
          </div>
        )}
        {decide.isError && <p className="text-sm text-destructive">{problemText(decide.error)}</p>}
        <div className="flex flex-wrap gap-2">
          {!rejecting && (
            <Button
              data-testid="signoff-approve"
              disabled={decide.isPending}
              onClick={() => decide.mutate("approve")}
            >
              Approve the placement
            </Button>
          )}
          {rejecting ? (
            <>
              <Button
                variant="destructive"
                data-testid="signoff-reject"
                disabled={!comment.trim() || decide.isPending}
                onClick={() => decide.mutate("reject")}
              >
                Reject with this comment
              </Button>
              <Button variant="ghost" onClick={() => setRejecting(false)}>
                Back
              </Button>
            </>
          ) : (
            <Button variant="outline" onClick={() => setRejecting(true)}>
              Reject
            </Button>
          )}
        </div>
        <p className="text-xs text-muted-foreground">
          This link works once and expires on {expires}.
        </p>
      </section>
    </article>
  );
}
