import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { RulesView } from "./rules-view";

export const metadata: Metadata = { title: "Rules" };

export default async function Page() {
  await requireUser("/admin/rules");
  return <RulesView />;
}
