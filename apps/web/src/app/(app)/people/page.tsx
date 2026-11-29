import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { PeopleView } from "./people-view";

export const metadata: Metadata = { title: "People" };

export default async function Page() {
  const user = await requireUser("/people");
  return <PeopleView role={user.role} clientIds={user.client_ids} />;
}
