import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { EmailView } from "./email-view";

export const metadata: Metadata = { title: "Email" };

export default async function Page({
  searchParams,
}: {
  searchParams: Promise<{ mailbox?: string }>;
}) {
  await requireUser("/admin/email");
  const { mailbox } = await searchParams;
  return <EmailView outcome={mailbox ?? null} />;
}
