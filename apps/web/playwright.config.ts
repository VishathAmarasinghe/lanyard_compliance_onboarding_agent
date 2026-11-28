// The Playwright flows: the smoke test (SPEC-08 commit 5) and the review and approval flows
// (SPEC-17 commit 5, e2e/review.spec.ts). They run against the local stack: `make up` (API, scan
// worker, workflow) and the web app, which this config starts (`next start` after a build) unless
// WEB_URL points at one already running (`WEB_URL=http://localhost:3000` for the stack's web
// container). The Northbank review flow needs the stub checker so no model is called:
// `WORKFLOW_AGENT=false make up`, then `E2E_STUB_AGENT=1 pnpm --filter @lanyard/web test:e2e`.
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { defineConfig, devices } from "@playwright/test";

for (const name of [".env", ".env.example"]) {
  const path = fileURLToPath(new URL(`../../${name}`, import.meta.url));
  if (existsSync(path)) process.loadEnvFile(path);
}

const external = process.env.WEB_URL;
const baseURL = external ?? "http://127.0.0.1:3000";

export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  use: { baseURL, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: external
    ? undefined
    : {
        command: "pnpm start",
        url: `${baseURL}/login`,
        reuseExistingServer: true,
        timeout: 120_000,
        env: { API_INTERNAL_URL: process.env.API_INTERNAL_URL ?? "http://localhost:4000" },
      },
});
