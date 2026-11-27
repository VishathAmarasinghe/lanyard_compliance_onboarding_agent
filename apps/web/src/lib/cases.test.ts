import { describe, expect, it } from "vitest";

import { casesQueryString, readCookie } from "./api/client";
import { isOverdue, startText, timeLeft } from "./cases";

const now = new Date("2026-11-27T09:00:00Z");

describe("urgency in plain words", () => {
  it("describes the start date", () => {
    expect(startText(0)).toBe("Starts today");
    expect(startText(1)).toBe("Starts in 1 working day");
    expect(startText(3)).toBe("Starts in 3 working days");
    expect(startText(-2)).toBe("Started 2 working days ago");
    expect(startText(null)).toBeNull();
  });

  it("describes the review deadline", () => {
    expect(timeLeft("2026-11-27T12:00:00Z", now)).toBe("3h left");
    expect(timeLeft("2026-11-27T09:45:00Z", now)).toBe("45m left");
    expect(timeLeft("2026-11-27T07:00:00Z", now)).toBe("overdue 2h");
    expect(timeLeft("2026-11-30T09:00:00Z", now)).toBe("3d left");
    expect(isOverdue("2026-11-27T08:59:00Z", now)).toBe(true);
  });
});

describe("api client helpers", () => {
  it("reads the CSRF cookie", () => {
    expect(readCookie("lanyard_csrf", "a=1; lanyard_csrf=tok%3Den; b=2")).toBe("tok=en");
    expect(readCookie("missing", "a=1")).toBeNull();
  });

  it("builds the inbox query string without empty filters", () => {
    expect(
      casesQueryString({ attention: true, client_id: null, state: "needs_review", limit: 50 }),
    ).toBe("?attention=true&state=needs_review&limit=50");
  });
});
