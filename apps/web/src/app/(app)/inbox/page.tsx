import type { Metadata } from "next";

import { PageHeader } from "@/components/common/page-header";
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
      <PageHeader
        title="Inbox"
        description="Cases that need you: most urgent first, or newest first."
      />
      {denied && (
        <p
          role="status"
          className="rounded-md border border-warning/40 bg-warning-tint px-3 py-2 text-sm text-foreground"
        >
          Your role cannot open that page.
        </p>
      )}
      <InboxTable clientIds={user.client_ids} />
    </section>
  );
}
