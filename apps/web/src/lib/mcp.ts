// The MCP screens' rules (SPEC-32): connections anyone can add, the AI review's suggestions, the
// admin's approval and the per-client switches. A tool's description and schema come from the
// outside server: shown as plain text, never obeyed. The AI review only suggests; an admin
// approves, pinned to the contract they looked at. Approving a tool as Read when the review did
// not suggest Read needs the "I have read the full description" tick.
import type {
  McpAuthInput,
  McpAuthKind,
  McpConnectionState,
  McpRiskFlag,
  McpTool,
  McpToolApproveItem,
  McpToolGroup,
  McpToolHints,
  McpToolKind,
  McpToolState,
} from "@lanyard/ts-common/contracts";

type Tone = "neutral" | "info" | "warning" | "danger" | "success";

export const CONNECTION_STATE: Record<McpConnectionState, { label: string; tone: Tone }> = {
  registered: { label: "Not checked yet", tone: "neutral" },
  connected: { label: "Connected", tone: "success" },
  needs_sign_in: { label: "Needs sign-in", tone: "warning" },
  unreachable: { label: "Unreachable", tone: "danger" },
  disabled: { label: "Disabled", tone: "neutral" },
};

export const TOOL_STATE: Record<McpToolState, { label: string; tone: Tone }> = {
  pending: { label: "Needs review", tone: "warning" },
  approved: { label: "Approved", tone: "success" },
  changed: { label: "Changed: off", tone: "danger" },
  removed: { label: "Removed by the server", tone: "neutral" },
  declined: { label: "Declined", tone: "neutral" },
};

export const GROUP_LABEL: Record<McpToolGroup, string> = {
  reading_the_case: "Reading the case",
  checks: "Checks",
  rules_and_policy: "Rules and policy",
  outcome: "Outcome",
};

export const GROUPS: McpToolGroup[] = ["reading_the_case", "checks", "rules_and_policy", "outcome"];

export const RISK_LABEL: Record<McpRiskFlag, string> = {
  sends_messages: "Sends messages",
  deletes_or_cancels: "Deletes or cancels",
  moves_money: "Moves money",
  sends_personal_data: "Sends personal data",
  open_internet: "Reaches the open internet",
};

export const AUTH_KINDS: { kind: McpAuthKind; label: string; hint: string }[] = [
  { kind: "none", label: "No sign-in", hint: "The server is open to Lanyard." },
  { kind: "bearer", label: "Bearer token", hint: "Sent as Authorization: Bearer <token>." },
  {
    kind: "api_key",
    label: "API key",
    hint: "Sent in a header you name, with an optional prefix.",
  },
  { kind: "headers", label: "Custom headers", hint: "Name and value pairs sent on every call." },
  {
    kind: "oauth",
    label: "OAuth",
    hint: "Sign in at the server's own page. Without a client ID, Lanyard registers itself.",
  },
  {
    kind: "secret_ref",
    label: "Secret reference",
    hint: "For operators: secret://name from the server's secret store.",
  },
];

/** What the sign-in form holds; secret fields left empty keep what is stored. */
export interface SignInForm {
  kind: McpAuthKind;
  token: string;
  header: string;
  prefix: string;
  value: string;
  headers: { name: string; value: string }[];
  clientId: string;
  clientSecret: string;
  scopes: string;
  reference: string;
}

export const EMPTY_SIGN_IN: SignInForm = {
  kind: "none",
  token: "",
  header: "X-API-Key",
  prefix: "",
  value: "",
  headers: [{ name: "", value: "" }],
  clientId: "",
  clientSecret: "",
  scopes: "",
  reference: "",
};

const blank = (text: string) => (text.trim() ? text.trim() : null);

/** The contract's sign-in from the form. On an edit, an empty secret keeps the stored one. */
export function authInput(form: SignInForm): McpAuthInput {
  switch (form.kind) {
    case "none":
      return { kind: "none" };
    case "bearer":
      return { kind: "bearer", token: blank(form.token) };
    case "api_key":
      return {
        kind: "api_key",
        header: form.header.trim() || "X-API-Key",
        prefix: form.prefix ? form.prefix : null,
        value: blank(form.value),
      };
    case "headers":
      return {
        kind: "headers",
        headers: form.headers
          .filter((h) => h.name.trim())
          .map((h) => ({ name: h.name.trim(), value: blank(h.value) })),
      };
    case "oauth":
      return {
        kind: "oauth",
        client_id: blank(form.clientId),
        client_secret: blank(form.clientSecret),
        scopes: blank(form.scopes),
      };
    case "secret_ref":
      return { kind: "secret_ref", reference: form.reference.trim() };
  }
}

/** The approval an admin starts from: the review's suggestion, or Write with the defaults. */
export interface ApprovalDraft {
  kind: McpToolKind;
  group: McpToolGroup;
  timeoutS: number;
  ratePerMinute: number;
  descriptionRead: boolean;
}

export function draftFor(tool: McpTool): ApprovalDraft {
  const approval = tool.approval;
  const suggestion = tool.suggestion;
  return {
    kind: approval?.kind ?? suggestion?.kind ?? "write",
    group: approval?.group ?? suggestion?.group ?? "outcome",
    timeoutS: approval?.timeout_s ?? 15,
    ratePerMinute: approval?.rate_per_minute ?? 30,
    descriptionRead: false,
  };
}

/** Read lets the agent call a tool by itself: unless the review suggested Read, the admin must
 * confirm they read every word of the description. */
export function needsReadTick(tool: McpTool, kind: McpToolKind): boolean {
  return kind === "read" && tool.suggestion?.kind !== "read";
}

export function approvable(tool: McpTool, draft: ApprovalDraft): string | null {
  if (tool.state === "removed") return "The server no longer offers this tool.";
  if (needsReadTick(tool, draft.kind) && !draft.descriptionRead) {
    return "Tick 'I have read the full description' to approve it as Read.";
  }
  return null;
}

export function approveItem(tool: McpTool, draft: ApprovalDraft): McpToolApproveItem {
  return {
    tool_id: tool.tool_id,
    kind: draft.kind,
    group: draft.group,
    timeout_s: draft.timeoutS,
    rate_per_minute: draft.ratePerMinute,
    context_inputs: draft.kind === "read" ? (tool.suggestion?.context_inputs ?? {}) : null,
    description_read: draft.descriptionRead,
    sha256: tool.contract_sha256,
  };
}

/** Tools "Approve suggestions" would approve: suggested, for this version, not flagged. */
export function suggestedReady(tools: readonly McpTool[]): McpTool[] {
  return tools.filter(
    (t) =>
      (t.state === "pending" || t.state === "changed") &&
      t.suggestion !== null &&
      t.suggestion !== undefined &&
      t.suggestion.for_sha256 === t.contract_sha256 &&
      !t.suggestion.check_this,
  );
}

/** The server's hints as short words, for the review card. */
export function hintWords(hints: McpToolHints | undefined): string[] {
  if (!hints) return [];
  const words: string[] = [];
  if (hints.read_only_hint === true) words.push("says it only reads");
  if (hints.read_only_hint === false) words.push("says it changes things");
  if (hints.destructive_hint === true) words.push("says it is destructive");
  if (hints.idempotent_hint === true) words.push("safe to repeat");
  if (hints.open_world_hint === true) words.push("reaches outside systems");
  return words;
}

export function enabledFor(tool: McpTool, clientId: string): boolean {
  return (tool.clients ?? []).some((c) => c.client_id === clientId && c.enabled);
}

/** Setup lines for an outside assistant, with the token shown once. */
export function snippets(endpoint: string, token: string): { label: string; text: string }[] {
  const json = JSON.stringify(
    {
      mcpServers: {
        lanyard: { type: "http", url: endpoint, headers: { Authorization: `Bearer ${token}` } },
      },
    },
    null,
    2,
  );
  return [
    {
      label: "Claude Code",
      text: `claude mcp add --transport http lanyard ${endpoint} --header "Authorization: Bearer ${token}"`,
    },
    { label: "Cursor (.cursor/mcp.json)", text: json },
    { label: "Any MCP client (JSON)", text: json },
  ];
}

/** The `?signin=` outcome the OAuth callback sends back, in words. */
export function signInMessage(params: URLSearchParams): { ok: boolean; text: string } | null {
  const outcome = params.get("signin");
  if (!outcome) return null;
  if (outcome === "ok") return { ok: true, text: "Signed in. Its tools are being listed." };
  return { ok: false, text: params.get("reason") ?? "The sign-in did not finish; try again." };
}

/** The built-in tools' groups on the Tools page (SPEC-32 section 5). */
export const BUILTIN_GROUP: Record<string, McpToolGroup> = {
  list_attachments: "reading_the_case",
  read_document: "reading_the_case",
  find_past_placement: "reading_the_case",
  resolve_client: "reading_the_case",
  resolve_institution: "reading_the_case",
  validate_nic: "checks",
  check_passport_mrz: "checks",
  compare_names: "checks",
  compare_fields: "checks",
  check_dates: "checks",
  check_university: "checks",
  check_public_holiday: "checks",
  get_client_rules: "rules_and_policy",
  search_policy: "rules_and_policy",
  draft_email: "outcome",
  request_human_review: "outcome",
  propose_route: "outcome",
};

export function builtinGroup(name: string): McpToolGroup {
  return BUILTIN_GROUP[name] ?? "checks";
}

/** A server's switch for one client: on when every approved tool is on, mixed when some are. */
export function serverSwitch(
  tools: readonly { state: McpToolState; clients?: { client_id: string; enabled: boolean }[] }[],
  clientId: string,
): "on" | "off" | "mixed" {
  const approved = tools.filter((t) => t.state === "approved");
  if (approved.length === 0) return "off";
  const on = approved.filter((t) =>
    (t.clients ?? []).some((c) => c.client_id === clientId && c.enabled),
  ).length;
  if (on === 0) return "off";
  return on === approved.length ? "on" : "mixed";
}
