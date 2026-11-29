"use client";

// The sidebar (shadcn Sidebar, as in the Loopwix dashboard): the brand, the user's navigation in
// two groups (work, admin) with an icon per item, and keyboard hints. It collapses to icons
// (⌘B or the top bar's toggle; the choice is kept in a cookie) and becomes a sheet on phones. It
// never scrolls with the page: the shell scrolls only the content column (app-shell.tsx).
import type { CurrentUser } from "@lanyard/ts-common/contracts";
import { IdCard } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { navIcon } from "@/components/shell/nav-icons";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  useSidebar,
} from "@/components/ui/sidebar";
import { activeHref, navFor, type NavItem } from "@/lib/access";

function Brand() {
  const { state } = useSidebar();
  return (
    <Link
      href="/inbox"
      className="flex items-center gap-2.5 rounded-md px-1 py-1 outline-none focus-visible:ring-2 focus-visible:ring-sidebar-ring"
      aria-label="Lanyard home"
    >
      <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground shadow-sm">
        <IdCard className="size-4.5" />
      </span>
      {state === "expanded" && (
        <span className="grid leading-tight">
          <span className="text-sm font-semibold tracking-tight">Lanyard</span>
          <span className="text-xs text-muted-foreground">TalentBridge compliance</span>
        </span>
      )}
    </Link>
  );
}

function NavGroup({
  label,
  items,
  active,
}: {
  label: string;
  items: NavItem[];
  active: string | null;
}) {
  const { isMobile, setOpenMobile } = useSidebar();
  if (items.length === 0) return null;
  return (
    <SidebarGroup>
      <SidebarGroupLabel>{label}</SidebarGroupLabel>
      <SidebarGroupContent>
        <SidebarMenu className="gap-0.5">
          {items.map((item) => {
            const Icon = navIcon(item.href);
            return (
              <SidebarMenuItem key={item.href}>
                <SidebarMenuButton
                  asChild
                  tooltip={item.label}
                  isActive={active === item.href}
                  className="data-[active=true]:bg-sidebar-accent data-[active=true]:font-medium data-[active=true]:text-sidebar-accent-foreground [&[data-active=true]>svg]:text-primary"
                >
                  <Link
                    href={item.href}
                    aria-current={active === item.href ? "page" : undefined}
                    onClick={() => isMobile && setOpenMobile(false)}
                  >
                    <Icon />
                    <span>{item.label}</span>
                  </Link>
                </SidebarMenuButton>
              </SidebarMenuItem>
            );
          })}
        </SidebarMenu>
      </SidebarGroupContent>
    </SidebarGroup>
  );
}

export function AppSidebar({ user }: { user: CurrentUser }) {
  const pathname = usePathname();
  const items = navFor(user.role);
  const active = activeHref(pathname, items);
  return (
    <Sidebar collapsible="icon" variant="inset">
      <SidebarHeader className="px-2 py-3">
        <Brand />
      </SidebarHeader>
      <SidebarContent>
        <nav aria-label="Main" className="contents">
          <NavGroup
            label="Work"
            items={items.filter((i) => i.section === "work")}
            active={active}
          />
          <NavGroup
            label="Admin"
            items={items.filter((i) => i.section === "admin")}
            active={active}
          />
        </nav>
      </SidebarContent>
      <SidebarFooter className="group-data-[collapsible=icon]:hidden">
        <div className="rounded-lg border bg-card px-3 py-2.5 text-xs text-muted-foreground">
          <p className="font-medium text-foreground">Shortcuts</p>
          <p className="mt-1 flex justify-between">
            Go to a page <kbd className="font-mono">⌘K</kbd>
          </p>
          <p className="flex justify-between">
            Collapse sidebar <kbd className="font-mono">⌘B</kbd>
          </p>
        </div>
      </SidebarFooter>
      <SidebarRail />
    </Sidebar>
  );
}
