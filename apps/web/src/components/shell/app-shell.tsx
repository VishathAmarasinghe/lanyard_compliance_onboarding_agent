"use client";

// The app shell (SPEC-08 commit 2, redesigned after the Loopwix dashboard): a fixed sidebar with
// the user's navigation (R08-2), a top bar (breadcrumbs, search, live status, theme, avatar menu)
// and the command palette (Ctrl or Cmd + K). The shell is exactly one screen tall and only the
// content column scrolls, so the sidebar and the top bar never move with the page.
import type { CurrentUser } from "@lanyard/ts-common/contracts";
import { useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { AppSidebar } from "@/components/shell/app-sidebar";
import { AppTopbar } from "@/components/shell/app-topbar";
import { navIcon } from "@/components/shell/nav-icons";
import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { useCaseStream } from "@/hooks/use-case-stream";
import { navFor } from "@/lib/access";
import { api } from "@/lib/api/client";

export function AppShell({
  user,
  sidebarOpen,
  children,
}: {
  user: CurrentUser;
  /** The sidebar's last state, from its cookie, so the first render does not jump. */
  sidebarOpen: boolean;
  children: ReactNode;
}) {
  const router = useRouter();
  const status = useCaseStream();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const items = navFor(user.role);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() === "k" && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  async function signOut() {
    try {
      await api.logout();
    } catch {
      toast.error("Could not sign out cleanly; your session will expire on its own.");
    }
    router.replace("/login");
    router.refresh();
  }

  return (
    <SidebarProvider defaultOpen={sidebarOpen} className="h-svh min-h-0 overflow-hidden">
      <AppSidebar user={user} />
      <SidebarInset className="min-h-0 overflow-hidden md:max-h-[calc(100svh-1rem)] md:border">
        <AppTopbar
          user={user}
          status={status}
          onSearch={() => setPaletteOpen(true)}
          onSignOut={() => void signOut()}
        />
        <div className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto" data-scroll-root>
          <main className="w-full px-4 py-6 md:px-8">{children}</main>
        </div>
      </SidebarInset>
      <CommandDialog open={paletteOpen} onOpenChange={setPaletteOpen}>
        <CommandInput placeholder="Go to a page…" />
        <CommandList>
          <CommandEmpty>No such page.</CommandEmpty>
          {(["work", "admin"] as const).map((section) => (
            <CommandGroup key={section} heading={section === "work" ? "Work" : "Admin"}>
              {items
                .filter((item) => item.section === section)
                .map((item) => {
                  const Icon = navIcon(item.href);
                  return (
                    <CommandItem
                      key={item.href}
                      onSelect={() => {
                        setPaletteOpen(false);
                        router.push(item.href);
                      }}
                    >
                      <Icon className="size-4" />
                      {item.label}
                    </CommandItem>
                  );
                })}
            </CommandGroup>
          ))}
        </CommandList>
      </CommandDialog>
    </SidebarProvider>
  );
}
