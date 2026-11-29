// Keyset cursors for the inbox (architecture section 18: lists use cursor paging; ADR-0046).
//
// Two orders:
// - `urgency` (the default): triage cases first (nothing moves until a person chooses the
//   placement), then priority, start date, time left, and case ID as the tie-breaker. Missing
//   dates sort last, so they are encoded as far-future sentinels.
// - `newest`: the newest case first, then case ID.
// A cursor carries the sort key of the last row on a page; the next page starts strictly after
// it. A cursor from one order is refused by the other.
import { HttpProblem } from "../http/problem.js";

export const NO_START_DATE = "9999-12-31";
export const NO_DEADLINE = "9999-12-31T00:00:00.000Z";

export interface InboxSortKey {
  triageRank: number;
  priorityRank: number;
  startDate: string;
  reviewDueAt: string;
  caseId: string;
}

export interface NewestSortKey {
  createdAt: string;
  caseId: string;
}

const CASE_ID = /^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

function encode(value: unknown[]): string {
  return Buffer.from(JSON.stringify(value)).toString("base64url");
}

function decode(cursor: string): unknown[] | null {
  try {
    const value: unknown = JSON.parse(Buffer.from(cursor, "base64url").toString("utf8"));
    return Array.isArray(value) ? (value as unknown[]) : null;
  } catch {
    return null;
  }
}

function invalid(): never {
  throw new HttpProblem(400, "The cursor is not valid; start again from the first page.");
}

const isInt = (value: unknown): value is number =>
  typeof value === "number" && Number.isInteger(value);
const isInstant = (value: unknown): value is string =>
  typeof value === "string" && !Number.isNaN(Date.parse(value));
const isCaseId = (value: unknown): value is string =>
  typeof value === "string" && CASE_ID.test(value);

export function encodeCursor(key: InboxSortKey): string {
  return encode([
    "u",
    key.triageRank,
    key.priorityRank,
    key.startDate,
    key.reviewDueAt,
    key.caseId,
  ]);
}

export function decodeCursor(cursor: string): InboxSortKey {
  const value = decode(cursor);
  if (value?.length === 6 && value[0] === "u") {
    const [, triageRank, priorityRank, startDate, reviewDueAt, caseId] = value;
    if (
      isInt(triageRank) &&
      isInt(priorityRank) &&
      typeof startDate === "string" &&
      DATE.test(startDate) &&
      isInstant(reviewDueAt) &&
      isCaseId(caseId)
    ) {
      return { triageRank, priorityRank, startDate, reviewDueAt, caseId };
    }
  }
  return invalid();
}

export function encodeNewestCursor(key: NewestSortKey): string {
  return encode(["n", key.createdAt, key.caseId]);
}

export function decodeNewestCursor(cursor: string): NewestSortKey {
  const value = decode(cursor);
  if (value?.length === 3 && value[0] === "n") {
    const [, createdAt, caseId] = value;
    if (isInstant(createdAt) && isCaseId(caseId)) return { createdAt, caseId };
  }
  return invalid();
}
