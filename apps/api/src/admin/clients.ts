// Clients, their settings and rule sets (SPEC-20 commit 1, R20-1).
//
//   GET /admin/clients                       every client (admin, compliance lead)
//   POST /admin/clients                      add a client from the agency defaults (admin)
//   DELETE /admin/clients/{id}               remove a client with no history (admin)
//   GET, PUT /admin/clients/{id}/settings    settings, saved as a new version
//   PUT /admin/clients/{id}/automation       the client's kill switch (architecture section 21)
//   GET, PUT /admin/clients/{id}/rules       rule sets per client, each save a new version
//                                            (`source_draft_id`: saved from a rule draft,
//                                            SPEC-36, which marks the draft saved)
//
// Settings and rules are validated against the contracts; a failure is a problem response that
// names the field and the rule. Each save is a new version with its effective date. A running
// case keeps the rule set and settings versions it started under (the workflow pins them).
import { createHash } from "node:crypto";

import {
  AutomationSwitchSchema,
  ClientCreateSchema,
  ClientDefaultsSchema,
  ClientInfoSchema,
  ClientListResponseSchema,
  ClientRulesResponseSchema,
  ClientRulesUpdateSchema,
  ClientSettingsResponseSchema,
  ClientSettingsSchema,
  ProblemSchema,
  RequirementSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { sql } from "kysely";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { AuthContext } from "../auth/service.js";
import { PG, pgErrorCode, type Database, type Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { ADMIN, canonical, ClientParams, conflictAs, iso, LEAD_OR_ADMIN, scope } from "./common.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";
import { RULE_DRAFT_QUEUE } from "./rule-drafts.js";
import { checkNotWeaker, sharedRequirements } from "./rules.js";

type Requirement = z.output<typeof RequirementSchema>;
type ClientCreate = z.output<typeof ClientCreateSchema>;
type ClientDefaults = z.output<typeof ClientDefaultsSchema>;
export type ClientSettings = z.output<typeof ClientSettingsSchema>;

async function clientRow(trx: Tx, clientId: string) {
  const row = await trx
    .selectFrom("clients")
    .select(["id", "country", "settings", "settings_version"])
    .where("id", "=", clientId)
    .executeTakeFirst();
  if (!row) throw new HttpProblem(404, "No such client.");
  return row;
}

async function latestSettings(trx: Tx, clientId: string) {
  const row = await trx
    .selectFrom("client_settings_versions")
    .select(["version", "effective_from", "settings"])
    .where("client_id", "=", clientId)
    .orderBy("version", "desc")
    .executeTakeFirst();
  return row;
}

function parseSettings(raw: unknown): ClientSettings {
  const parsed = ClientSettingsSchema.safeParse(raw);
  if (!parsed.success) {
    throw new HttpProblem(422, "The stored settings do not match the contract.", {
      errors: parsed.error.issues.map((i) => ({
        path: `settings.${i.path.join(".")}`,
        message: i.message,
      })),
    });
  }
  return parsed.data;
}

/** Rules a settings document must follow beyond its shape. */
function checkSettings(settings: ClientSettings, clientId: string, country: string): void {
  const errors: { path: string; message: string }[] = [];
  if (settings.client_id !== clientId) {
    errors.push({ path: "body.client_id", message: `must be ${clientId}` });
  }
  if (settings.country !== country) {
    errors.push({ path: "body.country", message: `the client's country is ${country}` });
  }
  if (settings.signoff.required && !settings.signoff.hr_contact) {
    errors.push({ path: "body.signoff.hr_contact", message: "sign-off needs an HR contact" });
  }
  if (settings.auto_approval_allowed && settings.signoff.required) {
    errors.push({
      path: "body.auto_approval_allowed",
      message: "a client that needs sign-off cannot approve automatically",
    });
  }
  const handoffs = new Set(settings.handoff_destinations);
  if (handoffs.has("sheet") && !settings.sheet) {
    errors.push({ path: "body.sheet", message: "the sheet hand-off needs a sheet" });
  }
  if (errors.length) {
    throw new HttpProblem(422, "The settings break a rule; nothing was saved.", { errors });
  }
}

/** New or changed MCP actions (SPEC-32) must name a known connection and one of its tools, and
 * map only inputs the tool has, with every required input filled. An action left as it was is
 * not checked again, so a tool that changed later never blocks unrelated edits. Whether the tool
 * is approved and switched on is checked when the action runs. */
async function checkMcpActions(trx: Tx, settings: ClientSettings, stored: unknown): Promise<void> {
  const before = new Map(
    ((stored as { mcp_actions?: { action_id?: string }[] } | null)?.mcp_actions ?? []).map((a) => [
      a.action_id,
      canonical(a),
    ]),
  );
  const errors: { path: string; message: string }[] = [];
  for (const [index, action] of (settings.mcp_actions ?? []).entries()) {
    if (before.get(action.action_id) === canonical(action)) continue;
    const path = `body.mcp_actions.${index}`;
    const connection = await trx
      .selectFrom("mcp_connections")
      .select("id")
      .where("name", "=", action.connection)
      .executeTakeFirst();
    if (!connection) {
      errors.push({
        path: `${path}.connection`,
        message: `no MCP connection ${action.connection}`,
      });
      continue;
    }
    const tool = await trx
      .selectFrom("mcp_tools")
      .select(["input_schema", "state"])
      .where("connection_id", "=", connection.id)
      .where("name", "=", action.tool)
      .executeTakeFirst();
    if (!tool || tool.state === "removed") {
      errors.push({
        path: `${path}.tool`,
        message: `${action.connection} does not offer ${action.tool}`,
      });
      continue;
    }
    const schema = (tool.input_schema ?? {}) as { properties?: object; required?: unknown };
    const names = new Set(Object.keys(schema.properties ?? {}));
    for (const name of Object.keys(action.inputs ?? {})) {
      if (!names.has(name)) {
        errors.push({
          path: `${path}.inputs.${name}`,
          message: `${action.tool} has no input ${name}`,
        });
      }
    }
    const required = Array.isArray(schema.required) ? schema.required.map(String) : [];
    for (const name of required) {
      const mapping = action.inputs?.[name];
      if (name !== "idempotency_key" && (!mapping || mapping.source === "empty")) {
        errors.push({ path: `${path}.inputs.${name}`, message: `${name} is required: map it` });
      }
    }
  }
  if (errors.length) {
    throw new HttpProblem(422, "An MCP action does not fit its tool; nothing was saved.", {
      errors,
    });
  }
}

/** Save `settings` as the client's next version; returns the new version row. */
export async function saveSettings(
  trx: Tx,
  auth: AuthContext,
  clientId: string,
  settings: ClientSettings,
  action: string,
  details: Record<string, unknown> = {},
) {
  const client = await clientRow(trx, clientId);
  checkSettings(settings, clientId, client.country);
  await checkMcpActions(trx, settings, client.settings);
  const latest = await latestSettings(trx, clientId);
  const version = Math.max(latest?.version ?? 0, client.settings_version) + 1;
  const effective = new Date();
  await trx
    .insertInto("client_settings_versions")
    .values({
      tenant_id: auth.tenantId,
      client_id: clientId,
      version,
      settings: JSON.stringify(settings),
      effective_from: effective,
      source: `admin:${auth.userId}`,
    })
    .execute();
  await trx
    .updateTable("clients")
    .set({
      settings: JSON.stringify(settings),
      settings_version: version,
      auto_approval: settings.auto_approval_allowed,
      automation_enabled: settings.automation_enabled,
      updated_at: effective,
    })
    .where("id", "=", clientId)
    .execute();
  await audit(trx, {
    tenantId: auth.tenantId,
    actor: auth.userId,
    action,
    target: `client:${clientId}`,
    details: { version, ...details },
  });
  return { version, effective_from: effective.toISOString(), settings };
}

/** The settings as the client holds them now (the latest version). */
export async function currentSettings(trx: Tx, clientId: string): Promise<ClientSettings> {
  const client = await clientRow(trx, clientId);
  return parseSettings(client.settings);
}

/**
 * Every client-layer version, plus the latest country set for the client's country and the
 * latest agency set (scope `shared`) the client inherits (SPEC-30 build 2), each with its
 * version and effective date, as the agent combines them (`agent/facts.py`).
 */
async function ruleSets(trx: Tx, clientId: string) {
  const client = await trx
    .selectFrom("clients")
    .select(["country"])
    .where("id", "=", clientId)
    .executeTakeFirst();
  const columns = ["id", "scope", "layer", "country", "version", "effective_date"] as const;
  const own = await trx
    .selectFrom("rule_sets")
    .select(columns)
    .where("scope", "=", clientId)
    .where("layer", "=", "client")
    .orderBy("version", "desc")
    .execute();
  const country = client?.country
    ? await trx
        .selectFrom("rule_sets")
        .select(columns)
        .where("scope", "=", "shared")
        .where("layer", "=", "country")
        .where("country", "=", client.country)
        .orderBy("version", "desc")
        .limit(1)
        .execute()
    : [];
  const agency = await trx
    .selectFrom("rule_sets")
    .select(columns)
    .where("scope", "=", "shared")
    .where("layer", "=", "agency")
    .orderBy("version", "desc")
    .limit(1)
    .execute();
  const sets = [...own, ...country, ...agency];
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

/** Client rule set versions saved from a rule draft (SPEC-36): the draft, its policies and who
 * saved it, so the history reads "drafted from policy v2, approved by Anjali". */
async function provenance(trx: Tx, clientId: string) {
  const rows = await trx
    .selectFrom("rule_sets")
    .innerJoin("rule_drafts", "rule_drafts.id", "rule_sets.source_draft_id")
    .leftJoin("users", "users.id", "rule_drafts.saved_by")
    .select([
      "rule_sets.version as version",
      "rule_drafts.id as draft_id",
      "rule_drafts.documents as documents",
      "users.display_name as saved_by_name",
    ])
    .where("rule_sets.scope", "=", clientId)
    .where("rule_sets.layer", "=", "client")
    .orderBy("rule_sets.version", "desc")
    .execute();
  return rows.map((r) => ({
    version: r.version,
    draft_id: r.draft_id,
    documents: Array.isArray(r.documents) ? r.documents : [],
    saved_by_name: r.saved_by_name,
  }));
}

/** The rule draft a save comes from: this client's, ready, never saved before (SPEC-36). */
async function draftToSave(trx: Tx, clientId: string, draftId: string) {
  const draft = await trx
    .selectFrom("rule_drafts")
    .select(["id", "client_id", "status", "saved_version"])
    .where("id", "=", draftId)
    .forUpdate()
    .executeTakeFirst();
  if (!draft || draft.client_id !== clientId) {
    throw new HttpProblem(422, "The rule draft is not one of this client's.", {
      errors: [{ path: "body.source_draft_id", message: "not this client's draft" }],
    });
  }
  if (draft.status === "saved") {
    throw new HttpProblem(409, `This draft was already saved as version ${draft.saved_version}.`);
  }
  if (draft.status !== "ready") {
    throw new HttpProblem(409, `This draft is ${draft.status}; only a ready draft can be saved.`);
  }
  return draft;
}

function checkRequirements(requirements: Requirement[]): void {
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
  if (errors.length) {
    throw new HttpProblem(422, "The rule set breaks a rule; nothing was saved.", { errors });
  }
}

/**
 * A new client's first settings (SPEC-31 build 1): the agency defaults (`tenants.client_defaults`,
 * seeded from `config/shared/client-defaults.yaml`), with the email hand-off and sign-off to the
 * HR contact. The same rule as `ClientDefaults.settings_for` in the contracts. Automation starts
 * off, every outbound action needs approval, and the optional checks that fit the country are on.
 * No templates and no client rule set: emails use the built-in templates in the chosen tone, and
 * the client starts with the country and agency rule layers only.
 */
export function newClientSettings(defaults: ClientDefaults, body: ClientCreate): ClientSettings {
  return {
    client_id: body.client_id,
    name: body.name,
    country: body.country,
    auto_approval_allowed: defaults.auto_approval_allowed,
    automation_enabled: defaults.automation_enabled,
    default_confidence_threshold: defaults.default_confidence_threshold,
    confidence_thresholds: { ...(defaults.confidence_thresholds ?? {}) },
    signoff: {
      required: defaults.signoff_required,
      hr_contact: body.hr_contact,
      hr_contact_name: body.hr_contact_name ?? null,
      link_ttl_hours: defaults.link_ttl_hours,
    },
    urgent_window_working_days: defaults.urgent_window_working_days,
    reminder_interval_working_days: defaults.reminder_interval_working_days,
    chase_limit: defaults.chase_limit,
    review_time_limit_hours: defaults.review_time_limit_hours,
    escalation_working_days_before_start: defaults.escalation_working_days_before_start,
    retention: { ...defaults.retention },
    tone: body.tone,
    template_set: body.client_id,
    handoff_destinations: ["email"],
    sheet: null,
    slack_channel: null,
    handoff_email: body.hr_contact,
    approval_rules: (defaults.approval_rules ?? []).map((rule) => ({ ...rule })),
    enabled_tools: [...(defaults.enabled_tools?.[body.country] ?? [])],
    mcp_actions: [],
    audit_sample_rate: defaults.audit_sample_rate,
    policy_documents: [],
  };
}

/** The agency defaults a new client starts from; a 503 when the bootstrap never wrote them. */
export async function agencyDefaults(trx: Tx): Promise<ClientDefaults> {
  const row = await trx.selectFrom("tenants").select(["client_defaults"]).executeTakeFirst();
  if (!row?.client_defaults) {
    throw new HttpProblem(
      503,
      "The agency's client defaults are not set up yet: run the seed's bootstrap profile.",
    );
  }
  const parsed = ClientDefaultsSchema.safeParse(row.client_defaults);
  if (!parsed.success) {
    throw new HttpProblem(503, "The agency's client defaults do not match the contract.", {
      errors: parsed.error.issues.map((i) => ({
        path: `client_defaults.${i.path.join(".")}`,
        message: i.message,
      })),
    });
  }
  return parsed.data;
}

export const clientAdminRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.get(
    "/admin/clients",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Every client, with its automation switch and settings version",
        response: { 200: ClientListResponseSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction(scope(auth), (trx) =>
        trx.selectFrom("clients").selectAll().orderBy("name").execute(),
      );
      return ClientListResponseSchema.parse({
        items: rows.map((r) => ({
          client_id: r.id,
          name: r.name,
          country: r.country,
          auto_approval: r.auto_approval,
          automation_enabled: r.automation_enabled,
          settings_version: r.settings_version,
          updated_at: iso(r.updated_at),
        })),
      });
    },
  );

  app.post(
    "/admin/clients",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Add a client from the agency defaults (automation starts off, email hand-off)",
        body: ClientCreateSchema,
        response: {
          201: ClientInfoSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
          503: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const body = request.body;
      const row = await db.transaction(scope(auth), async (trx) => {
        const parsed = ClientSettingsSchema.safeParse(
          newClientSettings(await agencyDefaults(trx), body),
        );
        if (!parsed.success) {
          throw new HttpProblem(422, "The new client's settings break a rule; nothing was saved.", {
            errors: parsed.error.issues.map((i) => ({
              path: `settings.${i.path.join(".")}`,
              message: i.message,
            })),
          });
        }
        const settings = parsed.data;
        checkSettings(settings, body.client_id, body.country);
        const created = await conflictAs(
          () =>
            trx
              .insertInto("clients")
              .values({
                tenant_id: auth.tenantId,
                id: body.client_id,
                name: body.name,
                country: body.country,
                auto_approval: settings.auto_approval_allowed,
                automation_enabled: false,
                settings: JSON.stringify(settings),
                settings_version: 1,
              })
              .returningAll()
              .executeTakeFirstOrThrow(),
          `A client with the id ${body.client_id} already exists.`,
        );
        await trx
          .insertInto("client_settings_versions")
          .values({
            tenant_id: auth.tenantId,
            client_id: body.client_id,
            version: 1,
            settings: JSON.stringify(settings),
            effective_from: new Date(),
            source: `admin:${auth.userId}`,
          })
          .execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "client.created",
          target: `client:${body.client_id}`,
          details: { from: "agency_defaults", country: body.country, tone: body.tone, version: 1 },
        });
        return created;
      });
      reply.code(201);
      return ClientInfoSchema.parse({
        client_id: row.id,
        name: row.name,
        country: row.country,
        auto_approval: row.auto_approval,
        automation_enabled: row.automation_enabled,
        settings_version: row.settings_version,
        updated_at: iso(row.updated_at),
      });
    },
  );

  app.delete(
    "/admin/clients/:id",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Remove a client that has no candidates' history (its configuration goes too)",
        params: ClientParams,
        response: {
          204: z.null(),
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const id = request.params.id;
      try {
        await db.transaction(scope(auth), async (trx) => {
          await sql`SELECT app.delete_client(${id})`.execute(trx);
          await audit(trx, {
            tenantId: auth.tenantId,
            actor: auth.userId,
            action: "client.removed",
            target: `client:${id}`,
          });
        });
      } catch (error) {
        const code = pgErrorCode(error);
        if (code === "P0002") throw new HttpProblem(404, "No such client.");
        if (code === PG.FOREIGN_KEY_VIOLATION) {
          const detail =
            error instanceof Error ? error.message.replace(/^.*the client has /, "") : "";
          throw new HttpProblem(
            409,
            `This client cannot be removed: it has ${detail || "history"}. Compliance records are kept; switch its automation off instead.`,
          );
        }
        throw error;
      }
      return reply.code(204).send(null);
    },
  );

  app.get(
    "/admin/clients/:id/settings",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The client's settings (the latest version)",
        params: ClientParams,
        response: { 200: ClientSettingsResponseSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        const client = await clientRow(trx, request.params.id);
        const latest = await latestSettings(trx, request.params.id);
        return ClientSettingsResponseSchema.parse({
          version: client.settings_version,
          effective_from: iso(latest?.effective_from ?? new Date()),
          settings: parseSettings(client.settings),
        });
      });
    },
  );

  app.put(
    "/admin/clients/:id/settings",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Save the client's settings as a new version (validated, audited)",
        params: ClientParams,
        body: ClientSettingsSchema,
        response: {
          200: ClientSettingsResponseSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const saved = await db.transaction(scope(auth), (trx) =>
        saveSettings(
          trx,
          auth,
          request.params.id,
          ClientSettingsSchema.parse(request.body),
          "client.settings_saved",
        ),
      );
      return ClientSettingsResponseSchema.parse(saved);
    },
  );

  app.put(
    "/admin/clients/:id/automation",
    {
      preValidation: requireRole(...ADMIN, "compliance_lead"),
      schema: {
        tags: ["admin"],
        summary: "Switch automatic Ready on or off for a client (the kill switch)",
        params: ClientParams,
        body: AutomationSwitchSchema,
        response: {
          200: ClientSettingsResponseSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const saved = await db.transaction(scope(auth), async (trx) => {
        const settings = await currentSettings(trx, request.params.id);
        return saveSettings(
          trx,
          auth,
          request.params.id,
          { ...settings, automation_enabled: request.body.automation_enabled },
          request.body.automation_enabled ? "client.automation_on" : "client.automation_off",
          { note: request.body.note ?? null },
        );
      });
      return ClientSettingsResponseSchema.parse(saved);
    },
  );

  app.get(
    "/admin/clients/:id/rules",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The client's rule sets, newest version first",
        params: ClientParams,
        response: { 200: ClientRulesResponseSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        await clientRow(trx, request.params.id);
        return ClientRulesResponseSchema.parse({
          client_id: request.params.id,
          rule_sets: await ruleSets(trx, request.params.id),
          provenance: await provenance(trx, request.params.id),
        });
      });
    },
  );

  app.put(
    "/admin/clients/:id/rules",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Save a new version of the client's rule set, with its effective date",
        params: ClientParams,
        body: ClientRulesUpdateSchema,
        response: {
          200: ClientRulesResponseSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const body = request.body;
      checkRequirements(body.requirements.map((r) => RequirementSchema.parse(r)));
      return db.transaction(scope(auth), async (trx) => {
        const client = await clientRow(trx, request.params.id);
        // A client adds requirements; it never removes or weakens a country or agency one.
        const shared = await sharedRequirements(trx, client.country);
        const weaker = checkNotWeaker(
          body.requirements.map((r) => RequirementSchema.parse(r)),
          [
            { label: "country", requirements: shared.country },
            { label: "agency", requirements: shared.agency },
          ],
        );
        if (weaker.length) {
          throw new HttpProblem(422, "The rule set breaks a rule; nothing was saved.", {
            errors: weaker,
          });
        }
        const sourceDraftId = body.source_draft_id ?? null;
        if (sourceDraftId) await draftToSave(trx, request.params.id, sourceDraftId);
        const latest = await trx
          .selectFrom("rule_sets")
          .select(["version"])
          .where("scope", "=", request.params.id)
          .where("layer", "=", "client")
          .orderBy("version", "desc")
          .executeTakeFirst();
        const version = (latest?.version ?? 0) + 1;
        const content = canonical({
          effective_date: body.effective_date,
          requirements: body.requirements,
        });
        const sha = createHash("sha256").update(content).digest("hex");
        const created = await conflictAs(
          () =>
            trx
              .insertInto("rule_sets")
              .values({
                tenant_id: auth.tenantId,
                scope: request.params.id,
                layer: "client",
                country: null,
                version,
                effective_date: body.effective_date,
                content_sha256: sha,
                source_draft_id: sourceDraftId,
              })
              .returning(["id"])
              .executeTakeFirstOrThrow(),
          "Someone saved this rule set at the same moment; reload and try again.",
        );
        await trx
          .insertInto("requirements")
          .values(
            body.requirements.map((req) => ({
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
          action: "client.rules_saved",
          target: `client:${request.params.id}`,
          details: {
            version,
            effective_date: body.effective_date,
            requirements: body.requirements.map((r) => r.requirement_id),
            content_sha256: sha,
            source_draft_id: sourceDraftId,
          },
        });
        if (sourceDraftId) {
          // Saving is the person's approval of the draft (ADR-0055); the workflow scores how
          // much of it they kept unchanged on the draft's Langfuse trace.
          await trx
            .updateTable("rule_drafts")
            .set({
              status: "saved",
              saved_version: version,
              saved_by: auth.userId,
              saved_at: sql`now()`,
              updated_at: sql`now()`,
            })
            .where("id", "=", sourceDraftId)
            .execute();
          await writeOutbox(
            trx,
            buildEnvelope(
              RULE_DRAFT_QUEUE,
              { draft_id: sourceDraftId, kind: "score" },
              { tenantId: auth.tenantId, idempotencyKey: `rules.draft.score:${sourceDraftId}` },
            ),
          );
        }
        return ClientRulesResponseSchema.parse({
          client_id: request.params.id,
          rule_sets: await ruleSets(trx, request.params.id),
          provenance: await provenance(trx, request.params.id),
        });
      });
    },
  );
};
