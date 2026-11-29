import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";

import { AppShell } from "@/components/shell/app-shell";
import { getCurrentUser } from "@/lib/server/session";

// The shell needs the user for its navigation. Each page still checks access itself (the
// session DAL), because a layout does not re-render on client-side navigation. The sidebar's
// open or collapsed state comes from its cookie, so the server renders it the way it was left.
export default async function AppLayout({ children }: { children: ReactNode }) {
  const user = await getCurrentUser();
  if (!user) redirect("/login");
  const sidebarOpen = (await cookies()).get("sidebar_state")?.value !== "false";
  return (
    <AppShell user={user} sidebarOpen={sidebarOpen}>
      {children}
    </AppShell>
  );
}
