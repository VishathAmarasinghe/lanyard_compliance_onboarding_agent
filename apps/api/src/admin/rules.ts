// Rule layers you can read and edit (SPEC-31 build 4).
//
//   GET /admin/rules/history?layer=&scope=&country=   every version of one layer, newest first
//   PUT /admin/rules/shared                           a new version of the country or agency
//                                                     layer (admins and compliance leads)
//
// A case's requirements are the country layer, then the agency layer, then the client's, each
// adding requirements; the same requirement ID in a higher layer replaces the lower one and may
// only be stricter, field by field (`checkNotWeaker`, SPEC-36). Each save is a new version with its effective date; a
// running case keeps the versions it started under (the workflow pins the client layer by version
// and the shared layers by the time the case opened, `agent/facts.py`).
import { createHash } from "node:crypto";

import {
  ProblemSchema,
  RequirementSchema,
  RuleSetHistorySchema,
  SharedRulesUpdateSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { canonical, CLIENT_ID, conflictAs, LEAD_OR_ADMIN, scope } from "./common.js";

type Requirement = z.output<typeof RequirementSchema>;

const HistoryQuery = z.strictObject({
  layer: z.enum(["country", "agency", "client"]),
  scope: z.union([z.literal("shared"), CLIENT_ID]).default("shared"),
  country: z.enum(["LK", "GB"]).optional(),
});

/** Every version of one layer with its requirements, newest first. */
export async function layerHistory(
  trx: Tx,
  where: { layer: string; scope: string; country: string | null },
) {
  let query = trx
    .selectFrom("rule_sets")
    .select(["id", "scope", "layer", "country", "version", "effective_date"])
    .where("scope", "=", where.scope)
    .where("layer", "=", where.layer);
  query =
    where.country === null
      ? query.where("country", "is", null)
      : query.where("country", "=", where.country);
  const sets = await query.orderBy("version", "desc").limit(50).execute();
  const ids = sets.map((s) => s.id);
  const requirements = ids.length
    ? await trx.selectFrom("requirements").selectAll().where("rule_set_id", "in", ids).execute()
    : [];
  return sets.map((set) => ({
    scope: set.scope,
    layer: set.layer,
    country: set.country,
    version: set.version,
    effective_date: set.effective_date,
    requirements: requirements
      .filter((r) => r.rule_set_id === set.id)
      .sort((a, b) => a.requirement_id.localeCompare(b.requirement_id))
      .map((r) => ({
        requirement_id: r.requirement_id,
        title: r.title,
        document_type: r.document_type,
        contract_types: r.contract_types,
        conditions: r.conditions ?? {},
        required_checks: r.required_checks,
        coordinator_verification: r.coordinator_verification,
      })),
  }));
}

const CONTRACT_TYPES = ["contractor", "fixed_term", "permanent"] as const;

/**
 * How `higher` (the same requirement ID in a higher layer) would be looser than `lower`; empty
 * when it is at least as strict on every field (architecture section 2: a higher layer may add,
 * never remove or weaken). The TypeScript twin of `lanyard_contracts.settings.weakened_fields`:
 * both run `packages/contracts/tests/rule_strictness_cases.json`, so they cannot drift.
 */
export function weakenedFields(
  lower: Requirement,
  higher: Requirement,
): { field: string; message: string }[] {
  const out: { field: string; message: string }[] = [];
  const baseAge = lower.conditions?.max_age_days ?? null;
  const age = higher.conditions?.max_age_days ?? null;
  if (baseAge !== null && (age === null || age > baseAge)) {
    out.push({ field: "conditions.max_age_days", message: `allows at most ${baseAge} days` });
  }
  const basePending = lower.conditions?.pending_allowed_until_day ?? null;
  const pending = higher.conditions?.pending_allowed_until_day ?? null;
  if (pending !== null && (basePending === null || pending > basePending)) {
    out.push({
      field: "conditions.pending_allowed_until_day",
      message:
        basePending === null
          ? "needs the item before the start"
          : `allows the item until day ${basePending} at most`,
    });
  }
  const accepted = (r: Requirement) =>
    new Set<string>([r.document_type, ...(r.conditions?.accepted_types ?? [])]);
  const lowerTypes = accepted(lower);
  const extra = [...accepted(higher)].filter((t) => !lowerTypes.has(t)).sort();
  if (extra.length) {
    out.push({
      field: "conditions.accepted_types",
      message: `does not accept ${extra.join(", ")}`,
    });
  }
  const lowerContracts = lower.contract_types ?? [];
  const higherContracts = higher.contract_types ?? [];
  const dropped = !higherContracts.length
    ? []
    : (lowerContracts.length ? lowerContracts : [...CONTRACT_TYPES])
        .filter((c) => !higherContracts.includes(c))
        .sort();
  if (dropped.length) {
    out.push({
      field: "contract_types",
      message: `also applies to ${dropped.join(", ")} contracts`,
    });
  }
  const own = higher.required_checks ?? [];
  const missing = (lower.required_checks ?? []).filter((c) => !own.includes(c));
  if (missing.length) {
    out.push({
      field: "required_checks",
      message: `requires ${missing.join(", ")}; it cannot be dropped`,
    });
  }
  if (lower.coordinator_verification && !higher.coordinator_verification) {
    out.push({ field: "coordinator_verification", message: "needs a coordinator to verify this" });
  }
  return out;
}

/**
 * A higher layer may replace a lower layer's requirement (same ID) only with one at least as
 * strict on every field (`weakenedFields`). A client can add requirements but never remove or
 * weaken a country or agency one.
 */
export function checkNotWeaker(
  requirements: Requirement[],
  lower: { label: string; requirements: Requirement[] }[],
): { path: string; message: string }[] {
  const errors: { path: string; message: string }[] = [];
  requirements.forEach((req, index) => {
    for (const layer of lower) {
      const base = layer.requirements.find((r) => r.requirement_id === req.requirement_id);
      if (!base) continue;
      for (const weak of weakenedFields(base, req)) {
        errors.push({
          path: `body.requirements.${index}.${weak.field}`,
          message: `the ${layer.label} layer ${weak.message}`,
        });
      }
    }
  });
  return errors;
}

/** The latest requirements of the country layer (for a country) and the agency layer. */
export async function sharedRequirements(trx: Tx, country: string | null) {
  const country_ = country
    ? (await layerHistory(trx, { layer: "country", scope: "shared", country }))[0]
    : undefined;
  const agency = (await layerHistory(trx, { layer: "agency", scope: "shared", country: null }))[0];
  return {
    country: (country_?.requirements ?? []).map((r) => RequirementSchema.parse(r)),
    agency: (agency?.requirements ?? []).map((r) => RequirementSchema.parse(r)),
  };
}

function checkDuplicates(requirements: Requirement[]): { path: string; message: string }[] {
  const seen = new Set<string>();
  const errors: { path: string; message: string }[] = [];
  requirements.forEach((req, index) => {
    if (seen.has(req.requirement_id)) {
      errors.push({
        path: `body.requirements.${index}.requirement_id`,
        message: `${req.requirement_id} appears twice`,
      });
    }
    seen.add(req.requirement_id);
    const accepted = req.conditions?.accepted_types ?? [];
    if (accepted.length && !accepted.includes(req.document_type)) {
      errors.push({
        path: `body.requirements.${index}.conditions.accepted_types`,
        message: "must include the requirement's own document type",
      });
    }
  });
  return errors;
}

export const ruleAdminRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.get(
    "/admin/rules/history",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Every version of one rule layer, newest first",
        querystring: HistoryQuery,
        response: { 200: RuleSetHistorySchema, 401: ProblemSchema, 422: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const { layer, scope: layerScope, country } = request.query;
      if (layer === "country" && !country) {
        throw new HttpProblem(422, "The country layer needs a country.");
      }
      if ((layer === "client") === (layerScope === "shared")) {
        throw new HttpProblem(422, "A client layer has a client's scope; shared layers 'shared'.");
      }
      return db.transaction(scope(auth), async (trx) =>
        RuleSetHistorySchema.parse({
          items: await layerHistory(trx, {
            layer,
            scope: layerScope,
            country: layer === "country" ? (country ?? null) : null,
          }),
        }),
      );
    },
  );

  app.put(
    "/admin/rules/shared",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Save a new version of the country or agency rule layer (audited)",
        body: SharedRulesUpdateSchema,
        response: {
          200: RuleSetHistorySchema,
          400: ProblemSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const body = request.body;
      const layer = body.layer;
      const country = layer === "country" ? (body.country ?? null) : null;
      if (layer === "country" && !country) {
        throw new HttpProblem(422, "The country layer needs a country.", {
          errors: [{ path: "body.country", message: "is required for the country layer" }],
        });
      }
      const requirements = body.requirements.map((r) => RequirementSchema.parse(r));
      return db.transaction(scope(auth), async (trx) => {
        const errors = checkDuplicates(requirements);
        if (layer === "agency") {
          // The agency layer sits on every country's layer: it may not weaken any of them.
          for (const c of ["LK", "GB"]) {
            const shared = await sharedRequirements(trx, c);
            errors.push(
              ...checkNotWeaker(requirements, [
                { label: `${c} country`, requirements: shared.country },
              ]),
            );
          }
        }
        if (errors.length) {
          throw new HttpProblem(422, "The rule set breaks a rule; nothing was saved.", { errors });
        }
        const latest = (await layerHistory(trx, { layer, scope: "shared", country }))[0];
        const version = (latest?.version ?? 0) + 1;
        const sha = createHash("sha256")
          .update(canonical({ effective_date: body.effective_date, requirements }))
          .digest("hex");
        const created = await conflictAs(
          () =>
            trx
              .insertInto("rule_sets")
              .values({
                tenant_id: auth.tenantId,
                scope: "shared",
                layer,
                country,
                version,
                effective_date: body.effective_date,
                content_sha256: sha,
              })
              .returning(["id"])
              .executeTakeFirstOrThrow(),
          "Someone saved this layer at the same moment; reload and try again.",
        );
        await trx
          .insertInto("requirements")
          .values(
            requirements.map((req) => ({
              tenant_id: auth.tenantId,
              rule_set_id: created.id,
              requirement_id: req.requirement_id,
              title: req.title,
              document_type: req.document_type,
              contract_types: req.contract_types,
              conditions: JSON.stringify(req.conditions),
              required_checks: req.required_checks,
              coordinator_verification: req.coordinator_verification,
            })),
          )
          .execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "rules.shared_saved",
          target: `rules:${layer}:${country ?? "agency"}`,
          details: {
            version,
            effective_date: body.effective_date,
            requirements: requirements.map((r) => r.requirement_id),
            content_sha256: sha,
          },
        });
        return RuleSetHistorySchema.parse({
          items: await layerHistory(trx, { layer, scope: "shared", country }),
        });
      });
    },
  );
};
