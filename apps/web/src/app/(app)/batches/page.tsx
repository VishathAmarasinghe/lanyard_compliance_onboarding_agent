import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { BatchesView } from "./batches-view";

export const metadata: Metadata = { title: "Batches" };

export default async function Page() {
  await requireUser("/batches");
  return <BatchesView />;
}
