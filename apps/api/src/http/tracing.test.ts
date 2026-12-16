// SPEC-21: each request is a server span, handlers run inside it, envelopes carry its trace,
// an outside `traceparent` never joins our trace, and the case page gets its trace link.
import {
  initTelemetry,
  MemorySpanExporter,
  forceFlush,
  SPAN,
  withSpan,
} from "@lanyard/ts-common/telemetry";
import Fastify from "fastify";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";

import { traceUrl } from "../cases/mappers.js";
import { mask } from "../logging/mask.js";
import { buildEnvelope } from "../outbox/writer.js";
import { tracingPlugin } from "./tracing.js";

const exporter = new MemorySpanExporter();
const TRACE = "0af7651916cd43dd8448eb211c80319c";

beforeAll(() => {
  initTelemetry({ serviceName: "api-test", mask, exporter });
});
beforeEach(() => exporter.clear());

function filesReady(traceparent?: string | null) {
  return buildEnvelope(
    "case.files_ready",
    { upload_id: "0195f0e2-6a8b-7c3d-9e4f-1a2b3c4d5e6f", verdicts: [] },
    {
      tenantId: "talentbridge",
      idempotencyKey: "case.files_ready:test",
      ...(traceparent === undefined ? {} : { traceparent }),
    },
  );
}

describe("tracing", () => {
  it("runs a handler inside its request's span and starts a new trace", async () => {
    const app = Fastify();
    await app.register(tracingPlugin);
    let traceparent: string | null = null;
    app.post("/v1/webhooks/email", async () => {
      await withSpan(SPAN.workflow, { "lanyard.workflow.step": "email_intake" }, () => {
        traceparent = filesReady().traceparent ?? null;
      });
      return { ok: true };
    });
    app.get("/healthz", async () => ({ ok: true }));
    const response = await app.inject({
      method: "POST",
      url: "/v1/webhooks/email",
      // A header from outside: never trusted, never joined.
      headers: { traceparent: `00-${TRACE}-b7ad6b7169203331-01` },
    });
    expect(response.statusCode).toBe(200);
    await app.inject({ method: "GET", url: "/healthz" });
    await forceFlush();
    const server = exporter.spans.find((s) => s.name === "POST /v1/webhooks/email");
    const workflow = exporter.spans.find((s) => s.name === "invoke_workflow");
    expect(server?.attributes["http.response.status_code"]).toBe(200);
    expect(workflow?.parentSpanContext?.spanId).toBe(server?.spanContext().spanId);
    expect(server?.spanContext().traceId).not.toBe(TRACE);
    // The envelope written inside the request carries the request's trace.
    expect(traceparent).toContain(server?.spanContext().traceId);
    expect(exporter.spans.some((s) => s.name.includes("healthz"))).toBe(false);
    await app.close();
  });

  it("makes a request's span a named Langfuse root only when its trace reaches a worker", async () => {
    // Without its root, a Langfuse trace has no name ("undefined") and each worker's steps
    // show as separate pieces; a request that only reads data must not become a trace at all.
    const app = Fastify();
    await app.register(tracingPlugin);
    app.post("/v1/webhooks/email", async () => {
      await withSpan(SPAN.workflow, { "lanyard.workflow.step": "email_intake" }, () => {
        filesReady();
      });
      return { ok: true };
    });
    app.get("/v1/cases", async () => ({ items: [] }));
    await app.inject({ method: "POST", url: "/v1/webhooks/email" });
    await app.inject({ method: "GET", url: "/v1/cases" });
    await forceFlush();
    const intake = exporter.spans.find((s) => s.name === "POST /v1/webhooks/email");
    const read = exporter.spans.find((s) => s.name === "GET /v1/cases");
    expect(intake?.attributes["langfuse.observation.type"]).toBe("span");
    expect(intake?.attributes["langfuse.trace.name"]).toBe("POST /v1/webhooks/email");
    expect(intake?.attributes["langfuse.observation.input"]).toBe(
      JSON.stringify({ request: "POST /v1/webhooks/email" }),
    );
    expect(intake?.attributes["langfuse.observation.output"]).toBe(
      JSON.stringify({ status_code: 200 }),
    );
    expect(read?.attributes["langfuse.observation.type"]).toBeUndefined();
    await app.close();
  });

  it("stamps no traceparent outside a trace, and keeps an explicit one", () => {
    expect(filesReady().traceparent).toBeNull();
    const explicit = `00-${TRACE}-b7ad6b7169203331-01`;
    expect(filesReady(explicit).traceparent).toBe(explicit);
  });

  it("builds the case page's trace link from the template (R21-2)", () => {
    const template = "http://localhost:3001/explore?trace={trace_id}";
    expect(traceUrl(template, TRACE)).toBe(`http://localhost:3001/explore?trace=${TRACE}`);
    expect(traceUrl(template, null)).toBeNull();
    expect(traceUrl(template, "not-a-trace")).toBeNull();
    expect(traceUrl("", TRACE)).toBeNull();
  });
});
