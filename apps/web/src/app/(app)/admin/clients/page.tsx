import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Clients" };

export default async function Page() {
  await requireUser("/admin/clients");
  return (
    <ComingSoon title="Clients" spec="SPEC-20">
      Automation switch, thresholds, timers and approval rules; the screen arrives
    </ComingSoon>
  );
}
