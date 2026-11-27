// The same fixtures the Python models validate must parse with the generated Zod schemas,
// so both sides of every boundary accept exactly the same messages and bodies.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";
import type { ZodType } from "zod";

import * as contracts from "./index.js";

const FIXTURES = fileURLToPath(new URL("../../../contracts/tests/fixtures", import.meta.url));

interface InvalidFixture {
  model: string;
  error: string;
  rejected_by_zod: boolean;
  data: unknown;
}

const schemas = contracts as unknown as Record<string, ZodType | undefined>;

function schemaFor(model: string): ZodType {
  const schema = schemas[`${model}Schema`];
  if (schema === undefined) {
    throw new Error(`no generated schema named ${model}Schema`);
  }
  return schema;
}

function readJson(path: string): unknown {
  return JSON.parse(readFileSync(path, "utf-8"));
}

const valid = readdirSync(FIXTURES, { withFileTypes: true })
  .filter((entry) => entry.isDirectory() && entry.name !== "invalid")
  .flatMap((dir) =>
    readdirSync(join(FIXTURES, dir.name))
      .filter((file) => file.endsWith(".json"))
      .map((file) => ({ model: dir.name, file, path: join(FIXTURES, dir.name, file) })),
  );

const invalid = readdirSync(join(FIXTURES, "invalid"))
  .filter((file) => file.endsWith(".json"))
  .map((file) => ({ file, fixture: readJson(join(FIXTURES, "invalid", file)) as InvalidFixture }));

describe("fixtures parse with the generated Zod schemas", () => {
  it("finds the fixtures", () => {
    expect(valid.length).toBeGreaterThan(50);
    expect(invalid.length).toBeGreaterThan(0);
  });

  it.each(valid)("$model/$file", ({ model, path }) => {
    const result = schemaFor(model).safeParse(readJson(path));
    expect(result.error?.issues ?? []).toEqual([]);
  });

  it.each(invalid.filter(({ fixture }) => fixture.rejected_by_zod))(
    "rejects invalid/$file",
    ({ fixture }) => {
      expect(schemaFor(fixture.model).safeParse(fixture.data).success).toBe(false);
    },
  );
});
