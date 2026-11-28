import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { BatchView } from "./batch-view";

export const metadata: Metadata = { title: "Batch" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  await requireUser(`/batches/${id}`);
  return <BatchView batchId={id} />;
}
