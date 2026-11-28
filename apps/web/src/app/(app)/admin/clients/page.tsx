import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { ClientsView } from "./clients-view";

export const metadata: Metadata = { title: "Clients" };

export default async function Page() {
  await requireUser("/admin/clients");
  return <ClientsView />;
}
