import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Knowledge" };

export default async function Page() {
  await requireUser("/admin/knowledge");
  return (
    <ComingSoon title="Knowledge" spec="SPEC-20">
      Policy documents, versions and a test search; the screen arrives
    </ComingSoon>
  );
}
