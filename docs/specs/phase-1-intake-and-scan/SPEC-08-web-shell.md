# SPEC-08 · Web app shell

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 1 · Intake and scan | Done | Simple · Must | `spec/08-web-shell` |

## Goal

A Next.js app with login, a role-aware layout and a live inbox.

## Depends on

SPEC-05.

## Paths

`apps/web/`, `packages/ts-common/`.

## Context to read

- `docs/architecture.md` §18 (Frontend and API: web app, screens table)
- `docs/architecture.md` §20 (Security architecture: cookies, CSRF)
- `docs/product/prd.md` — "Users and personas" (Dilini's goal)

## Builds

- Next.js App Router with strict TypeScript, Tailwind and shadcn/ui (button, input, form, data table, badge, dialog, sheet, tabs, toasts, dropdown, command palette).
- Login page; role-based route protection in middleware; an app shell whose navigation depends on role.
- A typed API client from the generated contracts, TanStack Query, and an SSE hook.
- `/inbox`: case ID, candidate, client, state badge, urgency and time left, with filters.

## Acceptance

- [x] Login and logout work; a coordinator cannot open admin routes.
- [x] A case state change updates the inbox without a reload.
- [x] The Playwright smoke test passes.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(web): scaffold Next.js app with Tailwind and shadcn/ui` | App setup, base components |
| 2 | `feat(web): add login and role-aware app shell` | Auth pages, middleware, layout |
| 3 | `feat(web): add typed API client and live updates` | Client, query setup, SSE hook |
| 4 | `feat(web): add inbox with filters and state badges` | Inbox page |
| 5 | `test(web): add Playwright smoke test for login and inbox` | Tests |

## Agent notes

Add shadcn/ui components through its CLI, so the source lands in the repo where it can be reviewed.

## Review additions

**R08-1 · Inbox shows only what needs the user, most urgent first** (PRD H28, REVIEW G03). Default sort is the API's urgency order. Default filter shows states that need a person (Needs review, Client sign-off overdue, triage); a toggle shows all. Extra badges: `triage` (unmatched email), `security` (security flag), `degraded`. The client filter lists only the user's assigned clients. Lands in commit 4.

- [x] Logged in as the Northbank coordinator, the inbox and its client filter show no Lumio or Orbit case.

**R08-2 · Three roles in navigation** (REVIEW C09). `coordinator`: Inbox, Approvals, Batches. `compliance_lead`: those plus Rules and Knowledge. `admin`: everything, including Clients, Tools, MCP and Users. Lands in commit 2.

**R08-3 · Container** (RULES rule 11). `Dockerfile` and `deploy/compose/app.yml` entry on the `edge` network only; the web app holds no secrets beyond the session. Lands in commit 1.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Middleware in Next.js 16? | Renamed `proxy.ts`. It makes the optimistic check (session cookie; role for admin paths); every page checks again through a session DAL that asks the API, as the Next.js authentication guide recommends | Claude (agent) |
| 2026-11-27 | How does the browser reach the API? | Same-origin `/v1/*`, rewritten by Next.js to `API_INTERNAL_URL` (a build argument, since rewrites are written into the build); Caddy routes `/v1` directly in production (SPEC-25) | Claude (agent) |
| 2026-11-27 | Turbopack or webpack? | webpack (`--webpack`): the shared contracts use Node-style `.js` import specifiers for `.ts` files, and Turbopack has no extension alias | Claude (agent) |
| 2026-11-27 | shadcn/ui version? | CLI 4.23.1, `radix-nova` style. v4 replaces `form` with `field`; `cn` comes from shadcn's `cn` package | Claude (agent) |
| 2026-11-27 | What needs a person? | Needs review, triage, and client sign-off past its deadline: the API's `attention` filter, on by default, with a switch for every case | Claude (agent) |
| 2026-11-27 | Screens of later specs? | Navigation and role guards exist now; the pages say which spec brings them | Claude (agent) |
| 2026-11-29 | Shell redesign (user request: the sidebar scrolled with the page and had no icons) | The shell is shadcn's `Sidebar` (`collapsible="icon"`, inset variant) inside a fixed `h-svh` frame where only the content column scrolls; icons per nav item, ⌘B collapses and a `sidebar_state` cookie remembers it, a sheet on mobile. The top bar has breadcrumbs (`breadcrumbsFor()`), the Live pill, a light/dark toggle (next-themes) and an avatar menu with role, email, theme and sign out. Every page starts with the shared `PageHeader`; tables sit in cards; status colours use the `success`, `warning` and `info` tokens so dark mode reads | Agent (user asked) |
| 2026-11-29 | "This page couldn't load" while navigating | A thrown error in an effect cleanup replaced the whole page (see SPEC-17's pdf.js row). The app now has `(app)/error.tsx` (in-shell error with Retry), `loading.tsx`, `not-found.tsx` and `global-error.tsx`, so a page failure keeps the shell | Agent (user asked) |
