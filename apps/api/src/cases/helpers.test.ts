import { describe, expect, it } from "vitest";

import { HttpProblem } from "../http/problem.js";
import { decodeCursor, decodeNewestCursor, encodeCursor, encodeNewestCursor } from "./cursor.js";
import { clip, normaliseMoney, TIMELINE_SUMMARY_MAX } from "./mappers.js";
import { checkSlug } from "./record.js";
import { workingDaysBetween } from "./working-days.js";

describe("inbox cursor", () => {
  it("round-trips a sort key", () => {
    const key = {
      triageRank: 1,
      priorityRank: 0,
      startDate: "2026-12-14",
      reviewDueAt: "2026-11-28T10:00:00.000Z",
      caseId: "TB-2026-0142",
    };
    expect(decodeCursor(encodeCursor(key))).toEqual(key);
  });

  it("refuses a tampered cursor with 400", () => {
    expect(() => decodeCursor("not-a-cursor")).toThrow(HttpProblem);
    const bad = Buffer.from(JSON.stringify([0, "x", "y", "DROP TABLE"])).toString("base64url");
    expect(() => decodeCursor(bad)).toThrow(HttpProblem);
  });

  it("round-trips a newest-first key, and each order refuses the other's cursor", () => {
    const key = { createdAt: "2026-11-29T02:23:30.731Z", caseId: "TB-2026-0540" };
    expect(decodeNewestCursor(encodeNewestCursor(key))).toEqual(key);
    expect(() => decodeCursor(encodeNewestCursor(key))).toThrow(HttpProblem);
    const urgency = encodeCursor({
      triageRank: 0,
      priorityRank: 1,
      startDate: "9999-12-31",
      reviewDueAt: "9999-12-31T00:00:00.000Z",
      caseId: "TB-2026-0540",
    });
    expect(() => decodeNewestCursor(urgency)).toThrow(HttpProblem);
  });
});

describe("working days", () => {
  it("skips weekends", () => {
    // 2026-11-27 is a Friday.
    expect(workingDaysBetween("2026-11-27", "2026-11-27")).toBe(0);
    expect(workingDaysBetween("2026-11-27", "2026-11-30")).toBe(1);
    expect(workingDaysBetween("2026-11-27", "2026-12-04")).toBe(5);
    expect(workingDaysBetween("2026-11-30", "2026-11-27")).toBe(-1);
  });
});

describe("record helpers", () => {
  it("turns requirement IDs into check slugs", () => {
    expect(checkSlug("agency.photo_id")).toBe("agency_photo_id");
    expect(checkSlug("lk.police-clearance")).toBe("lk_police-clearance");
  });

  it("formats money for the contract", () => {
    expect(normaliseMoney("0.012300")).toBe("0.0123");
    expect(normaliseMoney(null)).toBe("0");
    expect(normaliseMoney("12")).toBe("12");
  });
});

describe("timeline summary", () => {
  it("cuts a stored summary to the contract's limit instead of failing the page", () => {
    const long = "x".repeat(TIMELINE_SUMMARY_MAX + 500);
    const cut = clip(long, TIMELINE_SUMMARY_MAX);
    expect(cut).toHaveLength(TIMELINE_SUMMARY_MAX);
    expect(cut.endsWith("…")).toBe(true);
    expect(clip("Checking pass 1 finished", TIMELINE_SUMMARY_MAX)).toBe("Checking pass 1 finished");
  });
});
