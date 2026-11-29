// One icon per navigation item (the shell's sidebar and the command palette). Kept apart from
// lib/access.ts, which the proxy also imports and so must stay free of React.
import {
  Activity,
  BookOpen,
  Building2,
  Contact,
  ClipboardCheck,
  Inbox,
  Layers,
  ListChecks,
  Mail,
  Plug,
  Users,
  Wrench,
  type LucideIcon,
} from "lucide-react";

const ICONS: Record<string, LucideIcon> = {
  "/inbox": Inbox,
  "/live": Activity,
  "/approvals": ClipboardCheck,
  "/batches": Layers,
  "/people": Contact,
  "/admin/rules": ListChecks,
  "/admin/knowledge": BookOpen,
  "/admin/clients": Building2,
  "/admin/tools": Wrench,
  "/admin/mcp": Plug,
  "/admin/email": Mail,
  "/admin/users": Users,
};

export function navIcon(href: string): LucideIcon {
  return ICONS[href] ?? Inbox;
}
