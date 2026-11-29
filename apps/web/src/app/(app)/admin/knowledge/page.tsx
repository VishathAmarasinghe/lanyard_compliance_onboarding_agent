import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { KnowledgeView } from "./knowledge-view";

export const metadata: Metadata = { title: "Knowledge" };

export default async function Page() {
  const user = await requireUser("/admin/knowledge");
  return <KnowledgeView role={user.role} clientIds={user.client_ids} />;
}
