import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Rules" };

export default async function Page() {
  await requireUser("/admin/rules");
  return (
    <ComingSoon title="Rules" spec="SPEC-20">
      Each client's required items, by contract type and version; the screen arrives
    </ComingSoon>
  );
}
