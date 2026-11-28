// Shared steps for the Playwright flows: sign in, send a signed test email with attachments
// (exactly as `make send-email` does), read the API with the page's session, wait for a condition.
import { createHmac, randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { basename } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, type Page } from "@playwright/test";

export const REPO_ROOT = fileURLToPath(new URL("../../..", import.meta.url));
export const API_URL = process.env.API_PUBLIC_URL ?? "http://localhost:4000";
export const MAILPIT_URL = `http://127.0.0.1:${process.env.MAILPIT_UI_HOST_PORT ?? "8025"}`;

export const USERS = {
  dilini: {
    email: "dilini@talentbridge.example.test",
    password: process.env.DEMO_DILINI_PASSWORD ?? "",
  },
  tom: {
    email: "tom@talentbridge.example.test",
    password: process.env.DEMO_LONDON_COORDINATOR_PASSWORD ?? "",
  },
};

export async function signIn(page: Page, user: { email: string; password: string }) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(user.email);
  await page.getByLabel("Password").fill(user.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/inbox$/);
}

const MIME: Record<string, string> = {
  ".csv": "text/csv",
  ".jpg": "image/jpeg",
  ".pdf": "application/pdf",
};

function attachment(path: string, boundary: string): string {
  const name = basename(path);
  const type = MIME[name.slice(name.lastIndexOf("."))] ?? "application/octet-stream";
  const body = readFileSync(path)
    .toString("base64")
    .replace(/(.{76})/g, "$1\r\n");
  return [
    `--${boundary}`,
    `Content-Type: ${type}; name="${name}"`,
    `Content-Disposition: attachment; filename="${name}"`,
    "Content-Transfer-Encoding: base64",
    "",
    body,
  ].join("\r\n");
}

/** Posts an email with files from the repository through the signed test webhook. */
export async function sendEmail(from: string, subject: string, files: string[] = []) {
  const boundary = `lanyard-${randomUUID()}`;
  const raw = [
    `From: ${from}`,
    "To: compliance@example.test",
    `Subject: ${subject}`,
    `Message-ID: <${randomUUID()}@e2e.example.test>`,
    "MIME-Version: 1.0",
    `Content-Type: multipart/mixed; boundary="${boundary}"`,
    "",
    `--${boundary}`,
    "Content-Type: text/plain; charset=utf-8",
    "",
    "Please find the documents attached. SPECIMEN - SYNTHETIC",
    ...files.map((file) => attachment(`${REPO_ROOT}${file}`, boundary)),
    `--${boundary}--`,
    "",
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

/** A GET through the web app's `/v1` proxy with the page's session cookie. */
export async function getJson<T = unknown>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/v1${path}`);
  expect(response.ok(), `${path} answered ${response.status()}`).toBe(true);
  return (await response.json()) as T;
}

/** Polls `probe` until it returns a value, or fails after `timeout` ms. */
export async function waitFor<T>(
  what: string,
  probe: () => Promise<T | null | undefined | false>,
  timeout = 120_000,
): Promise<T> {
  const deadline = Date.now() + timeout;
  for (;;) {
    const found = await probe();
    if (found) return found;
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 1_000));
  }
}

/** Messages Mailpit holds for a search, e.g. `to:"amaya@example.test" subject:"Documents"`. */
export async function mailCount(query: string): Promise<number> {
  const response = await fetch(`${MAILPIT_URL}/api/v1/search?query=${encodeURIComponent(query)}`);
  if (!response.ok) return 0;
  const body = (await response.json()) as { messages_count?: number };
  return body.messages_count ?? 0;
}

/** Picks an option in a Radix select by its trigger's test ID and the option's text. */
export async function choose(page: Page, triggerTestId: string, option: string) {
  await page.getByTestId(triggerTestId).click();
  await page.getByRole("option", { name: option, exact: true }).click();
}
