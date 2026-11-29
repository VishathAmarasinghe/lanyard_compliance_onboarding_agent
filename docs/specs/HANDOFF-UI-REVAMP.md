# HANDOFF · UI revamp and admin features (temporary, delete when finished)

Written 2026-11-29 when the session ended. **Nothing is committed or staged**: the user commits, so never run git add, commit or push (CLAUDE.md). Read CLAUDE.md first, then this file.

## What the user asked for

Make the web UI look like the Loopwix dashboard (`/Users/vishathamarasinghe/Documents/Codings/AI Agents/loopwix/loopwix-frontend/dashboard`: shadcn sidebar, `collapsible="icon"`, inset variant, fixed shell where only the content scrolls, icon nav, top bar, avatar menu), and fix or add:

1. The sidebar scrolled with the page.
2. The sidebar had no icons.
3. "This page couldn't load" appeared sometimes while navigating.
4. The top bar design and the avatar.
5. Tool descriptions overflowed into other columns.
6. Clients could not be added or removed.
7. Settings were unclear: every label needs an info icon explaining it.
8. Policy documents could not be opened.

## Done (all uncommitted)

- **"This page couldn't load": root cause fixed.** pdf.js 6 moved `destroy()` from the document to the loading task. The viewer's effect cleanup called a missing `document.destroy()`, which threw whenever you left a case or review page that showed a PDF. Fixed in `apps/web/src/components/case/document-viewer.tsx`: it keeps the loading task, and the cleanup never throws. Also added `src/app/(app)/error.tsx` (an in-shell error with Retry), `loading.tsx`, `not-found.tsx` and `src/app/global-error.tsx`. Reproduced before the fix at `/cases/TB-2026-0122/review` (console showed `a?.destroy is not a function`).
- **Shell (Loopwix style):**
  - New components: `components/shell/app-sidebar.tsx` (brand, Work and Admin groups with icons, ⌘B to collapse, a cookie keeps the state, a sheet on mobile), `components/shell/app-topbar.tsx` (breadcrumbs, ⌘K search box, Live status pill with a tooltip, light/dark toggle, avatar menu with initials, role, email, a theme submenu and sign out) and `components/shell/nav-icons.tsx`.
  - `app-shell.tsx` is rewritten as `SidebarProvider h-svh overflow-hidden`, where only the content column scrolls.
  - `(app)/layout.tsx` reads the `sidebar_state` cookie.
  - `providers.tsx` adds the next-themes `ThemeProvider`.
  - `globals.css` has the new Lanyard indigo palette (light and dark) with success, warning and info tokens.
  - New shadcn components: sidebar, breadcrumb, collapsible, scroll-area, popover, alert-dialog, `hooks/use-mobile.ts`. They were formatted with Prettier; the existing ui files are byte-identical to before.
  - `lib/access.ts` gained `activeHref()` and `breadcrumbsFor()`.
- **Shared components:** `components/common/page-header.tsx`, and `components/common/info-hint.tsx` (an info-icon popover).
- **Tools table fixed** (`admin/tools/tools-view.tsx`): fixed-layout table, the description wraps with a 2-line clamp and Show more/less.
- **Clients:**
  - DB migration `packages/db/.../v0012_client_lifecycle.py`: INSERT on `clients` columns and SELECT/INSERT on `email_templates` for `lanyard_api`; a new NOLOGIN role `lanyard_client_admin`; the SECURITY DEFINER function `app.delete_client(id)`, which refuses a client with placements, cases, batches or audit samples (SQLSTATE 23503) and deletes only configuration.
  - DB tests are in `packages/db/tests/test_db_security.py`.
  - Contracts in `api.py`, with `make gen` run: `ClientCreate`, `KnowledgeChunkView`, `KnowledgeDocumentFile`, `KnowledgeDocumentContent`.
  - API in `apps/api/src/admin/clients.ts`:
    - `POST /admin/clients` (admin) copies the starting client's settings with contacts, sheet, Slack and MCP stripped, hand-off by email to the new HR contact, **automation off**. It also copies the email templates, the newest client rule set and the tool switches, and audits `client.created`.
    - `DELETE /admin/clients/:id` (admin) returns 204, or 404, or 409 "cannot be removed: it has …".
    - `apps/api/scripts/db-codegen.mjs` now includes `email_templates`, and `schema.generated.ts` was regenerated.
  - Web, `admin/clients/clients-view.tsx` rewritten: an Add client dialog (the id is derived from the name by `clientIdFrom()` in `lib/admin.ts`, with unit tests in `lib/admin.test.ts`), Remove with a confirmation, and the settings editor moved to a wide side sheet grouped into Automation, Quality, Timers, Client sign-off, Candidate emails and records, and Approval rules. Every label has an InfoHint; the texts are in `lib/admin.ts` (`NUMERIC_SETTINGS[].help`, `SETTING_HELP`) and follow what the workflow code actually does.
  - **Verified in the browser at localhost:3001:** a client was added, the settings sheet and info popovers worked, removing Lumio was refused with a clear message, and the test client was removed.
- **Policy documents:**
  - Ingestion `search_rpc.py` has a new `content` RPC operation (API sender only): it scrolls Qdrant by `document_id` and returns the chunks in order (`chunk_views()`); tests are in `services/ingestion/tests/test_ingestion_rpc.py`.
  - The API's `GET /admin/knowledge/:id/content` (lead and admin) returns a signed link to the original when `clean_key` is set, plus the chunks. The `signer` is passed through `app.ts`, then `admin/routes.ts`, then `knowledge.ts`.
  - The demo ingest now stores originals: `lanyard_ingestion demo --store-originals` puts each `data/policies` file into the clean bucket at `<tenant>/policies-demo/<scope>/<file>` with the S3 **ADMIN** identity, and passes `clean_key` to the registry. The Makefile `ingest-demo` and the `prod.yml` `ingest-demo` job both pass the flag.
  - Web: `components/knowledge/policy-viewer.tsx` is a side sheet with two tabs. "Original file": PDFs in an iframe, Markdown fetched and rendered by the safe `lib/knowledge.ts` `markdownBlocks()` (tests in `lib/knowledge.test.ts`), and docx as a download. "Indexed text" lists the chunks with section, clause and page. `knowledge-view.tsx` has an Open button per ready version, and the title is clickable.
- **Tests run:** all 64 DB tests (before the 0012 SELECT tweak), all 38 API integration tests, the 4 ingestion RPC tests, and the web unit tests for admin and knowledge. `tsc` was clean for the web app, the API (except `gmail/sync.test.ts`, which belongs to the other session's in-progress SPEC-28) and ingestion.

## Finished in the second session (2026-11-29)

- **Policy viewer tested in the browser** on the Docker web app at :3000 (admin): the Northbank PDF opens in the iframe, Lumio's Markdown is fetched and rendered, and Orbit's DOCX offers a download. The API answers `/content` correctly for all six policies (file plus chunks). Single `_emphasis_` is now stripped by `markdownBlocks()` (test added).
- **Restyled** inbox, approvals, batches and batch detail, rules, MCP, users, the case page and the review page with `PageHeader` (it gained `badges`, `back` and `mono`), card tables and filter bars, and semantic colours (`text-warning`, `border-success`, `border-destructive`) instead of fixed amber/rose/emerald, so dark mode reads.
- **Playwright regression** `leaving a case that shows a PDF keeps the app working` in `apps/web/e2e/review.spec.ts`: passes against the stack.
- **`make check` passes.** Fixes needed: two `react-hooks/set-state-in-effect` errors (`hooks/use-mobile.ts` and the theme toggle in `app-topbar.tsx`, both now `useSyncExternalStore`), plus contract fixtures `ClientCreate/acme.json` and `KnowledgeDocumentContent/{with-original,no-original}.json`. `pre-commit run --files` on all 56 UI-revamp files passes.
- **DB tests:** 67 passed after the 0012 change.
- **Docs:** decision-log rows in SPEC-20 (add and remove client, settings help, policy viewer, tools table), SPEC-12 (demo originals with the admin S3 identity), SPEC-08 (shell redesign, error boundaries) and SPEC-17 (pdf.js fix and its regression test). No spec status changed, so `docs/specs/README.md` is unchanged.
- The local `web`, `api` and `ingestion-worker` images were rebuilt from the working tree and are running (healthy).

## Added in the second session: deleting policy versions

The user asked for a way to delete files in Knowledge, and chose "refuse if used" (see the SPEC-20 decisions log, 2026-11-29). Files:
- migration `v0015_knowledge_delete.py` (revises the SPEC-29 session's 0014), with DB tests in `packages/db/tests/test_db_knowledge.py`; `test_db_schema.py` gained `knowledge_file_purges`, and `test_db_security.py` gained the role `lanyard_knowledge_admin`;
- the ingestion `delete` RPC operation (`search_rpc.py`, unit tests in `test_ingestion_rpc.py`);
- the file purge in retention (`retention/policy_files.py` plus a call in `retention/job.py` and `__main__.py`), with an integration test in `services/workflow/tests/test_retention_policy_files.py`;
- `DELETE /admin/knowledge/{id}` (`admin/knowledge.ts`), with an API test in `people.int.test.ts`, `api.deleteKnowledge`, and a Delete button with a confirmation dialog in `knowledge-view.tsx`.

The local database is on 0015. If the SPEC-29 session adds its own 0015, one of the two must be renumbered.

## Still open

1. **Deploy to the VPS** (the user's step; see `deploy/README.md` and `docs/specs/phase-5-ship/SPEC-25-deployment.md`):
   - The user commits and pushes, `main.yml` builds the images, then `git tag vX.Y.Z && git push origin vX.Y.Z`, then Actions → release → Run workflow (that run is the approval).
   - Migration 0012 (and the other session's 0013) runs in the deploy.
   - Then, on the VPS, run once so production policies get their originals: `sudo -u deploy /opt/lanyard/current/deploy/scripts/compose.sh run --rm ingest-demo`.
2. **Two smoke tests fail on this laptop's data, not on the code** (`e2e/smoke.spec.ts`):
   - "the Northbank coordinator sees no Lumio or Orbit case" matches two Northbank cases whose agent reason mentions "Lumio (Private) Limited" (a wrong-client contract from the SPEC-23 runs). The API returns only Northbank and triage cases for Tom. The test filters rows by any text; it could filter by the client column instead.
   - "a new case appears in the inbox without a reload" creates the triage case in about two seconds (TB-2026-0542), but its fallback reads only the first 100 attention cases, and this database has more than 100 with start dates, which sort first.
3. `apps/web/AGENTS.md` is re-created by every Next.js dev run; delete it before committing.

## Local environment state (important)

- All local containers run again, from images built from the working tree (2026-11-29, second session).
- **The web dev server needs Node 22.23.5.** The laptop has 22.13.1, and Tailwind's PostCSS fails there with ERR_REQUIRE_ESM (magic-string). Run: `cd apps/web && API_INTERNAL_URL=http://localhost:4000 npx -y -p node@22.23.5 node node_modules/next/dist/bin/next dev --webpack --port 3001`. Same for the API: `npx -y -p node@22.23.5 node node_modules/tsx/dist/cli.mjs --env-file-if-exists=../../.env.example --env-file-if-exists=../../.env src/server.ts`. Consider upgrading the laptop's Node to ≥22.23.
- The local DB is migrated to 0013 and the demo policies were re-ingested with originals (clean_key set).
- **Laptop disk was full** (321 MB free). I pruned 51 GB of Docker build cache; it now has about 22 GB free. Watch it.
- Local logins are in `credentials/local-logins.md` (admin `admin@talentbridge.example.test` / `local-demo-admin`). Production logins are in `credentials/production-logins.md` (gitignored).

## Another session is working in parallel (SPEC-28, Gmail mailbox from Settings → Email)

It adds `v0013_mailbox_connections.py`, `apps/api/src/mailbox/*`, `apps/web/src/app/(app)/admin/email/*` and `apps/web/src/lib/mailbox.ts`. It also makes small edits to `access.ts` (the `/admin/email` nav entry), `nav-icons.tsx` (a Mail icon; already in), `api/client.ts` (mailbox methods at the end), `app.ts` (its own register line) and `api.py` (Mailbox* shapes). We agreed: it keeps `email_templates` in db-codegen, and its DB tests go in `test_db_mailbox.py`. Re-read any shared file before editing it. Its in-progress `gmail/sync.test.ts` currently fails tsc; that's not from this work.
