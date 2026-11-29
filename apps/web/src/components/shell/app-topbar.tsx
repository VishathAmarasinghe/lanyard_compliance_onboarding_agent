// The top bar (as in the Loopwix dashboard): the sidebar toggle and breadcrumbs on the left; on the
// right the page search (⌘K), the live-update status, the light/dark switch and the user's avatar
// menu (name, role, email, theme, sign out). Rendered by the client shell (app-shell.tsx), so it
// needs no "use client" of its own and may take function props.
import type { CurrentUser } from "@lanyard/ts-common/contracts";
import { cn } from "cn";
import { LogOut, Monitor, Moon, Search, Sun } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTheme } from "next-themes";
import { Fragment, useSyncExternalStore } from "react";

import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Separator } from "@/components/ui/separator";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { StreamStatus } from "@/hooks/use-case-stream";
import { breadcrumbsFor } from "@/lib/access";

export const ROLE_LABEL: Record<CurrentUser["role"], string> = {
  coordinator: "Coordinator",
  compliance_lead: "Compliance lead",
  admin: "Admin",
};

export function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return `${parts[0]![0]}${parts.at(-1)![0]}`.toUpperCase();
  return (parts[0] ?? "?").slice(0, 2).toUpperCase();
}

function LiveStatus({ status }: { status: StreamStatus }) {
  const label = status === "live" ? "Live" : status === "connecting" ? "Connecting" : "Offline";
  const help =
    status === "live"
      ? "Case changes appear here as they happen."
      : status === "connecting"
        ? "Reconnecting to live updates…"
        : "Live updates are paused; the page refreshes when they return.";
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          data-testid="live-status"
          className={cn(
            "hidden items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium sm:inline-flex",
            status === "live"
              ? "border-success/30 bg-success-tint text-success"
              : status === "connecting"
                ? "border-warning/30 bg-warning-tint text-warning"
                : "bg-muted text-muted-foreground",
          )}
        >
          <span className="relative flex size-2">
            {status === "live" && (
              <span className="absolute inline-flex size-full animate-ping rounded-full bg-success opacity-60" />
            )}
            <span
              className={cn(
                "relative inline-flex size-2 rounded-full",
                status === "live"
                  ? "bg-success"
                  : status === "connecting"
                    ? "bg-warning"
                    : "bg-muted-foreground",
              )}
            />
          </span>
          {label}
        </span>
      </TooltipTrigger>
      <TooltipContent>{help}</TooltipContent>
    </Tooltip>
  );
}

const noSubscribe = () => () => undefined;

function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();
  // The theme is only known in the browser: the server render and hydration show the dark
  // button, then the real one (no setState in an effect).
  const mounted = useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  const dark = mounted && resolvedTheme === "dark";
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant="ghost"
          size="icon"
          className="size-8"
          aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
          onClick={() => setTheme(dark ? "light" : "dark")}
        >
          {dark ? <Sun className="size-4" /> : <Moon className="size-4" />}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{dark ? "Light theme" : "Dark theme"}</TooltipContent>
    </Tooltip>
  );
}

function UserMenu({ user, onSignOut }: { user: CurrentUser; onSignOut: () => void }) {
  const { theme, setTheme } = useTheme();
  const initials = initialsOf(user.display_name);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          data-testid="user-menu"
          className="flex items-center gap-2 rounded-full py-0.5 pr-2 pl-0.5 outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <Avatar className="size-8">
            <AvatarFallback className="bg-primary text-xs font-semibold text-primary-foreground">
              {initials}
            </AvatarFallback>
          </Avatar>
          <span className="hidden text-left leading-tight md:grid">
            <span className="max-w-40 truncate text-sm font-medium">{user.display_name}</span>
            <span className="text-xs text-muted-foreground">{ROLE_LABEL[user.role]}</span>
          </span>
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64">
        <DropdownMenuLabel className="flex items-center gap-3 py-2 font-normal">
          <Avatar className="size-9">
            <AvatarFallback className="bg-primary text-xs font-semibold text-primary-foreground">
              {initials}
            </AvatarFallback>
          </Avatar>
          <span className="grid min-w-0 leading-tight">
            <span className="truncate text-sm font-medium">{user.display_name}</span>
            <span className="truncate text-xs text-muted-foreground">{user.email}</span>
            <span className="mt-1 w-fit rounded-full bg-brand-tint px-2 py-0.5 text-[11px] font-medium text-accent-foreground">
              {ROLE_LABEL[user.role]}
            </span>
          </span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuSub>
          <DropdownMenuSubTrigger>
            <Sun className="size-4" /> Theme
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent>
            <DropdownMenuRadioGroup value={theme ?? "system"} onValueChange={setTheme}>
              <DropdownMenuRadioItem value="light">
                <Sun className="size-4" /> Light
              </DropdownMenuRadioItem>
              <DropdownMenuRadioItem value="dark">
                <Moon className="size-4" /> Dark
              </DropdownMenuRadioItem>
              <DropdownMenuRadioItem value="system">
                <Monitor className="size-4" /> System
              </DropdownMenuRadioItem>
            </DropdownMenuRadioGroup>
          </DropdownMenuSubContent>
        </DropdownMenuSub>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={onSignOut} data-testid="sign-out" variant="destructive">
          <LogOut className="size-4" /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function AppTopbar({
  user,
  status,
  onSearch,
  onSignOut,
}: {
  user: CurrentUser;
  status: StreamStatus;
  onSearch: () => void;
  onSignOut: () => void;
}) {
  const pathname = usePathname();
  const crumbs = breadcrumbsFor(pathname);
  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-2 border-b bg-card/95 px-3 backdrop-blur supports-[backdrop-filter]:bg-card/80 md:px-4">
      <SidebarTrigger className="-ml-1" />
      <Separator orientation="vertical" className="mx-1 data-[orientation=vertical]:h-5" />
      <Breadcrumb className="min-w-0">
        <BreadcrumbList className="flex-nowrap">
          {crumbs.map((crumb, index) => (
            <Fragment key={`${crumb.label}-${index}`}>
              {index > 0 && <BreadcrumbSeparator />}
              <BreadcrumbItem className={cn(index < crumbs.length - 1 && "hidden md:inline-flex")}>
                {crumb.href ? (
                  <BreadcrumbLink asChild>
                    <Link href={crumb.href}>{crumb.label}</Link>
                  </BreadcrumbLink>
                ) : (
                  <BreadcrumbPage className="truncate font-medium">{crumb.label}</BreadcrumbPage>
                )}
              </BreadcrumbItem>
            </Fragment>
          ))}
        </BreadcrumbList>
      </Breadcrumb>
      <div className="ml-auto flex items-center gap-2">
        <button
          type="button"
          onClick={onSearch}
          className="hidden h-8 w-56 items-center gap-2 rounded-md border bg-background px-2.5 text-sm text-muted-foreground transition-colors hover:bg-muted lg:flex"
        >
          <Search className="size-4" />
          <span className="flex-1 text-left">Go to a page…</span>
          <kbd className="rounded border bg-muted px-1.5 font-mono text-[10px]">⌘K</kbd>
        </button>
        <Button
          variant="ghost"
          size="icon"
          className="size-8 lg:hidden"
          aria-label="Go to a page"
          onClick={onSearch}
        >
          <Search className="size-4" />
        </Button>
        <LiveStatus status={status} />
        <ThemeToggle />
        <Separator orientation="vertical" className="mx-1 data-[orientation=vertical]:h-5" />
        <UserMenu user={user} onSignOut={onSignOut} />
      </div>
    </header>
  );
}
