// Clients, their settings and rule sets (SPEC-20 commit 1, R20-1).
//
//   GET /admin/clients                       every client (admin, compliance lead)
//   POST /admin/clients                      add a client, started from an existing one (admin)
//   DELETE /admin/clients/{id}               remove a client with no history (admin)
//   GET, PUT /admin/clients/{id}/settings    settings, saved as a new version
//   PUT /admin/clients/{id}/automation       the client's kill switch (architecture section 21)
//   GET, PUT /admin/clients/{id}/rules       rule sets per client, each save a new version
//
// Settings and rules are validated against the contracts; a failure is a problem response that
// names the field and the rule. Each save is a new version with its effective date. A running
// case keeps the rule set and settings versions it started under (the workflow pins them).
import { createHash } from "node:crypto";

import {
  AutomationSwitchSchema,
  ClientCreateSchema,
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

type Requirement = z.output<typeof RequirementSchema>;
type ClientCreate = z.output<typeof ClientCreateSchema>;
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
  if (handoffs.has("mcp_ticket") && (settings.allowed_mcp_tools ?? []).length === 0) {
    errors.push({ path: "body.allowed_mcp_tools", message: "the ticket hand-off needs a tool" });
  }
  if (errors.length) {
    throw new HttpProblem(422, "The settings break a rule; nothing was saved.", { errors });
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

async function ruleSets(trx: Tx, clientId: string) {
  const sets = await trx
    .selectFrom("rule_sets")
    .select(["id", "scope", "layer", "country", "version", "effective_date"])
    .where("scope", "=", clientId)
    .where("layer", "=", "client")
    .orderBy("version", "desc")
    .execute();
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

/** A new client's first settings: the starting client's thresholds, timers, approval rules and
 * tools, under the new id, name and country. Contacts and channels are never copied: hand-off
 * and sign-off go to the new HR contact by email, and automation starts off until an admin has
 * checked everything (a person sees every case until then). */
export function newClientSettings(source: ClientSettings, body: ClientCreate): ClientSettings {
  return {
    ...source,
    client_id: body.client_id,
    name: body.name,
    country: body.country,
    automation_enabled: false,
    template_set: body.client_id,
    signoff: {
      ...source.signoff,
      hr_contact: body.hr_contact,
      hr_contact_name: body.hr_contact_name ?? null,
    },
    handoff_destinations: ["email"],
    handoff_email: body.hr_contact,
    sheet: null,
    slack_channel: null,
    allowed_mcp_tools: [],
    approval_rules: (source.approval_rules ?? []).filter(
      (rule) => rule.action !== "update_client_system",
    ),
    policy_documents: [],
  };
}

/** Copy the starting client's email templates, newest client rule set and tool switches. */
async function copyFrom(trx: Tx, auth: AuthContext, from: string, to: string): Promise<void> {
  const templates = await trx
    .selectFrom("email_templates")
    .select(["purpose", "subject", "body", "content_sha256"])
    .where("client_id", "=", from)
    .execute();
  if (templates.length) {
    await trx
      .insertInto("email_templates")
      .values(templates.map((t) => ({ tenant_id: auth.tenantId, client_id: to, ...t })))
      .execute();
  }
  const latest = await trx
    .selectFrom("rule_sets")
    .select(["id", "country", "content_sha256"])
    .where("scope", "=", from)
    .where("layer", "=", "client")
    .orderBy("version", "desc")
    .executeTakeFirst();
  if (latest) {
    const created = await trx
      .insertInto("rule_sets")
      .values({
        tenant_id: auth.tenantId,
        scope: to,
        layer: "client",
        country: latest.country,
        version: 1,
        effective_date: new Date().toISOString().slice(0, 10),
        content_sha256: latest.content_sha256,
      })
      .returning(["id"])
      .executeTakeFirstOrThrow();
    const requirements = await trx
      .selectFrom("requirements")
      .selectAll()
      .where("rule_set_id", "=", latest.id)
      .execute();
    if (requirements.length) {
      await trx
        .insertInto("requirements")
        .values(
          requirements.map((r) => ({
            tenant_id: auth.tenantId,
            rule_set_id: created.id,
            requirement_id: r.requirement_id,
            title: r.title,
            document_type: r.document_type,
            contract_types: r.contract_types,
            conditions: JSON.stringify(r.conditions ?? {}),
            required_checks: r.required_checks,
            coordinator_verification: r.coordinator_verification,
          })),
        )
        .execute();
    }
  }
  const tools = await trx
    .selectFrom("tool_enablement")
    .select(["tool_name", "enabled"])
    .where("client_id", "=", from)
    .execute();
  if (tools.length) {
    await trx
      .insertInto("tool_enablement")
      .values(
        tools.map((t) => ({
          tenant_id: auth.tenantId,
          client_id: to,
          tool_name: t.tool_name,
          enabled: t.enabled,
          updated_by: auth.userId,
        })),
      )
      .execute();
  }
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
        summary: "Add a client, started from an existing one (automation starts off)",
        body: ClientCreateSchema,
        response: {
          201: ClientInfoSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const body = request.body;
      const row = await db.transaction(scope(auth), async (trx) => {
        const source = await trx
          .selectFrom("clients")
          .select(["settings"])
          .where("id", "=", body.copy_from)
          .executeTakeFirst();
        if (!source) {
          throw new HttpProblem(422, "The client to start from does not exist.", {
            errors: [{ path: "body.copy_from", message: "no such client" }],
          });
        }
        const parsed = ClientSettingsSchema.safeParse(
          newClientSettings(parseSettings(source.settings), body),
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
        await copyFrom(trx, auth, body.copy_from, body.client_id);
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "client.created",
          target: `client:${body.client_id}`,
          details: { copy_from: body.copy_from, country: body.country, version: 1 },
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
        await clientRow(trx, request.params.id);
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
          },
        });
        return ClientRulesResponseSchema.parse({
          client_id: request.params.id,
          rule_sets: await ruleSets(trx, request.params.id),
        });
      });
    },
  );
};
