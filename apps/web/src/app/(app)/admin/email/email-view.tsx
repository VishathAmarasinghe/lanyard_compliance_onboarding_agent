"use client";

// Settings → Email (SPEC-28, ADR-0045). The admin connects the agency's Gmail mailbox with
// Google's own sign-in; Lanyard then reads new email from it and sends replies from it. The page
// shows whether it works now, and offers Check, Reconnect and Disconnect. The stored sign-in is
// never sent to the browser. Google's redirect comes back here with `?mailbox=<outcome>`.
import type { MailboxConnectionView } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Mail, RefreshCw, Unplug } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Banner } from "@/components/case/parts";
import { PageHeader } from "@/components/common/page-header";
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
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { actionsFor, INTAKE, OUTCOMES, outcomeOf, STATUS, warningsFor } from "@/lib/mailbox";

const KEY = ["admin", "mailbox"];

function when(value: string | null | undefined): string {
  if (!value) return "never";
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function Capability({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span className="inline-flex items-center gap-1 text-sm">
      {ok ? (
        <CheckCircle2 className="size-4 text-emerald-600" aria-hidden />
      ) : (
        <AlertTriangle className="size-4 text-amber-600" aria-hidden />
      )}
      {label}
      <span className="sr-only">{ok ? "allowed" : "not allowed"}</span>
    </span>
  );
}

function Mailbox({ view }: { view: MailboxConnectionView }) {
  const queryClient = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const actions = actionsFor(view);
  const status = STATUS[view.status];

  const connect = useMutation({
    mutationFn: () => api.connectMailbox(),
    // Off to Google's consent screen; Google sends the browser back to this page.
    onSuccess: ({ authorize_url }) => window.location.assign(authorize_url),
  });
  const check = useMutation({
    mutationFn: () => api.checkMailbox(),
    onSuccess: (next) => {
      queryClient.setQueryData(KEY, next);
      if (next.status === "connected") toast.success("The mailbox is working.");
      else toast.error("Google no longer accepts Lanyard's access. Reconnect the mailbox.");
    },
  });
  const disconnect = useMutation({
    mutationFn: () => api.disconnectMailbox(),
    onSuccess: (next) => {
      queryClient.setQueryData(KEY, next);
      setConfirm(false);
      toast.success("Mailbox disconnected. Lanyard no longer reads or sends from it.");
    },
  });
  const error = connect.error ?? check.error ?? disconnect.error;

  return (
    <Card data-testid="mailbox-card">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 pb-2">
        <CardTitle className="flex items-center gap-2 text-base">
          <Mail className="size-4" aria-hidden /> Compliance mailbox
        </CardTitle>
        <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {view.status === "not_connected" ? (
          <p className="max-w-2xl text-sm text-muted-foreground">
            Connect the Gmail address candidates and clients write to. You sign in with Google and
            approve two things: reading email, so documents become cases, and sending email, so
            Lanyard can reply from the same address. You can disconnect at any time.
          </p>
        ) : (
          <div className="flex flex-col gap-2">
            <p className="font-mono text-sm" data-testid="mailbox-address">
              {view.email_address}
            </p>
            <div className="flex flex-wrap gap-4">
              <Capability ok={view.can_read ?? false} label="Reads email" />
              <Capability ok={view.can_send ?? false} label="Sends replies" />
            </div>
            <dl className="grid gap-x-6 gap-y-1 text-sm text-muted-foreground sm:grid-cols-2">
              <div>
                <dt className="inline">Connected: </dt>
                <dd className="inline">
                  {when(view.connected_at)}
                  {view.connected_by ? ` by ${view.connected_by}` : ""}
                </dd>
              </div>
              <div>
                <dt className="inline">Last checked: </dt>
                <dd className="inline">{when(view.last_checked_at)}</dd>
              </div>
              <div>
                <dt className="inline">Gmail notifications until: </dt>
                <dd className="inline">{when(view.watch_expires_at)} (renewed daily)</dd>
              </div>
            </dl>
          </div>
        )}

        {view.status === "needs_reconnect" && (
          <Banner
            tone="danger"
            icon={<AlertTriangle className="size-4" />}
            title="This mailbox needs reconnecting"
            testId="mailbox-needs-reconnect"
          >
            {view.last_error ?? "Google no longer accepts Lanyard's access."} Email that arrives
            meanwhile is not lost: it is read when you reconnect.
          </Banner>
        )}
        {warningsFor(view).map((text) => (
          <Banner
            key={text}
            tone="warning"
            icon={<AlertTriangle className="size-4" />}
            title={text}
          />
        ))}
        {!view.oauth_configured && (
          <Banner
            tone="info"
            icon={<AlertTriangle className="size-4" />}
            title="Sign-in with Google is not set up on this server"
          >
            The operator adds GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_REDIRECT_URI, the client secret
            and MAILBOX_TOKEN_KEY (see deploy/README.md, “Connect a mailbox”).
          </Banner>
        )}
        {error && <p className="text-sm text-destructive">{problemText(error)}</p>}

        <div className="flex flex-wrap gap-2">
          {actions.connect && (
            <Button
              data-testid="mailbox-connect"
              disabled={connect.isPending}
              onClick={() => connect.mutate()}
            >
              <Mail /> {connect.isPending ? "Opening Google…" : "Connect Gmail"}
            </Button>
          )}
          {actions.check && (
            <Button
              variant="outline"
              data-testid="mailbox-check"
              disabled={check.isPending}
              onClick={() => check.mutate()}
            >
              <RefreshCw /> {check.isPending ? "Checking…" : "Check connection"}
            </Button>
          )}
          {actions.reconnect && (
            <Button
              variant={view.status === "needs_reconnect" ? "default" : "outline"}
              data-testid="mailbox-reconnect"
              disabled={connect.isPending}
              onClick={() => connect.mutate()}
            >
              <Mail /> Reconnect
            </Button>
          )}
          {actions.disconnect && (
            <Button
              variant="outline"
              className="text-destructive"
              data-testid="mailbox-disconnect"
              onClick={() => setConfirm(true)}
            >
              <Unplug /> Disconnect
            </Button>
          )}
        </div>
      </CardContent>

      <AlertDialog open={confirm} onOpenChange={setConfirm}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Disconnect {view.email_address}?</AlertDialogTitle>
            <AlertDialogDescription>
              Lanyard stops reading new email from this mailbox and stops sending from it. Its
              access is revoked at Google and the stored sign-in is deleted. Cases already opened
              stay as they are. You can connect again at any time.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              data-testid="mailbox-disconnect-confirm"
              className="bg-destructive text-white hover:bg-destructive/90"
              disabled={disconnect.isPending}
              onClick={(event) => {
                event.preventDefault();
                disconnect.mutate();
              }}
            >
              {disconnect.isPending ? "Disconnecting…" : "Disconnect"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  );
}

export function EmailView({ outcome: raw }: { outcome: string | null }) {
  const mailbox = useQuery({ queryKey: KEY, queryFn: () => api.mailbox() });
  const [outcome] = useState(() => outcomeOf(raw));

  useEffect(() => {
    // Show Google's result once; a refresh should not show it again.
    if (raw) window.history.replaceState(null, "", "/admin/email");
  }, [raw]);

  const result = outcome ? OUTCOMES[outcome] : null;
  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Email"
        description="The mailbox Lanyard reads candidates' documents from and sends its replies from."
      />
      {result && (
        <p
          role="status"
          data-testid="mailbox-outcome"
          className={
            result.tone === "success"
              ? "rounded-md border border-emerald-300 bg-emerald-50 px-3 py-2 text-sm text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-100"
              : result.tone === "warning"
                ? "rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-100"
                : "rounded-md border border-rose-300 bg-rose-50 px-3 py-2 text-sm text-rose-900 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-100"
          }
        >
          {result.text}
        </p>
      )}
      {mailbox.isPending && <Skeleton className="h-48 w-full" />}
      {mailbox.error && <p className="text-sm text-destructive">{problemText(mailbox.error)}</p>}
      {mailbox.data && <Mailbox view={mailbox.data} />}
      {mailbox.data && (
        <p className="text-sm text-muted-foreground" data-testid="mailbox-intake">
          How email reaches Lanyard: {INTAKE[mailbox.data.intake_mode]}
        </p>
      )}
    </section>
  );
}
