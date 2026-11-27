// Pino options for Fastify: JSON lines with every field and message masked before it is written.
import type { FastifyServerOptions } from "fastify";

import { mask, maskValue } from "./mask.js";

interface RequestLike {
  method?: string;
  url?: string;
  ip?: string;
  id?: string;
}

interface ReplyLike {
  statusCode?: number;
}

export function loggerOptions(level: string, service = "api"): FastifyServerOptions["logger"] {
  return {
    level,
    base: { service },
    timestamp: () => `,"time":"${new Date().toISOString()}"`,
    messageKey: "message",
    formatters: {
      level: (label) => ({ level: label }),
      log: (object) => maskValue(object) as Record<string, unknown>,
    },
    hooks: {
      logMethod(args, method) {
        const masked = args.map((arg) => (typeof arg === "string" ? mask(arg) : arg));
        return method.apply(this, masked as Parameters<typeof method>);
      },
    },
    serializers: {
      // Only what helps debugging: never headers, cookies or bodies.
      req: (request: RequestLike) => ({
        id: request.id,
        method: request.method,
        url: request.url ? mask(request.url.split("?")[0] ?? "") : undefined,
        ip: request.ip,
      }),
      res: (reply: ReplyLike) => ({ statusCode: reply.statusCode }),
    },
  };
}
