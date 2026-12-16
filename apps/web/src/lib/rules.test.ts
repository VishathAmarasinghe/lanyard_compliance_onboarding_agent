import type { Requirement, RuleSet } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import {
  changeSummary,
  changesBetween,
  checklist,
  conditionWords,
  contractCounts,
  everyItemAppliesToAll,
  isDirty,
  keyToParam,
  paramToKey,
  statusOf,
  versionState,
} from "./rules";

const req = (id: string, extra: Partial<Requirement> = {}): Requirement => ({
  requirement_id: id,
  title: id.split(".")[1] ?? id,
  document_type: "police_clearance",
  contract_types: [],
  conditions: { max_age_days: null, accepted_types: [], pending_allowed_until_day: null },
  required_checks: [],
  coordinator_verification: false,
  ...extra,
});

const set = (
  layer: RuleSet["layer"],
  version: number,
  effective: string,
  requirements: Requirement[],
): RuleSet => ({
  scope: layer === "client" ? "orbit" : "shared",
  layer,
  country: layer === "country" ? "LK" : null,
  version,
  effective_date: effective,
  requirements,
});

describe("versions", () => {
  it("puts in force the newest version whose date has come, and schedules later ones", () => {
    const sets = [
      set("client", 1, "2026-01-01", []),
      set("client", 2, "2026-06-01", []),
      set("client", 3, "2027-01-01", []),
    ];
    const state = versionState(sets, "2026-12-04");
    expect(state.inForce?.version).toBe(2);
    expect(state.scheduled.map((s) => s.version)).toEqual([3]);
    expect(sets.map((s) => statusOf(s, state))).toEqual(["replaced", "in_force", "scheduled"]);
    expect(versionState(sets, "2025-12-31").inForce).toBeUndefined();
  });
});

describe("checklist", () => {
  const country = set("country", 1, "2026-01-01", [req("lk.identity")]);
  const agency = set("agency", 3, "2026-01-01", [
    req("agency.photo_id", { document_type: "passport" }),
    req("agency.contract", { document_type: "offer_contract" }),
  ]);
  const client = set("client", 1, "2026-01-01", [
    req("agency.photo_id", { document_type: "passport", title: "Passport only" }),
    req("orbit.police", { contract_types: ["contractor"] }),
  ]);

  it("groups by layer and marks an inherited item a client tightens", () => {
    const groups = checklist({ country, agency, client });
    expect(groups.map((g) => g.layer)).toEqual(["country", "agency", "client"]);
    const agencyPhoto = groups[1]!.rows.find(
      (r) => r.requirement.requirement_id === "agency.photo_id",
    );
    expect(agencyPhoto?.replacedBy).toBe("client");
    const clientPhoto = groups[2]!.rows.find(
      (r) => r.requirement.requirement_id === "agency.photo_id",
    );
    expect(clientPhoto?.tightens).toBe("agency");
  });

  it("counts items per contract type without the replaced ones", () => {
    const groups = checklist({ country, agency, client });
    expect(contractCounts(groups)).toEqual({ all: 4, contractor: 4, fixed_term: 3, permanent: 3 });
    expect(everyItemAppliesToAll(groups)).toBe(false);
    expect(everyItemAppliesToAll(checklist({ country, agency }))).toBe(true);
  });

  it("shows only the layers it is given (a shared layer on its own)", () => {
    expect(checklist({ agency }).map((g) => g.layer)).toEqual(["agency"]);
  });
});

describe("changes", () => {
  it("lists added, changed and removed items with the fields that changed", () => {
    const before = [req("a.one"), req("a.two")];
    const after = [
      req("a.one", {
        conditions: { max_age_days: 90, accepted_types: [], pending_allowed_until_day: null },
      }),
      req("a.three"),
    ];
    const changes = changesBetween(before, after);
    expect(changes.map((c) => [c.id, c.kind])).toEqual([
      ["a.one", "changed"],
      ["a.three", "added"],
      ["a.two", "removed"],
    ]);
    expect(changes[0]?.fields).toEqual([
      { field: "Maximum age", before: "No limit", after: "90 days" },
    ]);
    expect(changeSummary(before, after)).toBe("1 added, 1 changed, 1 removed");
    expect(changeSummary(undefined, after)).toBe("first version · 2 items");
    expect(isDirty(before, before)).toBe(false);
    expect(isDirty(before, after)).toBe(true);
  });

  it("describes a requirement in plain words", () => {
    expect(
      conditionWords(
        req("x.y", {
          document_type: "passport",
          conditions: {
            max_age_days: 90,
            accepted_types: ["passport", "nic"],
            pending_allowed_until_day: 14,
          },
          required_checks: ["check_dates"],
          coordinator_verification: true,
        }),
      ),
    ).toEqual([
      "or National identity card (NIC)",
      "issued in the last 90 days",
      "may arrive up to day 14",
      "check: dates (issue age and expiry)",
      "a coordinator verifies it",
    ]);
  });
});

describe("selection", () => {
  it("round-trips the ?set= value and refuses anything else", () => {
    for (const value of ["client:orbit", "country:GB", "agency"]) {
      expect(keyToParam(paramToKey(value)!)).toBe(value);
    }
    expect(paramToKey("country:FR")).toBeNull();
    expect(paramToKey("client:Bad Id")).toBeNull();
    expect(paramToKey(null)).toBeNull();
  });
});
