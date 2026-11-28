import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { ApprovalsView } from "./approvals-view";

export const metadata: Metadata = { title: "Approvals" };

export default async function Page() {
  await requireUser("/approvals");
  return <ApprovalsView />;
}
