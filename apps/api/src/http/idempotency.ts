// `Idempotency-Key` on every authenticated POST (architecture section 18, SPEC-05 R05-2).
//
// The first request with a key reserves it; when it finishes, its status and body are stored in
// Valkey for the TTL (24 hours by default). A repeat with the same key and body gets the stored
// response; a repeat while the first is still running gets 409; the same key with a different
// body gets 422. Keys are scoped to the user and the route, so one user can never replay
// another's response. Unauthenticated POSTs (login, webhooks) ignore the header: replaying a
// login would replay its session cookie, and webhooks are deduplicated by Message-ID instead.
import { createHash } from "node:crypto";

import type { FastifyReply, FastifyRequest } from "fastify";
import fp from "fastify-plugin";

import type { KeyValueStore } from "../kv/store.js";
import { HttpProblem } from "./problem.js";

export const IDEMPOTENCY_HEADER = "idempotency-key";
const KEY_PATTERN = /^[\x21-\x7e]{1,255}$/;
const PENDING_TTL_SECONDS = 120;
const MAX_STORED_BYTES = 1024 * 1024;

interface StoredResponse {
  state: "pending" | "done";
  fingerprint: string;
  status?: number;
  contentType?: string;
  body?: string;
}

declare module "fastify" {
  interface FastifyRequest {
    idempotency: { storeKey: string; fingerprint: string } | null;
  }
}

function fingerprint(request: FastifyRequest): string {
  const body = request.body;
  if (body === undefined || body === null || typeof body !== "object") return "";
  // Multipart bodies are streamed, not parsed here; the key alone identifies them.
  if (request.headers["content-type"]?.startsWith("multipart/")) return "";
  return createHash("sha256").update(JSON.stringify(body)).digest("hex");
}

export const idempotencyPlugin = fp<{ store: KeyValueStore; ttlSeconds: number }>(
  async (app, { store, ttlSeconds }) => {
    app.decorateRequest("idempotency", null);

    app.addHook("preHandler", async (request: FastifyRequest, reply: FastifyReply) => {
      const raw = request.headers[IDEMPOTENCY_HEADER];
      if (request.method !== "POST" || raw === undefined || !request.auth) return;
      const key = Array.isArray(raw) ? raw[0] : raw;
      if (!key || !KEY_PATTERN.test(key)) {
        throw new HttpProblem(400, "Idempotency-Key must be 1 to 255 visible ASCII characters.");
      }
      const route = request.routeOptions.url ?? request.url.split("?")[0];
      const storeKey = `idem:${request.auth.tenantId}:${request.auth.userId}:${route}:${key}`;
      const print = fingerprint(request);

      const reserved = await store.setIfAbsent(
        storeKey,
        JSON.stringify({ state: "pending", fingerprint: print } satisfies StoredResponse),
        PENDING_TTL_SECONDS,
      );
      if (reserved) {
        request.idempotency = { storeKey, fingerprint: print };
        return;
      }
      const existing = JSON.parse((await store.get(storeKey)) ?? "null") as StoredResponse | null;
      if (!existing) {
        throw new HttpProblem(409, "This Idempotency-Key was just released; retry the request.");
      }
      if (existing.fingerprint !== print) {
        throw new HttpProblem(422, "This Idempotency-Key was used with a different request body.");
      }
      if (existing.state === "pending") {
        throw new HttpProblem(
          409,
          "A request with this Idempotency-Key is still being processed.",
          {
            headers: { "retry-after": "2" },
          },
        );
      }
      return reply
        .code(existing.status ?? 200)
        .header("idempotent-replayed", "true")
        .type(existing.contentType ?? "application/json")
        .send(existing.body ?? "");
    });

    app.addHook("onSend", async (request, reply, payload) => {
      const pending = request.idempotency;
      if (!pending) return payload;
      request.idempotency = null;
      if (reply.statusCode >= 500) {
        // A server error is not a result: release the key so the client may retry.
        await store.delete(pending.storeKey);
        return payload;
      }
      const body =
        typeof payload === "string"
          ? payload
          : Buffer.isBuffer(payload)
            ? payload.toString("utf8")
            : payload == null
              ? ""
              : undefined;
      if (body === undefined || body.length > MAX_STORED_BYTES) {
        await store.delete(pending.storeKey);
        return payload;
      }
      const contentType = reply.getHeader("content-type");
      const record: StoredResponse = {
        state: "done",
        fingerprint: pending.fingerprint,
        status: reply.statusCode,
        contentType: typeof contentType === "string" ? contentType : undefined,
        body,
      };
      await store.set(pending.storeKey, JSON.stringify(record), ttlSeconds);
      return payload;
    });
  },
  { name: "lanyard-idempotency" },
);
