import Fastify from "fastify";
import { describe, expect, it } from "vitest";

import { MemoryStore } from "../kv/store.js";
import { idempotencyPlugin } from "./idempotency.js";
import { registerProblemHandlers } from "./problem.js";

async function app() {
  const server = Fastify();
  registerProblemHandlers(server);
  server.decorateRequest("auth", null);
  server.addHook("onRequest", async (request) => {
    const user = request.headers["x-user"];
    request.auth = user
      ? ({ tenantId: "talentbridge", userId: String(user) } as unknown as NonNullable<
          typeof request.auth
        >)
      : null;
  });
  await server.register(idempotencyPlugin, { store: new MemoryStore(), ttlSeconds: 60 });
  let effects = 0;
  let release: (() => void) | null = null;
  server.post("/things", async (request, reply) => {
    effects += 1;
    if ((request.body as { slow?: boolean } | undefined)?.slow) {
      await new Promise<void>((resolve) => (release = resolve));
    }
    return reply.code(201).send({ effect: effects });
  });
  return { server, effects: () => effects, release: () => release?.() };
}

const post = (key: string | undefined, body: unknown, user = "u1") => ({
  method: "POST" as const,
  url: "/things",
  headers: { "x-user": user, ...(key ? { "idempotency-key": key } : {}) },
  payload: body as Record<string, unknown>,
});

describe("Idempotency-Key", () => {
  it("replays the first response for the same key and body: one effect", async () => {
    const { server, effects } = await app();
    const first = await server.inject(post("k-1", { a: 1 }));
    const second = await server.inject(post("k-1", { a: 1 }));
    expect(first.statusCode).toBe(201);
    expect(second.statusCode).toBe(201);
    expect(second.body).toBe(first.body);
    expect(second.headers["idempotent-replayed"]).toBe("true");
    expect(effects()).toBe(1);
  });

  it("refuses the same key with another body (422) and keeps users apart", async () => {
    const { server, effects } = await app();
    await server.inject(post("k-2", { a: 1 }));
    expect((await server.inject(post("k-2", { a: 2 }))).statusCode).toBe(422);
    expect((await server.inject(post("k-2", { a: 1 }, "u2"))).statusCode).toBe(201);
    expect(effects()).toBe(2);
  });

  it("answers 409 while the first request is still running", async () => {
    const { server, release } = await app();
    const first = server.inject(post("k-3", { slow: true }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    const second = await server.inject(post("k-3", { slow: true }));
    expect(second.statusCode).toBe(409);
    release();
    expect((await first).statusCode).toBe(201);
  });

  it("ignores the header for anonymous requests and without a key", async () => {
    const { server, effects } = await app();
    await server.inject({ ...post("k-4", {}), headers: { "idempotency-key": "k-4" } });
    await server.inject({ ...post("k-4", {}), headers: { "idempotency-key": "k-4" } });
    await server.inject(post(undefined, {}));
    expect(effects()).toBe(3);
  });
});
