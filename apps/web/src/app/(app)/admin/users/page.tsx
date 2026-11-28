import type { Metadata } from "next";

import { requireUser } from "@/lib/server/session";

import { UsersView } from "./users-view";

export const metadata: Metadata = { title: "Users" };

export default async function Page() {
  const user = await requireUser("/admin/users");
  return <UsersView currentUserId={user.user_id} />;
}
