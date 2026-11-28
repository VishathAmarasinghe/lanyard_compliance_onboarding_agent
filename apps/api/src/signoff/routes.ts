// Client sign-off without an account (SPEC-18 commit 4, architecture section 10 flow 4, R18-6).
//
//   GET  /signoff/{token}   the case summary and the documents this client may see
//   POST /signoff/{token}   approve, or reject with a comment
//
// The link is the only credential: signed, single-use and expiring, with only its hash stored.
// The API never reads the case tables for this page. Three SECURITY DEFINER functions owned by
// `lanyard_signoff` (migration 0008) return exactly what the page shows, never identity numbers
// or bank details, and mark the token used in the same statement that accepts the decision. The
// decision then travels to the workflow as `case.signoff_decided` through the outbox.
import {
  ProblemSchema,
  SignoffDecisionSchema,
  SignoffViewSchema,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";
import { verifiedHash } from "./token.js";

const TokenParams = z.strictObject({ token: z.string().min(10).max(200) });
const Accepted = z.strictObject({
  status: z.literal("recorded"),
  decision: z.enum(["approve", "reject"]),
});

export interface SignoffRouteOptions {
  db: Database;
  tenantId: string;
  secret: () => Promise<string>;
}

interface LookupRow {
  token_id: string;
  case_id: string;
  case_version: number;
  case_state: string;
  expires_at: Date;
  used_at: Date | null;
  decision: string | null;
  client_name: string | null;
  candidate_name: string | null;
  role: string | null;
  start_date: string | null;
  summary: { requirement_id?: string; status?: string; title?: string | null }[] | null;
}

const STATUS_WORDS: Record<string, string> = {
  satisfied: "checked and verified",
  missing: "not yet received (allowed to follow, where the client's rules say so)",
  not_accepted: "not accepted",
  uncertain: "checked by a coordinator",
};

async function lookup(trx: Tx, hash: string): Promise<LookupRow | undefined> {
  const result = await sql<LookupRow>`SELECT * FROM app.signoff_lookup(${hash})`.execute(trx);
  return result.rows[0];
}

/** Refuses a link that cannot be used, without saying more than the client needs. */
function usable(row: LookupRow | undefined): LookupRow {
  if (!row) throw new HttpProblem(404, "This sign-off link is not valid.");
  if (row.used_at) {
    throw new HttpProblem(410, "This sign-off link was already used.", { title: "Link used" });
  }
  if (new Date(row.expires_at).getTime() <= Date.now()) {
    throw new HttpProblem(410, "This sign-off link has expired; ask the agency for a new one.", {
      title: "Link expired",
    });
  }
  if (row.case_state !== "client_signoff") {
    throw new HttpProblem(410, "This case no longer needs your sign-off.", { title: "Not needed" });
  }
  return row;
}

export const signoffRoutes: FastifyPluginAsyncZod<SignoffRouteOptions> = async (app, options) => {
  const scope = { tenantId: options.tenantId };

  async function hashOf(token: string): Promise<string> {
    const hash = verifiedHash(token, await options.secret());
    if (!hash) throw new HttpProblem(404, "This sign-off link is not valid.");
    return hash;
  }

  app.get(
    "/signoff/:token",
    {
      schema: {
        tags: ["signoff"],
        summary: "The sign-off page: the case summary and the documents this client may see",
        params: TokenParams,
        response: { 200: SignoffViewSchema, 404: ProblemSchema, 410: ProblemSchema },
      },
    },
    async (request, reply) => {
      const hash = await hashOf(request.params.token);
      const view = await options.db.transaction(scope, async (trx) => {
        const row = usable(await lookup(trx, hash));
        const documents = await sql<{
          document_id: string;
          document_type: string;
          filename: string;
        }>`SELECT * FROM app.signoff_documents(${hash})`.execute(trx);
        return { row, documents: documents.rows };
      });
      const { row } = view;
      reply.header("cache-control", "no-store");
      return SignoffViewSchema.parse({
        case_id: row.case_id,
        client_name: row.client_name ?? "The client",
        candidate_name: row.candidate_name ?? "The candidate",
        role: row.role ?? "Not given",
        start_date: row.start_date,
        summary: (row.summary ?? []).map(
          (item) =>
            `${item.title ?? item.requirement_id ?? "Item"}: ${
              STATUS_WORDS[item.status ?? ""] ?? (item.status ?? "checked").replaceAll("_", " ")
            }`,
        ),
        documents: view.documents.map((d) => ({
          document_id: d.document_id,
          document_type: d.document_type,
          filename: d.filename,
        })),
        expires_at: new Date(row.expires_at).toISOString(),
      });
    },
  );

  app.post(
    "/signoff/:token",
    {
      schema: {
        tags: ["signoff"],
        summary: "Approve, or reject with a comment (the link then stops working)",
        params: TokenParams,
        body: SignoffDecisionSchema,
        response: {
          202: Accepted,
          404: ProblemSchema,
          410: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const body = request.body;
      if (body.decision === "reject" && !body.comment) {
        throw new HttpProblem(422, "Say why you reject, so the agency can act on it.", {
          errors: [{ path: "body.comment", message: "a comment is required to reject" }],
        });
      }
      const hash = await hashOf(request.params.token);
      await options.db.transaction(scope, async (trx) => {
        usable(await lookup(trx, hash));
        const used = await sql<{ token_id: string; case_id: string; case_version: number }>`
          SELECT * FROM app.signoff_use(${hash}, ${body.decision})`.execute(trx);
        const row = used.rows[0];
        // Someone used the link a moment ago, or the case moved on: the same answer as above.
        if (!row) throw new HttpProblem(410, "This sign-off link was already used.");
        const envelope = buildEnvelope(
          "case.signoff_decided",
          {
            token_id: row.token_id,
            decided_at: new Date().toISOString(),
            signer_email: null,
            decision: body,
          },
          {
            tenantId: options.tenantId,
            idempotencyKey: `${row.case_id}:signoff:${row.token_id}`,
            caseId: row.case_id,
            expectedCaseVersion: row.case_version,
          },
        );
        await writeOutbox(trx, envelope);
        await audit(trx, {
          tenantId: options.tenantId,
          actor: `signoff:${row.token_id}`,
          action: `signoff.${body.decision}`,
          target: `case:${row.case_id}`,
          details: { token_id: row.token_id, case_version: row.case_version },
        });
      });
      return reply.code(202).send({ status: "recorded", decision: body.decision });
    },
  );
};
