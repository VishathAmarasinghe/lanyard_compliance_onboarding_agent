import type { Metadata } from "next";

import { ComingSoon } from "@/components/coming-soon";
import { requireUser } from "@/lib/server/session";

export const metadata: Metadata = { title: "Users" };

export default async function Page() {
  await requireUser("/admin/users");
  return (
    <ComingSoon title="Users" spec="SPEC-20">
      Accounts and roles; the screen arrives
    </ComingSoon>
  );
}
