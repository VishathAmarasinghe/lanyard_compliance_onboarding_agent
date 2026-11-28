// Login and inbox smoke test (SPEC-08 acceptance): sign in and out, role-based route protection,
// and a case appearing in the inbox without a reload when a real email flows through the stack.
import { createHmac, randomUUID } from "node:crypto";

import { expect, test, type Page } from "@playwright/test";

const API_URL = process.env.API_PUBLIC_URL ?? "http://localhost:4000";
const TOM = {
  email: "tom@talentbridge.example.test",
  password: process.env.DEMO_LONDON_COORDINATOR_PASSWORD ?? "",
};
const DILINI = {
  email: "dilini@talentbridge.example.test",
  password: process.env.DEMO_DILINI_PASSWORD ?? "",
};

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/inbox");
  await expect(page).toHaveURL(/\/login\?next=%2Finbox/);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/inbox$/);
}

/** Send an email through the signed test webhook, exactly as `make send-email` does. */
async function sendEmail(from: string, subject: string) {
  const raw = [
    `From: ${from}`,
    "To: compliance@example.test",
    `Subject: ${subject}`,
    `Message-ID: <${randomUUID()}@e2e.example.test>`,
    "MIME-Version: 1.0",
    "Content-Type: text/plain; charset=utf-8",
    "",
    "Hello, my documents will follow. SPECIMEN - SYNTHETIC",
  ].join("\r\n");
  const body = JSON.stringify({ raw: Buffer.from(raw).toString("base64") });
  const timestamp = Math.floor(Date.now() / 1000);
  const secret = process.env.WEBHOOK_HMAC_SECRET ?? "";
  const signature = `v1=${createHmac("sha256", secret).update(`${timestamp}.${body}`).digest("hex")}`;
  const response = await fetch(`${API_URL}/v1/webhooks/email`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-lanyard-timestamp": String(timestamp),
      "x-lanyard-signature": signature,
    },
    body,
  });
  expect(response.status).toBe(202);
}

test("a coordinator signs in, sees the live inbox, and signs out", async ({ page }) => {
  await signIn(page, DILINI.email, DILINI.password);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
  await expect(page.getByTestId("live-status")).toHaveText("Live");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: "Approvals" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Users" })).toHaveCount(0);

  await page.getByTestId("user-menu").click();
  await page.getByTestId("sign-out").click();
  await expect(page).toHaveURL(/\/login/);
  await page.goto("/inbox");
  await expect(page).toHaveURL(/\/login/);
});

test("a wrong password is refused", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill("anjali@talentbridge.example.test");
  await page.getByLabel("Password").fill("not-the-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("login-error")).toBeVisible();
});

test("a coordinator cannot open admin routes", async ({ page }) => {
  await signIn(page, DILINI.email, DILINI.password);
  await page.goto("/admin/users");
  await expect(page).toHaveURL(/\/inbox\?denied=1/);
  await expect(page.getByText("Your role cannot open that page.")).toBeVisible();
});

test("a new case appears in the inbox without a reload", async ({ page }) => {
  await signIn(page, DILINI.email, DILINI.password);
  await expect(page.getByTestId("live-status")).toHaveText("Live");
  const before = await page.getByTestId("case-row").count();
  // The live update refetches the list; no reload happens in this test.
  const refetched = page.waitForResponse(
    (r) => r.url().includes("/v1/cases") && r.request().method() === "GET" && r.ok(),
    { timeout: 45_000 },
  );
  // An unknown sender becomes a triage case, which every coordinator sees and must act on.
  await sendEmail(`walk-in.${randomUUID().slice(0, 8)}@example.test`, "Documents for my placement");
  await refetched;
  if (before < 50) {
    await expect(page.getByTestId("case-row")).toHaveCount(before + 1, { timeout: 45_000 });
    await expect(page.getByTestId("case-row").filter({ hasText: "Triage" }).first()).toBeVisible();
  } else {
    // A full first page (50 rows, say after the roster flow): triage cases have no start date and
    // sort after it, so check the case reached the list the page reads.
    await expect
      .poll(
        async () => {
          const list = (await (await page.request.get("/v1/cases?limit=100")).json()) as {
            items: { triage?: boolean }[];
          };
          return list.items.filter((c) => c.triage).length;
        },
        { timeout: 45_000 },
      )
      .toBeGreaterThan(0);
  }
});

test("the Northbank coordinator sees no Lumio or Orbit case, nor those clients", async ({
  page,
}) => {
  await signIn(page, TOM.email, TOM.password);
  await page.getByLabel("Show all cases").click();
  await expect(
    page.getByTestId("inbox-empty").or(page.getByTestId("case-row").first()),
  ).toBeVisible();
  for (const name of ["Lumio", "Orbit"]) {
    await expect(page.getByTestId("case-row").filter({ hasText: name })).toHaveCount(0);
  }
  await page.getByRole("combobox", { name: "Client" }).click();
  const options = page.getByRole("option");
  await expect(options).toHaveText(["All", "Northbank"]);
});
