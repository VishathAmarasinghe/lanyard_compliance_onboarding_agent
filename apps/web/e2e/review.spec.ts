// The review and approval flows (SPEC-17 commit 5; acceptance of SPEC-16, SPEC-17 and SPEC-19).
//
// 1. Orbit's roster, sent by its delivery manager, becomes a batch; its drafted document requests
//    are previewed one by one and batch-approved, and each email is sent once (R17-4, R16-4).
//    Roster cases have nothing to read on their first pass, so no model is called.
// 2. Priya's Northbank case: record the right-to-work check, correct one extracted value, approve
//    the reasons one by one (the submit button stays disabled until each has a decision), then
//    edit the client sign-off email and approve it (R17-3). This needs the stack started with the
//    stub checker, `WORKFLOW_AGENT=false make up`, so the flow never calls a model (RULES rule 5),
//    and runs only with E2E_STUB_AGENT=1.
import { execFileSync } from "node:child_process";

import { expect, test, type Page } from "@playwright/test";

import {
  choose,
  getJson,
  mailCount,
  REPO_ROOT,
  sendEmail,
  signIn,
  USERS,
  waitFor,
} from "./helpers";

interface Batch {
  batch_id: string;
  status: string;
  cases_created: number;
  rows?: { case_id: string | null; status: string }[];
}
interface Approval {
  approval_id: string;
  case_id: string;
  email_purpose: string | null;
  batchable: boolean;
  preview: { to: string[]; subject: string } | null;
}
interface CaseDetail {
  case_id: string;
  state: string;
  version: number;
  candidate_name: string | null;
  updated_at: string;
  reasons?: { code: string }[];
  timeline?: { seq: number; type: string }[];
}

async function pending(page: Page, query: string): Promise<Approval[]> {
  return (await getJson<{ items: Approval[] }>(page, `/approvals?status=pending&limit=200${query}`))
    .items;
}

test.describe.configure({ mode: "serial" });

test("Orbit's roster requests are previewed, then batch-approved and sent once", async ({
  page,
}) => {
  test.setTimeout(300_000);
  await signIn(page, USERS.dilini);
  const known = new Set(
    (await getJson<{ items: Batch[] }>(page, "/batches?client_id=orbit&limit=100")).items.map(
      (b) => b.batch_id,
    ),
  );
  await sendEmail("delivery@orbit.example.test", "December joiners", [
    "data/samples/act3/orbit-roster.csv",
  ]);
  const batch = await waitFor("the roster batch", async () => {
    const items = (await getJson<{ items: Batch[] }>(page, "/batches?client_id=orbit&limit=100"))
      .items;
    return items.find((b) => !known.has(b.batch_id) && b.status === "completed");
  });
  expect(batch.cases_created).toBe(25);

  await page.goto(`/batches/${batch.batch_id}`);
  await expect(page.getByTestId("stat-cases")).toHaveText("25");
  await expect(page.getByTestId("batch-rows")).toContainText("Merged duplicate");

  // Each valid row's Checking pass ends with a drafted request waiting for approval.
  const detail = await getJson<Batch>(page, `/batches/${batch.batch_id}`);
  const batchCases = new Set(
    (detail.rows ?? [])
      .filter((r) => r.case_id && r.status === "case_created")
      .map((r) => r.case_id),
  );
  const drafts = await waitFor("the drafted requests", async () => {
    const found = (await pending(page, "&client_id=orbit&email_purpose=candidate_request")).filter(
      (a) => batchCases.has(a.case_id) && a.batchable,
    );
    return found.length >= 20 ? found : null;
  });

  await page.goto("/approvals");
  await choose(page, "filter-client", "orbit");
  await choose(page, "filter-purpose", "Document request");
  await page.getByTestId("select-all-batchable").click();
  const approve = page.getByTestId("batch-approve");
  await expect(approve).toBeDisabled();
  // Read every preview to its end: the button enables only once each was scrolled through.
  const panel = page.getByTestId("batch-previews");
  const count = await panel.locator("[data-testid^='preview-']").count();
  expect(count).toBeGreaterThanOrEqual(drafts.length);
  const ends = panel.locator("[data-testid^='seen-']");
  for (let i = 0; i < count; i += 1) {
    await ends.nth(i).scrollIntoViewIfNeeded();
  }
  await expect(page.getByTestId("batch-seen")).toHaveText(`${count} of ${count} previews shown`);
  await expect(approve).toBeEnabled();
  await approve.click();
  await expect(page.getByText(/requests approved; each is sent once/)).toBeVisible();

  // Each drafted request leaves the queue, and each email goes out exactly once.
  await waitFor("the batch to leave the queue", async () => {
    const still = await pending(page, "&client_id=orbit&email_purpose=candidate_request");
    return still.every((a) => !drafts.some((d) => d.approval_id === a.approval_id));
  });
  const sample = drafts[0]?.preview;
  expect(sample).toBeTruthy();
  const query = `to:"${sample?.to[0]}" subject:"${sample?.subject}"`;
  await waitFor("the email in Mailpit", async () => (await mailCount(query)) >= 1);
  expect(await mailCount(query)).toBe(1);
});

test("a Northbank case is reviewed reason by reason and its sign-off email edited", async ({
  page,
}) => {
  test.skip(
    process.env.E2E_STUB_AGENT !== "1",
    "needs the stack on the stub checker: WORKFLOW_AGENT=false make up, then E2E_STUB_AGENT=1",
  );
  test.setTimeout(300_000);
  const started = new Date();
  await signIn(page, USERS.tom);
  await sendEmail(process.env.DEMO_PRIYA_EMAIL ?? "priya.nair@example.test", "My documents", [
    "data/samples/act2/priya-passport.jpg",
    "data/samples/act2/priya-brp.jpg",
  ]);
  const found = await waitFor("Priya's case in Needs review", async () => {
    const list = await getJson<{ items: CaseDetail[] }>(
      page,
      "/cases?client_id=northbank&state=needs_review&limit=50",
    );
    return list.items.find(
      (c) => c.candidate_name?.startsWith("Priya") && new Date(c.updated_at) >= started,
    );
  });
  const caseId = found.case_id;
  execFileSync(
    "uv",
    [
      "run",
      "--env-file",
      ".env.example",
      "--env-file",
      ".env",
      "python",
      "scripts/dev/e2e_fixture.py",
      "passport-extraction",
      caseId,
    ],
    { cwd: REPO_ROOT, stdio: "pipe" },
  );
  // A person's fact (a check, a correction) runs a new gate pass; a pass that stays in Needs
  // review does not move the version, so wait for the decision to be applied in the history.
  const applied = async () =>
    (await getJson<CaseDetail>(page, `/cases/${caseId}`)).timeline?.filter(
      (e) => e.type === "review_applied",
    ).length ?? 0;
  const settled = async (after: number) =>
    waitFor("the next gate pass", async () => {
      const c = await getJson<CaseDetail>(page, `/cases/${caseId}`);
      const done = c.timeline?.filter((e) => e.type === "review_applied").length ?? 0;
      return done > after && c.state === "needs_review" ? c : null;
    });

  // The right-to-work check, as the coordinator recorded it in the official service.
  await page.goto(`/cases/${caseId}/review`);
  const before = await applied();
  await page.getByTestId("rtw-reference").fill("W12345678 (SPECIMEN)");
  await page.getByTestId("rtw-submit").click();
  await expect(page.getByText("Right-to-work check recorded")).toBeVisible();
  const afterRtw = await settled(before);
  expect(afterRtw.reasons?.some((r) => r.code === "RTW_CHECK_NOT_RECORDED")).toBe(false);

  // Clicking a value draws its evidence box on the document.
  await page.reload();
  await page.getByTestId("field-given_names").click();
  await expect(page.getByTestId("evidence-box")).toBeVisible();

  // Correct one extracted value, with a reason; the old value is shown.
  await page.getByTestId("correct-given_names").click();
  await expect(page.getByTestId("correction-given_names")).toContainText("Was:");
  await page.getByTestId("correction-value").fill("Priya Suresh");
  await page.getByTestId("correction-reason").fill("The reading dropped the middle name.");
  await page.getByTestId("correction-save").click();
  await expect(page.getByText("Given names corrected")).toBeVisible();
  await settled(before + 1);

  // One decision per reason; the submit button waits for every one.
  await page.reload();
  await expect(page.getByTestId("decided-count")).toContainText(/^0 of \d+ reasons decided$/);
  const cards = page.locator("[data-testid^='reason-card-']");
  const total = await cards.count();
  expect(total).toBeGreaterThan(0);
  const submit = page.getByTestId("submit-decisions");
  for (let i = 0; i < total; i += 1) {
    await expect(submit).toBeDisabled();
    await page.getByTestId(`decide-${i}-approve`).click();
  }
  await expect(page.getByTestId("decided-count")).toHaveText(
    `${total} of ${total} reasons decided`,
  );
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect(page).toHaveURL(new RegExp(`/cases/${caseId}$`));

  // Northbank needs client sign-off: the request to HR waits for approval; edit and approve it.
  const signoff = await waitFor("the sign-off request", async () => {
    const items = await pending(page, `&case_id=${caseId}`);
    return items.find((a) => a.email_purpose === "signoff_request");
  });
  expect(signoff.batchable).toBe(false);
  await page.goto("/approvals");
  await expect(page.getByTestId(`select-${signoff.approval_id}`)).toBeDisabled();
  await page.getByTestId(`edit-${signoff.approval_id}`).click();
  const subject = `Sign-off needed: Priya Nair, ${caseId}`;
  await page.getByTestId("edit-subject").fill(subject);
  await page.getByTestId("edit-save").click();
  await expect(page.getByText("The edited email is approved")).toBeVisible();
  await waitFor(
    "the edited email in Mailpit",
    async () => (await mailCount(`subject:"${subject}"`)) >= 1,
  );
  expect(await mailCount(`subject:"${subject}"`)).toBe(1);
});

// Leaving a page that shows a PDF used to replace the whole page with "This page couldn't load":
// pdf.js 6 moved `destroy()` from the document to its loading task, and the viewer's cleanup
// threw. The cleanup now never throws; this guards against the regression.
test("leaving a case that shows a PDF keeps the app working", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await signIn(page, USERS.dilini);
  const list = await getJson<{ items: { case_id: string }[] }>(
    page,
    "/cases?attention=false&limit=100",
  );
  let caseId: string | null = null;
  for (const c of list.items) {
    const detail = await getJson<{ documents?: { filename: string }[] }>(
      page,
      `/cases/${c.case_id}`,
    );
    if ((detail.documents ?? [])[0]?.filename.toLowerCase().endsWith(".pdf")) {
      caseId = c.case_id;
      break;
    }
  }
  test.skip(caseId === null, "no case of this coordinator shows a PDF first; run make seed");

  for (const path of [`/cases/${caseId}`, `/cases/${caseId}/review`]) {
    await page.goto(path);
    await expect(page.getByTestId("pdf-canvas")).toBeVisible();
    // A client-side navigation unmounts the viewer and runs its cleanup.
    await page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "Inbox" })
      .click();
    await expect(page).toHaveURL(/\/inbox$/);
    await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
    await expect(page.getByText(/couldn.t load|hit a problem/i)).toHaveCount(0);
  }
  expect(errors).toEqual([]);
});
