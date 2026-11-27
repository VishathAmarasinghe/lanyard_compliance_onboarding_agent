import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Approvals" };

export default async function Page() {
  await requireUser("/approvals");
  return (
    <ComingSoon title="Approvals" spec="SPEC-16 and SPEC-17">
      Outbound emails waiting for your approval appear here; the screen arrives
    </ComingSoon>
  );
}
