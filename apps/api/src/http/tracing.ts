// One server span per API request (architecture section 23, SPEC-21).
//
// The span starts when the request arrives and ends with the response. Every route handler runs
// inside it, so the spans the handler starts (the intake's `invoke_workflow`) are its children
// and the envelopes it writes carry its trace. A request from outside always starts a new trace:
// an incoming `traceparent` header is ignored, because a caller on the internet must not be able
// to join or name our traces. Health checks and the API docs are not traced.
import { context, ROOT_CONTEXT, SpanKind, SpanStatusCode, type Span } from "@opentelemetry/api";
import {
  ATTR,
  cleanAttributes,
  tracer,
  withTraceRoot,
  type TraceRoot,
} from "@lanyard/ts-common/telemetry";
import type { FastifyReply, FastifyRequest, RouteHandlerMethod } from "fastify";
import fp from "fastify-plugin";

declare module "fastify" {
  interface FastifyRequest {
    otelSpan?: Span;
    traceRoot?: TraceRoot;
  }
}

const UNTRACED = [/^\/healthz/, /^\/readyz/, /^\/v1\/docs/];

function routeOf(request: FastifyRequest): string {
  return request.routeOptions.url ?? "unmatched";
}

/** The span (and Langfuse trace) name: method and route template, never a concrete path. */
function spanName(request: FastifyRequest): string {
  return `${request.method} ${routeOf(request)}`;
}

export const tracingPlugin = fp(
  async (app) => {
    app.decorateRequest("otelSpan", undefined);
    app.decorateRequest("traceRoot", undefined);

    app.addHook("onRequest", async (request) => {
      const route = routeOf(request);
      if (UNTRACED.some((pattern) => pattern.test(route))) return;
      request.otelSpan = tracer("lanyard.api").startSpan(
        spanName(request),
        {
          kind: SpanKind.SERVER,
          root: true,
          attributes: cleanAttributes({
            "http.request.method": request.method,
            "http.route": route,
            "url.scheme": request.protocol,
            "lanyard.request_id": request.id,
          }),
        },
        ROOT_CONTEXT,
      );
    });

    // Run each handler inside its request's span.
    app.addHook("onRoute", (route) => {
      const handler = route.handler as RouteHandlerMethod;
      route.handler = function traced(this: unknown, request: FastifyRequest, reply: FastifyReply) {
        const span = request.otelSpan;
        if (!span) return handler.call(this as never, request, reply);
        // The request's span is its trace's root: if the trace reaches a worker, it is the
        // root Langfuse needs (see `markLangfuseRoot`).
        request.traceRoot = { span, name: spanName(request), marked: false };
        return context.with(withTraceRoot(context.active(), request.traceRoot), () =>
          handler.call(this as never, request, reply),
        );
      } as RouteHandlerMethod;
    });

    app.addHook("onResponse", async (request, reply) => {
      const span = request.otelSpan;
      if (!span) return;
      span.setAttribute("http.response.status_code", reply.statusCode);
      // A Langfuse root shows how the request ended as the trace's output.
      if (request.traceRoot?.marked) {
        span.setAttribute(ATTR.output, JSON.stringify({ status_code: reply.statusCode }));
      }
      if (reply.statusCode >= 500) span.setStatus({ code: SpanStatusCode.ERROR });
      span.end();
    });

    app.addHook("onError", async (request, _reply, error) => {
      request.otelSpan?.recordException({ name: error.name, message: error.name });
    });
  },
  { name: "lanyard-tracing" },
);
