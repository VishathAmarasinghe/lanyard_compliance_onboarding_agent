// The browser's typed API client. Every response is parsed by its generated Zod schema, every
// unsafe request carries the CSRF token, and errors arrive as `ApiError` with the problem body.
// Calls go to same-origin `/v1`, so the session cookie is sent and never readable by scripts.
import {
  ActivityItemSchema,
  ActivityListResponseSchema,
  AgentRunEventsSchema,
  AgentRunListSchema,
  ApprovalListResponseSchema,
  AuditSampleListSchema,
  BatchApprovalResponseSchema,
  BatchDetailSchema,
  BatchListResponseSchema,
  CaseChatAcceptedSchema,
  CaseChatConversationSchema,
  CaseChatListSchema,
  CaseDetailSchema,
  CaseListResponseSchema,
  CaseRecordSchema,
  ClientContactListSchema,
  ClientInfoSchema,
  ClientListResponseSchema,
  ClientRulesResponseSchema,
  RuleDraftAcceptedSchema,
  RuleDraftListSchema,
  RuleDraftViewSchema,
  ClientSettingsResponseSchema,
  ClientTemplatesResponseSchema,
  CurrentUserSchema,
  DecisionAcceptedSchema,
  HandoffTestResponseSchema,
  KnowledgeChatAcceptedSchema,
  KnowledgeChatConversationSchema,
  KnowledgeDocumentContentSchema,
  KnowledgeDocumentListSchema,
  KnowledgeDocumentSchema,
  KnowledgeSearchResponseSchema,
  LoginResponseSchema,
  MailboxConnectResponseSchema,
  MailboxConnectionViewSchema,
  CaseClientActionListSchema,
  McpApproveResponseSchema,
  McpClientTokenCreatedSchema,
  McpClientTokenListSchema,
  McpClientTokenSchema,
  McpConnectionDetailSchema,
  McpConnectionListSchema,
  McpConnectionSchema,
  McpDiscoverResponseSchema,
  McpOAuthStartResponseSchema,
  PeopleImportResponseSchema,
  PersonDetailSchema,
  PersonListResponseSchema,
  RuleSetHistorySchema,
  SignedUrlResponseSchema,
  SignoffViewSchema,
  ToolListResponseSchema,
  UploadResponseSchema,
  UserListResponseSchema,
  type ApprovalDecision,
  type CaseActionConfirm,
  type CaseChatFeedback,
  type RescanRequest,
  type CaseListQuery,
  type CaseReviewDecision,
  type ClientContact,
  type ClientCreate,
  type ClientRulesUpdate,
  type ClientSettings,
  type ClientTemplatesUpdate,
  type EmailPurpose,
  type FieldCorrection,
  type HandoffDestination,
  type KnowledgeChatFeedback,
  type KnowledgeChatRequest,
  type KnowledgeSearchRequest,
  type LoginRequest,
  type McpApproveRequest,
  type McpClientTokenCreate,
  type McpConnectionCreate,
  type McpConnectionUpdate,
  type PersonCreate,
  type PersonUpdate,
  type PlacementCreate,
  type PlacementStatus,
  type PlacementUpdate,
  type RtwCheckRequest,
  type SharedRulesUpdate,
  type SignoffDecision,
  type UserCreate,
  type UserUpdate,
} from "@lanyard/ts-common/contracts";
import { z } from "zod";

import { ApiError } from "./errors";

export const CSRF_COOKIE = "lanyard_csrf";
export const CSRF_HEADER = "x-csrf-token";
const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function readCookie(
  name: string,
  source: string = typeof document === "undefined" ? "" : document.cookie,
): string | null {
  for (const part of source.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return decodeURIComponent(rest.join("="));
  }
  return null;
}

/** A multipart POST (uploads): the CSRF header, no JSON content type. */
async function postForm<S extends z.ZodType>(path: string, form: FormData, schema: S) {
  const headers: Record<string, string> = { accept: "application/json" };
  const csrf = readCookie(CSRF_COOKIE);
  if (csrf) headers[CSRF_HEADER] = csrf;
  const response = await fetch(`/v1${path}`, {
    method: "POST",
    body: form,
    headers,
    credentials: "same-origin",
  });
  if (!response.ok) throw await ApiError.from(response);
  return schema.parse(await response.json()) as z.output<S>;
}

export async function request<S extends z.ZodType>(
  path: string,
  schema: S | null,
  init: { method?: string; body?: unknown; signal?: AbortSignal } = {},
): Promise<z.output<S>> {
  const method = init.method ?? "GET";
  const headers: Record<string, string> = { accept: "application/json" };
  if (init.body !== undefined) headers["content-type"] = "application/json";
  if (UNSAFE.has(method)) {
    const csrf = readCookie(CSRF_COOKIE);
    if (csrf) headers[CSRF_HEADER] = csrf;
  }
  const response = await fetch(`/v1${path}`, {
    method,
    headers,
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    credentials: "same-origin",
    cache: "no-store",
    signal: init.signal,
  });
  if (!response.ok) throw await ApiError.from(response);
  if (schema === null || response.status === 204) return undefined as z.output<S>;
  return schema.parse(await response.json());
}

export function casesQueryString(query: CaseListQuery): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== null && value !== undefined && value !== "") params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

const enc = encodeURIComponent;
const SignoffRecorded = z.object({ status: z.literal("recorded"), decision: z.string() });

export const api = {
  login: (body: LoginRequest) =>
    request("/auth/login", LoginResponseSchema, { method: "POST", body }),
  logout: () => request("/auth/logout", null, { method: "POST" }),
  me: () => request("/auth/me", CurrentUserSchema),
  cases: (query: CaseListQuery, signal?: AbortSignal) =>
    request(`/cases${casesQueryString(query)}`, CaseListResponseSchema, { signal }),

  // Cases, review and approvals (SPEC-16, SPEC-17)
  case: (id: string, signal?: AbortSignal) =>
    request(`/cases/${enc(id)}`, CaseDetailSchema, { signal }),
  caseRecord: (id: string) => request(`/cases/${enc(id)}/record`, CaseRecordSchema),
  documentUrl: (caseId: string, documentId: string, partFileId?: string) =>
    request(
      `/cases/${enc(caseId)}/documents/${enc(documentId)}/url` +
        (partFileId ? `?part=${enc(partFileId)}` : ""),
      SignedUrlResponseSchema,
    ),
  review: (caseId: string, decision: CaseReviewDecision) =>
    request(`/cases/${enc(caseId)}/review`, DecisionAcceptedSchema, {
      method: "POST",
      body: decision,
    }),
  rtwCheck: (caseId: string, body: RtwCheckRequest) =>
    request(`/cases/${enc(caseId)}/rtw-check`, DecisionAcceptedSchema, { method: "POST", body }),
  correct: (caseId: string, body: FieldCorrection) =>
    request(`/cases/${enc(caseId)}/corrections`, DecisionAcceptedSchema, {
      method: "POST",
      body,
    }),
  // Rescans (SPEC-35): check the case again, or read one document again
  rescan: (caseId: string, body: RescanRequest) =>
    request(`/cases/${enc(caseId)}/rescan`, DecisionAcceptedSchema, { method: "POST", body }),
  rescanDocument: (caseId: string, documentId: string, reason: string) =>
    request(`/cases/${enc(caseId)}/documents/${enc(documentId)}/rescan`, DecisionAcceptedSchema, {
      method: "POST",
      body: { reason },
    }),
  reopen: (caseId: string, reason: string) =>
    request(`/cases/${enc(caseId)}/reopen`, DecisionAcceptedSchema, {
      method: "POST",
      body: { reason },
    }),
  approvals: (filters: {
    client_id?: string | null;
    email_purpose?: EmailPurpose | null;
    case_id?: string;
  }) =>
    request(
      `/approvals${query({ status: "pending", limit: 200, ...filters })}`,
      ApprovalListResponseSchema,
    ),
  decideApproval: (id: string, body: ApprovalDecision) =>
    request(`/approvals/${enc(id)}`, DecisionAcceptedSchema, { method: "POST", body }),
  batchApprove: (approvalIds: string[]) =>
    request("/approvals/batch", BatchApprovalResponseSchema, {
      method: "POST",
      body: { approval_ids: approvalIds },
    }),
  auditSamples: () => request("/audit-samples", AuditSampleListSchema),

  // Client sign-off (SPEC-18): no account, the link is the credential
  signoff: (token: string) => request(`/signoff/${enc(token)}`, SignoffViewSchema),
  decideSignoff: (token: string, body: SignoffDecision) =>
    request(`/signoff/${enc(token)}`, SignoffRecorded, { method: "POST", body }),

  // Roster batches (SPEC-19)
  batches: (clientId?: string | null) =>
    request(`/batches${query({ client_id: clientId, limit: 100 })}`, BatchListResponseSchema),
  batch: (id: string) => request(`/batches/${enc(id)}`, BatchDetailSchema),

  // Admin (SPEC-20)
  clients: () => request("/admin/clients", ClientListResponseSchema),
  createClient: (body: ClientCreate) =>
    request("/admin/clients", ClientInfoSchema, { method: "POST", body }),
  deleteClient: (id: string) => request(`/admin/clients/${enc(id)}`, null, { method: "DELETE" }),
  clientSettings: (id: string) =>
    request(`/admin/clients/${enc(id)}/settings`, ClientSettingsResponseSchema),
  saveClientSettings: (id: string, settings: ClientSettings) =>
    request(`/admin/clients/${enc(id)}/settings`, ClientSettingsResponseSchema, {
      method: "PUT",
      body: settings,
    }),
  setAutomation: (id: string, automationEnabled: boolean, note?: string) =>
    request(`/admin/clients/${enc(id)}/automation`, ClientSettingsResponseSchema, {
      method: "PUT",
      body: { automation_enabled: automationEnabled, note: note || null },
    }),
  clientRules: (id: string) =>
    request(`/admin/clients/${enc(id)}/rules`, ClientRulesResponseSchema),
  saveClientRules: (id: string, body: ClientRulesUpdate) =>
    request(`/admin/clients/${enc(id)}/rules`, ClientRulesResponseSchema, { method: "PUT", body }),
  users: () => request("/admin/users", UserListResponseSchema),
  createUser: (body: UserCreate) =>
    request("/admin/users", UserListResponseSchema, { method: "POST", body }),
  updateUser: (id: string, body: UserUpdate) =>
    request(`/admin/users/${enc(id)}`, UserListResponseSchema, { method: "PUT", body }),
  knowledge: () => request("/admin/knowledge", KnowledgeDocumentListSchema),
  knowledgeContent: (id: string) =>
    request(`/admin/knowledge/${enc(id)}/content`, KnowledgeDocumentContentSchema),
  setKnowledgeActive: (id: string, active: boolean) =>
    request(`/admin/knowledge/${enc(id)}`, KnowledgeDocumentSchema, {
      method: "PATCH",
      body: { active },
    }),
  deleteKnowledge: (id: string) =>
    request(`/admin/knowledge/${enc(id)}`, null, { method: "DELETE" }),
  searchKnowledge: (body: KnowledgeSearchRequest) =>
    request("/admin/knowledge/search", KnowledgeSearchResponseSchema, { method: "POST", body }),
  uploadPolicy: async (
    scope: string,
    file: File,
    stated: { version?: string; effectiveDate?: string } = {},
  ) => {
    const form = new FormData();
    form.set("purpose", "policy");
    form.set("scope", scope);
    // Used only when the document states no version or effective date itself (SPEC-31).
    if (stated.version) form.set("version", stated.version);
    if (stated.effectiveDate) form.set("effective_date", stated.effectiveDate);
    form.append("file", file, file.name);
    const headers: Record<string, string> = { accept: "application/json" };
    const csrf = readCookie(CSRF_COOKIE);
    if (csrf) headers[CSRF_HEADER] = csrf;
    const response = await fetch("/v1/intake/upload", {
      method: "POST",
      body: form,
      headers,
      credentials: "same-origin",
    });
    if (!response.ok) throw await ApiError.from(response);
    return UploadResponseSchema.parse(await response.json());
  },
  tools: () => request("/admin/tools", ToolListResponseSchema),
  setToolEnabled: (name: string, clientId: string, enabled: boolean) =>
    request(`/admin/tools/${enc(name)}/enablement`, ToolListResponseSchema, {
      method: "PUT",
      body: { client_id: clientId, enabled },
    }),
  // Open MCP (SPEC-32): connections, the AI review, approval, per-client switches, tokens.
  mcpConnections: () => request("/admin/mcp", McpConnectionListSchema),
  mcpConnection: (id: string) => request(`/admin/mcp/${enc(id)}`, McpConnectionDetailSchema),
  createMcpConnection: (body: McpConnectionCreate) =>
    request("/admin/mcp", McpConnectionSchema, { method: "POST", body }),
  updateMcpConnection: (id: string, body: McpConnectionUpdate) =>
    request(`/admin/mcp/${enc(id)}`, McpConnectionSchema, { method: "PATCH", body }),
  deleteMcpConnection: (id: string) => request(`/admin/mcp/${enc(id)}`, null, { method: "DELETE" }),
  discoverMcp: (id: string) =>
    request(`/admin/mcp/${enc(id)}/discover`, McpDiscoverResponseSchema, { method: "POST" }),
  reviewMcp: (id: string) =>
    request(`/admin/mcp/${enc(id)}/review`, z.object({ requested: z.number() }), {
      method: "POST",
    }),
  approveMcpTools: (id: string, body: McpApproveRequest) =>
    request(`/admin/mcp/${enc(id)}/tools/approve`, McpApproveResponseSchema, {
      method: "POST",
      body,
    }),
  approveMcpSuggested: (id: string) =>
    request(`/admin/mcp/${enc(id)}/tools/approve-suggested`, McpApproveResponseSchema, {
      method: "POST",
    }),
  declineMcpTools: (id: string, toolIds: string[]) =>
    request(`/admin/mcp/${enc(id)}/tools/decline`, McpApproveResponseSchema, {
      method: "POST",
      body: { tool_ids: toolIds },
    }),
  setMcpToolEnabled: (toolId: string, clientId: string, enabled: boolean) =>
    request(`/admin/mcp/tools/${enc(toolId)}/enablement`, McpConnectionDetailSchema, {
      method: "PUT",
      body: { client_id: clientId, enabled },
    }),
  setMcpServerEnabled: (id: string, clientId: string, enabled: boolean) =>
    request(`/admin/mcp/${enc(id)}/enablement`, McpConnectionDetailSchema, {
      method: "PUT",
      body: { client_id: clientId, enabled },
    }),
  startMcpSignIn: (id: string) =>
    request(`/admin/mcp/${enc(id)}/oauth/start`, McpOAuthStartResponseSchema, { method: "POST" }),
  mcpClientTokens: () => request("/admin/mcp/client-tokens", McpClientTokenListSchema),
  issueMcpClientToken: (body: McpClientTokenCreate) =>
    request("/admin/mcp/client-tokens", McpClientTokenCreatedSchema, { method: "POST", body }),
  revokeMcpClientToken: (id: string) =>
    request(`/admin/mcp/client-tokens/${enc(id)}`, McpClientTokenSchema, { method: "DELETE" }),
  caseClientActions: (caseId: string) =>
    request(`/cases/${enc(caseId)}/client-actions`, CaseClientActionListSchema),
  runClientAction: (caseId: string, actionId: string) =>
    request(`/cases/${enc(caseId)}/client-actions/${enc(actionId)}/run`, DecisionAcceptedSchema, {
      method: "POST",
    }),

  // Client set-up (SPEC-31 build 2): contacts, email wording, hand-off test
  clientContacts: (id: string) =>
    request(`/admin/clients/${enc(id)}/contacts`, ClientContactListSchema),
  saveClientContact: (id: string, body: ClientContact) =>
    request(`/admin/clients/${enc(id)}/contacts`, ClientContactListSchema, {
      method: "POST",
      body,
    }),
  removeClientContact: (id: string, email: string) =>
    request(`/admin/clients/${enc(id)}/contacts/${enc(email)}`, ClientContactListSchema, {
      method: "DELETE",
    }),
  clientTemplates: (id: string) =>
    request(`/admin/clients/${enc(id)}/templates`, ClientTemplatesResponseSchema),
  saveClientTemplates: (id: string, body: ClientTemplatesUpdate) =>
    request(`/admin/clients/${enc(id)}/templates`, ClientTemplatesResponseSchema, {
      method: "PUT",
      body,
    }),
  handoffTest: (id: string, destination: HandoffDestination) =>
    request(`/admin/clients/${enc(id)}/handoff-test`, HandoffTestResponseSchema, {
      method: "POST",
      body: { destination },
    }),

  // Rules (SPEC-31 build 4): every version of a layer, and the shared layers
  ruleHistory: (params: {
    layer: "country" | "agency" | "client";
    scope?: string;
    country?: string;
  }) => request(`/admin/rules/history${query(params)}`, RuleSetHistorySchema),
  saveSharedRules: (body: SharedRulesUpdate) =>
    request("/admin/rules/shared", RuleSetHistorySchema, { method: "PUT", body }),

  // People (SPEC-31 build 3)
  people: (
    params: { q?: string; client_id?: string | null; status?: PlacementStatus | null },
    signal?: AbortSignal,
  ) => request(`/people${query({ ...params, limit: 200 })}`, PersonListResponseSchema, { signal }),
  person: (id: string) => request(`/people/${enc(id)}`, PersonDetailSchema),
  createPerson: (body: PersonCreate) =>
    request("/people", PersonDetailSchema, { method: "POST", body }),
  updatePerson: (id: string, body: PersonUpdate) =>
    request(`/people/${enc(id)}`, PersonDetailSchema, { method: "PATCH", body }),
  addPlacement: (id: string, body: PlacementCreate) =>
    request(`/people/${enc(id)}/placements`, PersonDetailSchema, { method: "POST", body }),
  updatePlacement: (id: string, body: PlacementUpdate) =>
    request(`/placements/${enc(id)}`, PersonDetailSchema, { method: "PATCH", body }),
  importPeople: (clientId: string, file: File) => {
    const form = new FormData();
    form.set("client_id", clientId);
    form.append("file", file, file.name);
    return postForm("/people/import", form, PeopleImportResponseSchema);
  },

  // Rule drafts from a client's policy (SPEC-36): start, list, read, discard. Saving goes
  // through saveClientRules with `source_draft_id`.
  ruleDrafts: (clientId: string, signal?: AbortSignal) =>
    request(`/admin/clients/${enc(clientId)}/rule-drafts`, RuleDraftListSchema, { signal }),
  ruleDraft: (draftId: string, signal?: AbortSignal) =>
    request(`/admin/rule-drafts/${enc(draftId)}`, RuleDraftViewSchema, { signal }),
  startRuleDraft: (clientId: string, documentIds: string[] | null) =>
    request(`/admin/clients/${enc(clientId)}/rule-drafts`, RuleDraftAcceptedSchema, {
      method: "POST",
      body: { document_ids: documentIds },
    }),
  discardRuleDraft: (draftId: string) =>
    request(`/admin/rule-drafts/${enc(draftId)}/discard`, RuleDraftViewSchema, {
      method: "POST",
      body: {},
    }),

  // The knowledge test agent (SPEC-31 build 5)
  knowledgeChatSources: (clientId: string | null, asOf: string) =>
    request(
      `/admin/knowledge/chat/sources${query({ client_id: clientId, as_of: asOf })}`,
      KnowledgeDocumentListSchema,
    ),
  askKnowledge: (body: KnowledgeChatRequest) =>
    request("/admin/knowledge/chat", KnowledgeChatAcceptedSchema, { method: "POST", body }),
  knowledgeChat: (id: string, signal?: AbortSignal) =>
    request(`/admin/knowledge/chat/${enc(id)}`, KnowledgeChatConversationSchema, { signal }),
  knowledgeFeedback: (turnId: string, body: KnowledgeChatFeedback) =>
    request(
      `/admin/knowledge/chat/turns/${enc(turnId)}/feedback`,
      KnowledgeChatConversationSchema,
      {
        method: "POST",
        body,
      },
    ),

  // The case copilot (SPEC-35): ask, read, feedback, and the person's answer to each card
  caseChats: (caseId: string, signal?: AbortSignal) =>
    request(`/cases/${enc(caseId)}/chat`, CaseChatListSchema, { signal }),
  caseChat: (caseId: string, chatId: string, signal?: AbortSignal) =>
    request(`/cases/${enc(caseId)}/chat/${enc(chatId)}`, CaseChatConversationSchema, { signal }),
  askCase: (caseId: string, body: { conversation_id: string | null; message: string }) =>
    request(`/cases/${enc(caseId)}/chat`, CaseChatAcceptedSchema, { method: "POST", body }),
  caseChatFeedback: (caseId: string, turnId: string, body: CaseChatFeedback) =>
    request(
      `/cases/${enc(caseId)}/chat/turns/${enc(turnId)}/feedback`,
      CaseChatConversationSchema,
      { method: "POST", body },
    ),
  confirmCard: (caseId: string, chatId: string, actionId: string, body: CaseActionConfirm) =>
    request(
      `/cases/${enc(caseId)}/chat/${enc(chatId)}/actions/${enc(actionId)}/confirm`,
      CaseChatConversationSchema,
      { method: "POST", body },
    ),
  applyCard: (caseId: string, chatId: string, actionId: string) =>
    request(
      `/cases/${enc(caseId)}/chat/${enc(chatId)}/actions/${enc(actionId)}/apply`,
      CaseChatConversationSchema,
      { method: "POST" },
    ),
  cancelCard: (caseId: string, chatId: string, actionId: string) =>
    request(
      `/cases/${enc(caseId)}/chat/${enc(chatId)}/actions/${enc(actionId)}/cancel`,
      CaseChatConversationSchema,
      { method: "POST" },
    ),

  // Settings → Email (SPEC-28)
  mailbox: () => request("/admin/mailbox", MailboxConnectionViewSchema),
  connectMailbox: () =>
    request("/admin/mailbox/connect", MailboxConnectResponseSchema, { method: "POST" }),
  checkMailbox: () =>
    request("/admin/mailbox/check", MailboxConnectionViewSchema, { method: "POST" }),
  disconnectMailbox: () =>
    request("/admin/mailbox", MailboxConnectionViewSchema, { method: "DELETE" }),

  // The case agent's run trail (SPEC-33)
  agentRuns: (caseId: string, signal?: AbortSignal) =>
    request(`/cases/${enc(caseId)}/agent-runs`, AgentRunListSchema, { signal }),
  agentRunEvents: (runId: string, signal?: AbortSignal) =>
    request(`/agent-runs/${enc(runId)}/events`, AgentRunEventsSchema, { signal }),
  // The live activity board (SPEC-29)
  activity: (signal?: AbortSignal) => request("/activity", ActivityListResponseSchema, { signal }),
  activityItem: (id: string, signal?: AbortSignal) =>
    request(`/activity/${enc(id)}`, ActivityItemSchema, { signal }),
};
