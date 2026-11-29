// The browser's typed API client. Every response is parsed by its generated Zod schema, every
// unsafe request carries the CSRF token, and errors arrive as `ApiError` with the problem body.
// Calls go to same-origin `/v1`, so the session cookie is sent and never readable by scripts.
import {
  ActivityItemSchema,
  ActivityListResponseSchema,
  ApprovalListResponseSchema,
  AuditSampleListSchema,
  BatchApprovalResponseSchema,
  BatchDetailSchema,
  BatchListResponseSchema,
  CaseDetailSchema,
  CaseListResponseSchema,
  CaseRecordSchema,
  ClientInfoSchema,
  ClientListResponseSchema,
  ClientRulesResponseSchema,
  ClientSettingsResponseSchema,
  CurrentUserSchema,
  DecisionAcceptedSchema,
  KnowledgeDocumentContentSchema,
  KnowledgeDocumentListSchema,
  KnowledgeDocumentSchema,
  KnowledgeSearchResponseSchema,
  LoginResponseSchema,
  MailboxConnectResponseSchema,
  MailboxConnectionViewSchema,
  McpConnectionDetailSchema,
  McpConnectionListSchema,
  McpConnectionSchema,
  McpDiscoverResponseSchema,
  SignedUrlResponseSchema,
  SignoffViewSchema,
  ToolListResponseSchema,
  UploadResponseSchema,
  UserListResponseSchema,
  type ApprovalDecision,
  type CaseListQuery,
  type CaseReviewDecision,
  type ClientCreate,
  type ClientRulesUpdate,
  type ClientSettings,
  type EmailPurpose,
  type FieldCorrection,
  type KnowledgeSearchRequest,
  type LoginRequest,
  type McpAllowlistRequest,
  type McpConnectionCreate,
  type RtwCheckRequest,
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
  documentUrl: (caseId: string, documentId: string) =>
    request(`/cases/${enc(caseId)}/documents/${enc(documentId)}/url`, SignedUrlResponseSchema),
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
  uploadPolicy: async (scope: string, file: File) => {
    const form = new FormData();
    form.set("purpose", "policy");
    form.set("scope", scope);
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
  mcpConnections: () => request("/admin/mcp", McpConnectionListSchema),
  mcpConnection: (id: string) => request(`/admin/mcp/${enc(id)}`, McpConnectionDetailSchema),
  createMcpConnection: (body: McpConnectionCreate) =>
    request("/admin/mcp", McpConnectionSchema, { method: "POST", body }),
  discoverMcp: (id: string) =>
    request(`/admin/mcp/${enc(id)}/discover`, McpDiscoverResponseSchema, { method: "POST" }),
  allowlistMcp: (id: string, body: McpAllowlistRequest) =>
    request(`/admin/mcp/${enc(id)}/allowlist`, McpConnectionDetailSchema, {
      method: "PUT",
      body,
    }),

  // Settings → Email (SPEC-28)
  mailbox: () => request("/admin/mailbox", MailboxConnectionViewSchema),
  connectMailbox: () =>
    request("/admin/mailbox/connect", MailboxConnectResponseSchema, { method: "POST" }),
  checkMailbox: () =>
    request("/admin/mailbox/check", MailboxConnectionViewSchema, { method: "POST" }),
  disconnectMailbox: () =>
    request("/admin/mailbox", MailboxConnectionViewSchema, { method: "DELETE" }),

  // The live activity board (SPEC-29)
  activity: (signal?: AbortSignal) => request("/activity", ActivityListResponseSchema, { signal }),
  activityItem: (id: string, signal?: AbortSignal) =>
    request(`/activity/${enc(id)}`, ActivityItemSchema, { signal }),
};
