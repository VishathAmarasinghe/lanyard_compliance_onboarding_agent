import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { LiveView } from "./live-view";

export const metadata: Metadata = { title: "Live" };

export default async function Page() {
  await requireUser("/live");
  return <LiveView />;
}
