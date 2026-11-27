// Errors as `application/problem+json` (RFC 9457), shaped by the `Problem` contract.
import type { FieldProblem, Problem } from "@lanyard/ts-common/contracts";
import type { FastifyError, FastifyInstance, FastifyReply, FastifyRequest } from "fastify";
import {
  hasZodFastifySchemaValidationErrors,
  isResponseSerializationError,
} from "fastify-type-provider-zod";

import { mask } from "../logging/mask.js";

export const PROBLEM_CONTENT_TYPE = "application/problem+json";

const TITLES: Record<number, string> = {
  400: "Bad request",
  401: "Not authenticated",
  403: "Forbidden",
  404: "Not found",
  405: "Method not allowed",
  406: "Not acceptable",
  409: "Conflict",
  413: "Payload too large",
  415: "Unsupported media type",
  422: "Unprocessable content",
  429: "Too many requests",
  500: "Internal server error",
  502: "Bad gateway",
  503: "Service unavailable",
};

/** An error that becomes a problem response with its status, title and detail. */
export class HttpProblem extends Error {
  override readonly name = "HttpProblem";

  constructor(
    readonly status: number,
    readonly detail?: string,
    readonly options: {
      title?: string;
      type?: string;
      errors?: FieldProblem[];
      headers?: Record<string, string>;
    } = {},
  ) {
    super(detail ?? TITLES[status] ?? "Error");
  }

  toProblem(instance?: string): Problem {
    return problem(this.status, this.detail, { ...this.options, instance });
  }
}

export function problem(
  status: number,
  detail?: string,
  options: { title?: string; type?: string; errors?: FieldProblem[]; instance?: string } = {},
): Problem {
  return {
    type: options.type ?? "about:blank",
    title: options.title ?? TITLES[status] ?? "Error",
    status,
    detail: detail ? detail.slice(0, 2000) : null,
    instance: options.instance ? options.instance.slice(0, 500) : null,
    errors: options.errors ?? [],
  };
}

export function sendProblem(
  reply: FastifyReply,
  value: Problem,
  headers: Record<string, string> = {},
): FastifyReply {
  return reply.code(value.status).headers(headers).type(PROBLEM_CONTENT_TYPE).send(value);
}

function validationErrors(error: FastifyError): FieldProblem[] {
  const issues = (error.validation ?? []) as Array<{
    instancePath?: string;
    message?: string;
    params?: { issue?: { path?: Array<string | number> } };
  }>;
  return issues.slice(0, 50).map((issue) => {
    const context = error.validationContext ?? "body";
    const path = issue.params?.issue?.path?.join(".") || issue.instancePath?.replace(/^\//, "");
    return {
      path: (path ? `${context}.${path.replaceAll("/", ".")}` : context).slice(0, 300),
      message: mask(issue.message ?? "is invalid").slice(0, 2000) || "is invalid",
    };
  });
}

/** Register the error and not-found handlers: every error leaves as a problem response. */
export function registerProblemHandlers(app: FastifyInstance): void {
  app.setErrorHandler((error: FastifyError, request: FastifyRequest, reply: FastifyReply) => {
    const instance = request.url.split("?")[0];
    if (error instanceof HttpProblem) {
      if (error.status >= 500) request.log.error({ err: error }, "request failed");
      return sendProblem(reply, error.toProblem(instance), error.options.headers);
    }
    if (hasZodFastifySchemaValidationErrors(error)) {
      return sendProblem(
        reply,
        problem(400, "The request does not match the schema.", {
          instance,
          errors: validationErrors(error),
        }),
      );
    }
    if (isResponseSerializationError(error)) {
      request.log.error({ err: error, issues: error.cause.issues }, "response failed its schema");
      return sendProblem(reply, problem(500, undefined, { instance }));
    }
    const status = error.statusCode ?? 500;
    if (status >= 500) {
      request.log.error({ err: error }, "request failed");
      return sendProblem(reply, problem(500, undefined, { instance }));
    }
    // Fastify's own client errors: bad JSON, body too large, wrong content type.
    const detail =
      error.code === "FST_ERR_CTP_BODY_TOO_LARGE"
        ? "The request body is larger than this endpoint accepts."
        : mask(error.message);
    return sendProblem(reply, problem(status, detail, { instance }));
  });

  app.setNotFoundHandler((request, reply) =>
    sendProblem(reply, problem(404, "No such endpoint.", { instance: request.url.split("?")[0] })),
  );
}
