import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "MCP connections" };

export default async function Page() {
  await requireUser("/admin/mcp");
  return (
    <ComingSoon title="MCP connections" spec="SPEC-20">
      Client systems connected over MCP; the screen arrives
    </ComingSoon>
  );
}
