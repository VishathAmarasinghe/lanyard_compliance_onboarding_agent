// GET /healthz (liveness) and GET /readyz (readiness), for deploy scripts and Caddy.
import { HealthResponseSchema, ReadinessResponseSchema } from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";

export type ReadinessCheck = () => Promise<void>;

const CHECK_TIMEOUT_MS = 2_000;

async function passes(check: ReadinessCheck): Promise<boolean> {
  let timer: NodeJS.Timeout | undefined;
  try {
    await Promise.race([
      check(),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("timed out")), CHECK_TIMEOUT_MS);
      }),
    ]);
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

export const healthRoutes: FastifyPluginAsyncZod<{
  checks: Record<string, ReadinessCheck>;
}> = async (app, { checks }) => {
  app.get(
    "/healthz",
    {
      logLevel: "warn",
      schema: { tags: ["health"], summary: "Liveness", response: { 200: HealthResponseSchema } },
    },
    async () => ({ status: "ok" as const }),
  );

  app.get(
    "/readyz",
    {
      logLevel: "warn",
      schema: {
        tags: ["health"],
        summary: "Readiness: ok only when every dependency answers",
        response: { 200: ReadinessResponseSchema, 503: ReadinessResponseSchema },
      },
    },
    async (_request, reply) => {
      const names = Object.keys(checks);
      const results = await Promise.all(
        names.map((name) => passes(checks[name] as ReadinessCheck)),
      );
      const statuses = Object.fromEntries(
        names.map((name, index) => [name, results[index] ? ("ok" as const) : ("fail" as const)]),
      );
      const ok = results.every(Boolean);
      return reply.code(ok ? 200 : 503).send({ status: ok ? "ok" : "fail", checks: statuses });
    },
  );
};
