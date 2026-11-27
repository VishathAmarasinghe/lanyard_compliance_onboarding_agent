import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Case" };

export default async function CasePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  await requireUser(`/cases/${id}`);
  return (
    <ComingSoon title={`Case ${id}`} spec="SPEC-17">
      The timeline, documents, evidence and reasons for this case appear here; the screen arrives
    </ComingSoon>
  );
}
