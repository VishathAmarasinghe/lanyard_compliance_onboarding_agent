import type { ActivityItem } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import {
  currentStep,
  duration,
  elapsed,
  fileText,
  headline,
  leavesIn,
  subjectOf,
  tally,
} from "./activity";

const NOW = new Date("2026-11-29T08:00:00.000Z");

const running: ActivityItem = {
  id: "0197c0de-0000-7000-8000-0000000000a1",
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
  trace_url: null,
  started_at: "2026-11-29T07:59:50.000Z",
  finished_at: null,
  updated_at: "2026-11-29T07:59:55.000Z",
  steps: [
    {
      seq: 1,
      stage: "received",
      status: "done",
      label: "Email received",
      detail: "1 file attached",
      started_at: "2026-11-29T07:59:50.000Z",
      finished_at: "2026-11-29T07:59:50.000Z",
    },
    {
      seq: 2,
      stage: "agent",
      status: "running",
      label: "Agent checking (pass 1)",
      detail: null,
      started_at: "2026-11-29T07:59:52.000Z",
      finished_at: null,
    },
    {
      seq: 3,
      stage: "tool",
      status: "done",
      label: "Reading a document",
      detail: null,
      started_at: "2026-11-29T07:59:53.000Z",
      finished_at: "2026-11-29T07:59:54.000Z",
    },
  ],
};

const done: ActivityItem = {
  ...running,
  id: "0197c0de-0000-7000-8000-0000000000a2",
  status: "done",
  outcome: "Needs review: waiting for a person",
  finished_at: "2026-11-29T07:00:00.000Z",
};

describe("the Live page (SPEC-29)", () => {
  it("says durations the way people do", () => {
    expect(duration(400)).toBe("0.4s");
    expect(duration(6_000)).toBe("6s");
    expect(duration(130_000)).toBe("2m 10s");
    expect(duration(120_000)).toBe("2m");
    expect(duration(3_900_000)).toBe("1h 5m");
    expect(duration(-1)).toBe("");
  });

  it("measures a running card up to now and a finished one to its end", () => {
    expect(elapsed(running.started_at, null, NOW)).toBe("10s");
    expect(elapsed("2026-11-29T07:59:50.000Z", "2026-11-29T07:59:56.000Z", NOW)).toBe("6s");
  });

  it("shows the step a running card is on, and how a finished one ended", () => {
    expect(currentStep(running)?.label).toBe("Agent checking (pass 1)");
    expect(headline(running)).toBe("Agent checking (pass 1)…");
    expect(headline(done)).toBe("Needs review: waiting for a person");
    expect(headline({ ...running, steps: [] })).toBe("Starting");
    expect(headline({ ...done, outcome: null, status: "failed" })).toBe("Failed");
  });

  it("names an email by its subject and other work by its title", () => {
    expect(subjectOf(running)).toBe("My documents");
    expect(subjectOf({ ...running, subject: null })).toBe("My documents");
    expect(subjectOf({ ...running, kind: "timer", title: "Reminder to the candidate" })).toBe(
      "Reminder to the candidate",
    );
  });

  it("says when a finished card leaves the board", () => {
    expect(leavesIn(done, 3, NOW)).toBe("leaves in 2h");
    expect(leavesIn(done, 1, NOW)).toBe("leaving now");
    expect(leavesIn(running, 3, NOW)).toBeNull();
  });

  it("counts files and cards", () => {
    expect(fileText(0)).toBe("no files");
    expect(fileText(1)).toBe("1 file");
    expect(fileText(3)).toBe("3 files");
    expect(fileText(null)).toBeNull();
    expect(tally([running, done, done])).toMatchObject({ running: 1, done: 2, failed: 0 });
  });
});
