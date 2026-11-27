// Keyset cursors for the inbox (architecture section 18: lists use cursor paging).
//
// The inbox is ordered by urgency: priority, then start date, then time left, then case ID as the
// tie-breaker. A cursor carries the sort key of the last row on a page; the next page starts
// strictly after it. Missing dates sort last, so they are encoded as far-future sentinels.
import { HttpProblem } from "../http/problem.js";

export const NO_START_DATE = "9999-12-31";
export const NO_DEADLINE = "9999-12-31T00:00:00.000Z";

export interface InboxSortKey {
  priorityRank: number;
  startDate: string;
  reviewDueAt: string;
  caseId: string;
}

const CASE_ID = /^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

export function encodeCursor(key: InboxSortKey): string {
  return Buffer.from(
    JSON.stringify([key.priorityRank, key.startDate, key.reviewDueAt, key.caseId]),
  ).toString("base64url");
}

export function decodeCursor(cursor: string): InboxSortKey {
  try {
    const value: unknown = JSON.parse(Buffer.from(cursor, "base64url").toString("utf8"));
    if (Array.isArray(value) && value.length === 4) {
      const [priorityRank, startDate, reviewDueAt, caseId] = value as unknown[];
      if (
        typeof priorityRank === "number" &&
        Number.isInteger(priorityRank) &&
        typeof startDate === "string" &&
        DATE.test(startDate) &&
        typeof reviewDueAt === "string" &&
        !Number.isNaN(Date.parse(reviewDueAt)) &&
        typeof caseId === "string" &&
        CASE_ID.test(caseId)
      ) {
        return { priorityRank, startDate, reviewDueAt, caseId };
      }
    }
  } catch {
    // fall through to the problem below
  }
  throw new HttpProblem(400, "The cursor is not valid; start again from the first page.");
}
