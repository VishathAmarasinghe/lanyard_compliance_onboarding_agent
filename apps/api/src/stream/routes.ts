// GET /stream: Server-Sent Events for case changes (architecture section 18, SPEC-05 R05-1).
//
// Each stream carries only events for clients the user may see (triage cases, which have no
// client yet, are visible to every staff member, as in the views). The stream re-checks the
// session every minute and closes when it is revoked or expires; the browser's EventSource then
// reconnects, and a signed-out user gets 401.
import type { FastifyPluginAsync } from "fastify";

import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { AuthService } from "../auth/service.js";
import type {
  ActivityChangedEvent,
  CaseChangeSource,
  CaseChangedEvent,
  StreamSignal,
} from "./notifications.js";

export interface StreamRouteOptions {
  source: CaseChangeSource;
  auth: AuthService;
  heartbeatMs?: number;
  recheckMs?: number;
}

export function canSee(event: CaseChangedEvent, tenantId: string, clientIds: ReadonlySet<string>) {
  return (
    event.tenant_id === tenantId && (event.client_id === null || clientIds.has(event.client_id))
  );
}

/** An activity card (SPEC-29): the case rule, and a card with no case for leads and admins. */
export function canSeeActivity(
  event: ActivityChangedEvent,
  tenantId: string,
  clientIds: ReadonlySet<string>,
  role: string,
): boolean {
  if (event.tenant_id !== tenantId) return false;
  const lead = role === "admin" || role === "compliance_lead";
  if (!event.has_case) return lead;
  return lead || event.client_id === null || clientIds.has(event.client_id);
}

function frame(event: string, data: unknown, id?: string): string {
  return `${id ? `id: ${id}\n` : ""}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

export const streamRoutes: FastifyPluginAsync<StreamRouteOptions> = async (app, options) => {
  const heartbeatMs = options.heartbeatMs ?? 15_000;
  const recheckMs = options.recheckMs ?? 60_000;
  const open = new Set<() => void>();
  // Shutdown ends every open stream first (preClose), so closing the server never waits on them.
  app.addHook("preClose", async () => {
    for (const close of [...open]) close();
  });

  app.get(
    "/stream",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary:
          "Server-Sent Events: `case.changed`, `activity.changed`, `agent_run.changed` and the user's own `knowledge_chat.changed`, `case_chat.changed` and `rule_draft.changed`",
        produces: ["text/event-stream"],
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const user = await options.auth.currentUser(auth);
      let clientIds = new Set(user.client_ids);
      const raw = reply.raw;

      reply.hijack();
      raw.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-store, no-transform",
        connection: "keep-alive",
        "x-accel-buffering": "no",
      });
      raw.write(`retry: 3000\n\n`);
      raw.write(frame("ready", { client_ids: [...clientIds] }));

      const send = (signal: StreamSignal) => {
        if (signal.kind === "resync") {
          raw.write(frame("resync", {}));
        } else if (signal.kind === "knowledge_chat_changed") {
          // A knowledge test answer goes to the person who asked, and to nobody else.
          if (signal.event.tenant_id === auth.tenantId && signal.event.user_id === auth.userId) {
            raw.write(frame("knowledge_chat.changed", signal.event));
          }
        } else if (signal.kind === "case_chat_changed") {
          // A copilot answer or card goes to the person who asked, and to nobody else.
          if (signal.event.tenant_id === auth.tenantId && signal.event.user_id === auth.userId) {
            raw.write(frame("case_chat.changed", signal.event));
          }
        } else if (signal.kind === "rule_draft_changed") {
          // A rule draft's progress goes to the person who asked for it, and to nobody else.
          if (signal.event.tenant_id === auth.tenantId && signal.event.user_id === auth.userId) {
            raw.write(frame("rule_draft.changed", signal.event));
          }
        } else if (signal.kind === "agent_run_changed") {
          // The case rule: a run on a client the user may not see is never sent.
          const event = signal.event;
          if (
            event.tenant_id === auth.tenantId &&
            (event.client_id === null || event.client_id === undefined
              ? auth.role === "admin" || auth.role === "compliance_lead"
              : clientIds.has(event.client_id))
          ) {
            raw.write(frame("agent_run.changed", event));
          }
        } else if (signal.kind === "activity_changed") {
          if (canSeeActivity(signal.event, auth.tenantId, clientIds, auth.role)) {
            raw.write(frame("activity.changed", signal.event));
          }
        } else if (canSee(signal.event, auth.tenantId, clientIds)) {
          raw.write(
            frame("case.changed", signal.event, `${signal.event.case_id}:${signal.event.version}`),
          );
        }
      };
      const unsubscribe = options.source.subscribe(send);
      const heartbeat = setInterval(() => raw.write(`: keep-alive\n\n`), heartbeatMs);
      const recheck = setInterval(() => {
        void (async () => {
          const session = await options.auth.authenticate(request.cookies.lanyard_session ?? "");
          if (!session) {
            close();
            return;
          }
          clientIds = new Set((await options.auth.currentUser(session)).client_ids);
        })().catch((error: unknown) =>
          request.log.warn({ err: error }, "stream session check failed"),
        );
      }, recheckMs);
      heartbeat.unref();
      recheck.unref();

      let closed = false;
      function close() {
        if (closed) return;
        closed = true;
        open.delete(close);
        clearInterval(heartbeat);
        clearInterval(recheck);
        unsubscribe();
        raw.end();
      }
      open.add(close);
      request.raw.on("close", close);
    },
  );
};
