// The title block every page starts with: an optional link back to the parent list, the title
// with its status badges, one line on what the page is for, and the page's actions on the right
// (they wrap under the title on narrow screens).
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { cn } from "cn";

export function PageHeader({
  title,
  description,
  actions,
  badges,
  back,
  mono = false,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  /** Status badges shown after the title. */
  badges?: ReactNode;
  /** The parent page, shown as a small link above the title. */
  back?: { href: string; label: string };
  /** Set for identifiers such as a case id. */
  mono?: boolean;
}) {
  return (
    <div className="flex flex-col gap-2">
      {back && (
        <Link
          href={back.href}
          className="inline-flex w-fit items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-3.5" aria-hidden />
          {back.label}
        </Link>
      )}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h1
              className={cn("text-2xl font-semibold tracking-tight", mono && "font-mono text-xl")}
            >
              {title}
            </h1>
            {badges}
          </div>
          {description && (
            <p className="mt-1 max-w-3xl text-sm text-muted-foreground">{description}</p>
          )}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
    </div>
  );
}
