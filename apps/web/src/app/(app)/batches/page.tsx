import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Batches" };

export default async function Page() {
  await requireUser("/batches");
  return (
    <ComingSoon title="Batches" spec="SPEC-19">
      Roster imports and their progress appear here; the screen arrives
    </ComingSoon>
  );
}
