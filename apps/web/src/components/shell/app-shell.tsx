"use client";

// The app shell (SPEC-08 commit 2): navigation for the user's role (R08-2), the user menu, the
// command palette (Ctrl or Cmd + K) and the live-update indicator.
import type { CurrentUser } from "@lanyard/ts-common/contracts";
import { cn } from "cn";
import { LogOut, Radio } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useCaseStream, type StreamStatus } from "@/hooks/use-case-stream";
import { navFor } from "@/lib/access";
import { api } from "@/lib/api/client";

const ROLE_LABEL: Record<CurrentUser["role"], string> = {
  coordinator: "Coordinator",
  compliance_lead: "Compliance lead",
  admin: "Admin",
};

function LiveIndicator({ status }: { status: StreamStatus }) {
  const label = status === "live" ? "Live" : status === "connecting" ? "Connecting" : "Offline";
  return (
    <span
      className="flex items-center gap-1.5 text-xs text-muted-foreground"
      data-testid="live-status"
    >
      <Radio
        className={cn("size-3.5", status === "live" ? "text-emerald-600" : "text-muted-foreground")}
      />
      {label}
    </span>
  );
}

export function AppShell({ user, children }: { user: CurrentUser; children: ReactNode }) {
  const pathname = usePathname();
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

  const section = (name: "work" | "admin") => items.filter((item) => item.section === name);

  return (
    <div className="flex min-h-dvh">
      <aside className="hidden w-60 shrink-0 flex-col border-r bg-sidebar px-3 py-4 md:flex">
        <Link href="/inbox" className="mb-6 px-2 text-lg font-semibold tracking-tight">
          Lanyard
        </Link>
        <nav aria-label="Main" className="flex flex-col gap-4 text-sm">
          {(["work", "admin"] as const).map((name) =>
            section(name).length === 0 ? null : (
              <div key={name} className="flex flex-col gap-0.5">
                {name === "admin" && (
                  <span className="px-2 pb-1 text-xs font-medium uppercase text-muted-foreground">
                    Admin
                  </span>
                )}
                {section(name).map((item) => (
                  <Link
                    key={item.href}
                    href={item.href}
                    aria-current={pathname.startsWith(item.href) ? "page" : undefined}
                    className={cn(
                      "rounded-md px-2 py-1.5 hover:bg-sidebar-accent",
                      pathname.startsWith(item.href) && "bg-sidebar-accent font-medium",
                    )}
                  >
                    {item.label}
                  </Link>
                ))}
              </div>
            ),
          )}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 items-center justify-between gap-4 border-b px-6">
          <button
            type="button"
            onClick={() => setPaletteOpen(true)}
            className="rounded-md border px-3 py-1.5 text-left text-sm text-muted-foreground hover:bg-muted"
          >
            Go to… <kbd className="ml-6 text-xs">⌘K</kbd>
          </button>
          <div className="flex items-center gap-4">
            <LiveIndicator status={status} />
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="sm" data-testid="user-menu">
                  {user.display_name}
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-56">
                <DropdownMenuLabel className="flex flex-col">
                  <span>{user.display_name}</span>
                  <span className="text-xs font-normal text-muted-foreground">
                    {ROLE_LABEL[user.role]}
                  </span>
                </DropdownMenuLabel>
                <DropdownMenuSeparator />
                <DropdownMenuItem onSelect={() => void signOut()} data-testid="sign-out">
                  <LogOut className="size-4" /> Sign out
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </header>
        <main className="flex-1 px-6 py-6">{children}</main>
      </div>
      <CommandDialog open={paletteOpen} onOpenChange={setPaletteOpen}>
        <CommandInput placeholder="Go to a page…" />
        <CommandList>
          <CommandEmpty>No such page.</CommandEmpty>
          <CommandGroup heading="Pages">
            {items.map((item) => (
              <CommandItem
                key={item.href}
                onSelect={() => {
                  setPaletteOpen(false);
                  router.push(item.href);
                }}
              >
                {item.label}
              </CommandItem>
            ))}
          </CommandGroup>
        </CommandList>
      </CommandDialog>
    </div>
  );
}
