// Shared pieces of the admin endpoints (SPEC-20, ADR-0039).
//
// Admin writes are the only changes the API makes to configuration tables. Each one is narrowly
// granted to the API role (migration 0008), validated against the contracts, and written in the
// same transaction as its `audit_log` entry, which names the actor, the target and what changed
// (never a personal value).
import type { UserRole } from "@lanyard/ts-common/contracts";
import { z } from "zod";

import type { AuthContext } from "../auth/service.js";
import { PG, pgErrorCode } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";

export const ADMIN: UserRole[] = ["admin"];
export const LEAD_OR_ADMIN: UserRole[] = ["compliance_lead", "admin"];

export const CLIENT_ID = z.string().regex(/^[a-z][a-z0-9_-]{0,62}$/);
export const ClientParams = z.strictObject({ id: CLIENT_ID });
export const UuidParams = z.strictObject({ id: z.uuid() });

export const scope = (auth: AuthContext) => ({ tenantId: auth.tenantId, userId: auth.userId });

export const iso = (value: unknown): string | null =>
  value == null ? null : new Date(value as string | Date).toISOString();

/** A unique-constraint failure as a 409 with a plain message. */
export async function conflictAs<T>(work: () => Promise<T>, message: string): Promise<T> {
  try {
    return await work();
  } catch (error) {
    if (pgErrorCode(error) === PG.UNIQUE_VIOLATION) throw new HttpProblem(409, message);
    throw error;
  }
}

/** Canonical JSON (sorted keys): the same content always hashes the same. */
export function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>)
      .filter(([, v]) => v !== undefined)
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(",")}}`;
  }
  return JSON.stringify(value);
}
