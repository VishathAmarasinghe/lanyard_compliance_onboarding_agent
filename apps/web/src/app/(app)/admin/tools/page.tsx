import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Tools" };

export default async function Page() {
  await requireUser("/admin/tools");
  return (
    <ComingSoon title="Tools" spec="SPEC-20">
      The tool registry and per-client switches; the screen arrives
    </ComingSoon>
  );
}
