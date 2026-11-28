import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { ReviewView } from "./review-view";

export const metadata: Metadata = { title: "Review" };

export default async function ReviewPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const user = await requireUser(`/cases/${id}/review`);
  return <ReviewView caseId={id} role={user.role} />;
}
