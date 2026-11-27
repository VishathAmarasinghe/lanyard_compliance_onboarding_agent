// The web app's ESLint config: the repository rules, plus Next.js and React hooks rules.
import nextPlugin from "@next/eslint-plugin-next";
import reactHooks from "eslint-plugin-react-hooks";
import { defineConfig } from "eslint/config";
import globals from "globals";

import root from "../../eslint.config.mjs";

export default defineConfig(
  ...root,
  { ignores: [".next/**", "next-env.d.ts", "playwright-report/**", "test-results/**"] },
  nextPlugin.configs["core-web-vitals"],
  reactHooks.configs.flat["recommended-latest"] ?? reactHooks.configs["recommended-latest"],
  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: { globals: { ...globals.browser } },
  },
  // An App Router app: there is no pages/ directory for this rule to check links against.
  { rules: { "@next/next/no-html-link-for-pages": "off" } },
);
