import { ActivityItemSchema } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import { canSeeActivity } from "../stream/routes.js";
import { isStalled, stepsByCard, toActivityItem } from "./mappers.js";
import {
  cardSender,
  cardSubject,
  clip,
  receivedDetail,
  type ActivityRow,
  type ActivityStepRow,
} from "./repository.js";

const NOW = new Date("2026-11-29T08:00:00.000Z");

function row(overrides: Partial<ActivityRow> = {}): ActivityRow {
  return {
    id: "0197c0de-0000-7000-8000-0000000000a1",
    tenant_id: "talentbridge",
    kind: "email",
    status: "running",
    title: "My documents",
    sender: "kasun.perera@example.test",
    subject: "My documents",
    file_count: 1,
    case_id: "TB-2026-0540",
    client_id: "orbit",
    client_name: "Orbit Telecom",
    outcome: null,
    trace_id: "0123456789abcdef0123456789abcdef",
    started_at: "2026-11-29T07:59:00.000Z" as unknown as Date,
    finished_at: null,
    updated_at: "2026-11-29T07:59:30.000Z" as unknown as Date,
    ...overrides,
  };
}

const step = (overrides: Partial<ActivityStepRow> = {}): ActivityStepRow => ({
  activity_id: "0197c0de-0000-7000-8000-0000000000a1",
  id: "0197c0de-0000-7000-8000-0000000000b1",
  stage: "received",
  status: "done",
  label: "Email received",
  detail: "1 file attached",
  started_at: "2026-11-29T07:59:00.000Z" as unknown as Date,
  finished_at: "2026-11-29T07:59:00.000Z" as unknown as Date,
  ...overrides,
});

describe("activity cards", () => {
  const options = {
    now: NOW,
    stallMinutes: 15,
    traceUrlTemplate: "https://langfuse.example.test/trace/{trace_id}",
  };

  it("maps a row and its steps to a valid contract item, numbering the steps", () => {
    const item = toActivityItem(
      row(),
      [step(), step({ stage: "scanned", status: "running" })],
      options,
    );
    expect(ActivityItemSchema.parse(item)).toEqual(item);
    expect(item.steps?.map((s) => s.seq)).toEqual([1, 2]);
    expect(item.trace_url).toBe(
      "https://langfuse.example.test/trace/0123456789abcdef0123456789abcdef",
    );
  });

  it("shows a running card that has not moved for the stall time as stalled", () => {
    const old = row({ updated_at: "2026-11-29T07:30:00.000Z" as unknown as Date });
    expect(isStalled(old, NOW, 15)).toBe(true);
    const item = toActivityItem(old, [], options);
    expect(item.status).toBe("stalled");
    expect(item.outcome).toBe("Taking longer than expected");
    expect(isStalled(row(), NOW, 15)).toBe(false);
    expect(
      isStalled(row({ status: "done", updated_at: "2026-11-29T01:00:00Z" as never }), NOW, 15),
    ).toBe(false);
  });

  it("groups steps by card in query order", () => {
    const grouped = stepsByCard([
      step({ id: "a" }),
      step({ id: "b", activity_id: "other" }),
      step({ id: "c" }),
    ]);
    expect(grouped.get("0197c0de-0000-7000-8000-0000000000a1")?.map((s) => s.id)).toEqual([
      "a",
      "c",
    ]);
  });

  it("masks the subject and keeps one line of at most 200 characters", () => {
    expect(cardSubject("Passport N1234567, born 17/04/1991, kasun@example.test")).toBe(
      "Passport [PASSPORT], born [DOB], ***@example.test",
    );
    expect(cardSubject("a\n\n  b")).toBe("a b");
    expect(cardSubject("x".repeat(500))?.length).toBe(200);
    expect(cardSubject("   ")).toBeNull();
    expect(clip("abc", 2)).toBe("a…");
  });

  it("keeps only a plain sender address", () => {
    expect(cardSender("Kasun@Example.test")).toBe("kasun@example.test");
    expect(cardSender("not an address")).toBeNull();
    expect(cardSender("")).toBeNull();
  });

  it("describes what arrived", () => {
    expect(receivedDetail(0, 0)).toBe("No files attached");
    expect(receivedDetail(1, 0)).toBe("1 file attached");
    expect(receivedDetail(3, 1)).toBe("3 files attached; 1 refused at intake (type or size)");
  });
});

describe("activity stream visibility", () => {
  const event = {
    tenant_id: "talentbridge",
    activity_id: "0197c0de-0000-7000-8000-0000000000a1",
    client_id: "orbit" as string | null,
    has_case: true,
    changed_at: NOW.toISOString(),
  };
  const lumioOnly = new Set(["lumio"]);

  it("follows the client rule for coordinators, and shows triage to everyone", () => {
    expect(canSeeActivity(event, "talentbridge", lumioOnly, "coordinator")).toBe(false);
    expect(
      canSeeActivity({ ...event, client_id: "lumio" }, "talentbridge", lumioOnly, "coordinator"),
    ).toBe(true);
    expect(
      canSeeActivity({ ...event, client_id: null }, "talentbridge", lumioOnly, "coordinator"),
    ).toBe(true);
  });

  it("shows a card with no case to compliance leads and admins only", () => {
    const refused = { ...event, client_id: null, has_case: false };
    expect(canSeeActivity(refused, "talentbridge", lumioOnly, "coordinator")).toBe(false);
    expect(canSeeActivity(refused, "talentbridge", new Set(), "compliance_lead")).toBe(true);
    expect(canSeeActivity(refused, "talentbridge", new Set(), "admin")).toBe(true);
  });

  it("never crosses tenants", () => {
    expect(canSeeActivity(event, "rival", new Set(["orbit"]), "admin")).toBe(false);
  });
});
