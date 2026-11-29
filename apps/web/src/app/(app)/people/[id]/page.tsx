import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { PersonView } from "./person-view";

export const metadata: Metadata = { title: "Person" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  await requireUser(`/people/${id}`);
  return <PersonView personId={id} />;
}
