// The browser's typed API client. Every response is parsed by its generated Zod schema, every
// unsafe request carries the CSRF token, and errors arrive as `ApiError` with the problem body.
// Calls go to same-origin `/v1`, so the session cookie is sent and never readable by scripts.
import {
  CaseListResponseSchema,
  CurrentUserSchema,
  LoginResponseSchema,
  type CaseListQuery,
  type LoginRequest,
} from "@lanyard/ts-common/contracts";
import type { z } from "zod";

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

export const api = {
  login: (body: LoginRequest) =>
    request("/auth/login", LoginResponseSchema, { method: "POST", body }),
  logout: () => request("/auth/logout", null, { method: "POST" }),
  me: () => request("/auth/me", CurrentUserSchema),
  cases: (query: CaseListQuery, signal?: AbortSignal) =>
    request(`/cases${casesQueryString(query)}`, CaseListResponseSchema, { signal }),
};
