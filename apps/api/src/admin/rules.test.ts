// The stricter-only check (architecture section 2, SPEC-36): the API's `weakenedFields` gives
// the same answer as the contracts' `weakened_fields` on every shared case.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { RequirementSchema } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import { checkNotWeaker, weakenedFields } from "./rules.js";

interface StrictnessCase {
  name: string;
  lower: unknown;
  higher: unknown;
  weakened: string[];
}

const cases = (
  JSON.parse(
    readFileSync(
      fileURLToPath(
        new URL("../../../../packages/contracts/tests/rule_strictness_cases.json", import.meta.url),
      ),
      "utf-8",
    ),
  ) as { cases: StrictnessCase[] }
).cases;

describe("weakenedFields", () => {
  it.each(cases.map((c) => [c.name, c] as const))("%s", (_name, c) => {
    const lower = RequirementSchema.parse(c.lower);
    const higher = RequirementSchema.parse(c.higher);
    const found = weakenedFields(lower, higher).map((w) => w.field);
    expect([...found].sort()).toEqual([...c.weakened].sort());
  });
});

describe("checkNotWeaker", () => {
  it("names the field and the layer", () => {
    const agency = RequirementSchema.parse({
      requirement_id: "agency.bank_details",
      title: "Bank details",
      document_type: "bank_details",
    });
    const looser = RequirementSchema.parse({
      ...agency,
      conditions: { pending_allowed_until_day: 30 },
    });
    expect(checkNotWeaker([looser], [{ label: "agency", requirements: [agency] }])).toEqual([
      {
        path: "body.requirements.0.conditions.pending_allowed_until_day",
        message: "the agency layer needs the item before the start",
      },
    ]);
  });
});
