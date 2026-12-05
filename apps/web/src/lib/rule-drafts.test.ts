import type { BoundaryRow, Requirement, RuleDraftView } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import {
  boundaryGroups,
  conversions,
  formRequirements,
  provenanceText,
  replaySummary,
} from "./rule-drafts";

const police: Requirement = {
  requirement_id: "harbour.police_clearance",
  title: "Police clearance",
  document_type: "police_clearance",
  contract_types: [],
  conditions: { max_age_days: 90, accepted_types: [], pending_allowed_until_day: null },
  required_checks: [],
  coordinator_verification: false,
};
const nda: Requirement = { ...police, requirement_id: "harbour.nda", document_type: "signed_nda" };

const view = (overrides: Partial<RuleDraftView> = {}): RuleDraftView =>
  ({
    summary: {
      draft_id: "d",
      client_id: "harbour",
      status: "ready",
      created_at: "2026-12-04T09:00:00Z",
    },
    draft: {
      client_id: "harbour",
      requirements: [
        {
          requirement: police,
          citations: [],
          conversions: [{ field: "max_age_days", phrase: "3 months", days: 90 }],
        },
      ],
    },
    ...overrides,
  }) as RuleDraftView;

const row = (id: string, passed: boolean): BoundaryRow =>
  ({ requirement_id: id, passed, kind: "missing", case: "x" }) as BoundaryRow;

describe("rule drafts", () => {
  it("opens the drafted requirements and keeps the client's other items", () => {
    const old = { ...police, title: "Old title" };
    expect(formRequirements(view(), [old, nda]).map((r) => r.requirement_id)).toEqual([
      "harbour.police_clearance",
      "harbour.nda",
    ]);
    expect(formRequirements(view(), [old])[0]?.title).toBe("Police clearance");
  });

  it("shows each converted period", () => {
    const drafted = view().draft!.requirements![0]!;
    expect(conversions(drafted)).toEqual(["3 months → 90 days"]);
    expect(
      conversions({
        ...drafted,
        conversions: [{ field: "max_age_days", phrase: "90 days", days: 90 }],
      }),
    ).toEqual(["90 days"]);
    expect(
      conversions({
        ...drafted,
        conversions: [{ field: "pending_allowed_until_day", phrase: "day 14", days: 14 }],
      }),
    ).toEqual(["day 14"]);
  });

  it("puts a requirement whose rows fail first", () => {
    const groups = boundaryGroups([row("a", true), row("b", false), row("a", true)]);
    expect(groups.map((g) => g.id)).toEqual(["b", "a"]);
    expect(groups[1]?.rows).toHaveLength(2);
  });

  it("says where a saved version came from", () => {
    expect(
      provenanceText({
        version: 3,
        draft_id: "d",
        documents: [{ document_id: "x", title: "Harbour policy", version: "2.0" }],
        saved_by_name: "Anjali",
      }),
    ).toBe("Drafted from Harbour policy 2.0, saved by Anjali");
  });

  it("summarises the replay", () => {
    const backtest = {
      boundary: [],
      boundary_passed: true,
      replay: {
        cases_checked: 12,
        readings: 30,
        changes: [
          {
            case_id: "TB-2026-0042",
            requirement_id: "a",
            title: "A",
            before: "satisfied",
            after: "not_accepted",
          },
          {
            case_id: "TB-2026-0042",
            requirement_id: "b",
            title: "B",
            before: "satisfied",
            after: "missing",
          },
        ],
      },
    } as RuleDraftView["backtest"];
    expect(replaySummary(view({ backtest }))).toBe("12 past cases re-checked: 1 would change.");
    expect(
      replaySummary(
        view({
          backtest: {
            boundary: [],
            boundary_passed: true,
            replay: { cases_checked: 0, readings: 0, note: "No past cases yet." },
          } as RuleDraftView["backtest"],
        }),
      ),
    ).toBe("No past cases yet.");
  });
});
