import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { ToolsView } from "./tools-view";

export const metadata: Metadata = { title: "Tools" };

export default async function Page() {
  await requireUser("/admin/tools");
  return <ToolsView />;
}
