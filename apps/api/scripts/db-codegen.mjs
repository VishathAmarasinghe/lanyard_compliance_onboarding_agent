// Generates src/db/schema.generated.ts from the live database (SPEC-05 commit 2).
// Connects as the API's own role, so the types describe exactly the views and tables it may
// use. Needs `make up` and `make migrate`. `--check` fails when the file is out of date.
import { spawnSync } from "node:child_process";

const env = process.env;
const user = encodeURIComponent(env.POSTGRES_API_USER ?? "lanyard_api");
const password = encodeURIComponent(env.POSTGRES_API_PASSWORD ?? "");
const host = env.POSTGRES_HOST ?? "127.0.0.1";
const port = env.POSTGRES_PORT ?? env.POSTGRES_HOST_PORT ?? "5433";
const database = env.POSTGRES_DB ?? "lanyard";

// Everything the API reads (the api_* views) or writes (architecture section 7).
const objects = [
  "api_*",
  "users",
  "sessions",
  "user_client_assignments",
  "inbound_emails",
  "uploads",
  "upload_files",
  "outbox",
  "mailbox_cursors",
  "mailbox_connections",
  "audit_log",
  // The live activity board (SPEC-29): the API opens and refuses email and upload cards.
  "activity",
  "activity_steps",
  // Admin configuration the API writes directly, narrowly granted and audited (ADR-0039).
  "clients",
  "client_settings_versions",
  "email_templates",
  "rule_sets",
  "requirements",
  "tools",
  "tool_enablement",
  "mcp_connections",
  // Open MCP (SPEC-32): tools, their calls, and tokens for Lanyard's own MCP server.
  "mcp_tools",
  "mcp_calls",
  "mcp_client_tokens",
  "mcp_tool_descriptions",
  "knowledge_documents",
  "audit_samples",
  // SPEC-31: client contacts, the knowledge agent's conversations, evaluation questions.
  "client_contacts",
  "knowledge_chats",
  "knowledge_chat_turns",
  "knowledge_chat_steps",
  // SPEC-35: the case copilot's action cards.
  "knowledge_chat_actions",
  "dataset_candidates",
  // SPEC-36: rule drafts from a client's policy, and their trail.
  "rule_drafts",
  "rule_draft_steps",
  // SPEC-31: the agency's client defaults (read only).
  "tenants",
];

const args = [
  "exec",
  "kysely-codegen",
  "--dialect",
  "postgres",
  "--url",
  `postgres://${user}:${password}@${host}:${port}/${database}`,
  "--include-pattern",
  `public.{${objects.join(",")}}`,
  "--date-parser",
  "string",
  "--numeric-parser",
  "string",
  "--out-file",
  "src/db/schema.generated.ts",
  "--log-level",
  "warn",
];
if (process.argv.includes("--check")) args.push("--verify");

const result = spawnSync("pnpm", args, { stdio: "inherit" });
process.exit(result.status ?? 1);
