import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { InboxTable } from "./inbox-table";

export const metadata: Metadata = { title: "Inbox" };

export default async function InboxPage({
  searchParams,
}: {
  searchParams: Promise<{ denied?: string }>;
}) {
  const user = await requireUser("/inbox");
  const { denied } = await searchParams;
  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Inbox</h1>
        <p className="text-sm text-muted-foreground">Cases that need you, most urgent first.</p>
      </div>
      {denied && (
        <p
          role="status"
          className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900"
        >
          Your role cannot open that page.
        </p>
      )}
      <InboxTable clientIds={user.client_ids} />
    </section>
  );
}
