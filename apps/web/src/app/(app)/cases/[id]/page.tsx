import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { CaseView } from "./case-view";

export const metadata: Metadata = { title: "Case" };

export default async function CasePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const user = await requireUser(`/cases/${id}`);
  return <CaseView caseId={id} role={user.role} />;
}
