import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { McpView } from "./mcp-view";

export const metadata: Metadata = { title: "MCP connections" };

export default async function Page() {
  await requireUser("/admin/mcp");
  return <McpView />;
}
