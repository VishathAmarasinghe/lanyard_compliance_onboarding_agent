// SPEC-21: TypeScript spans are masked before export and carry the trace into envelopes.
import { SpanStatusCode, trace } from "@opentelemetry/api";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";

import {
  currentTraceId,
  currentTraceparent,
  forceFlush,
  initTelemetry,
  maskAttribute,
  MemorySpanExporter,
  SPAN,
  setAttributes,
  withSpan,
  workflowAttributes,
} from "./index.js";

// A stand-in for the API's mask(): the real one lives in apps/api/src/logging/mask.ts.
const mask = (text: string): string =>
  text.replace(/\d{9}[VvXx]/g, "[NIC]").replace(/[A-Z]\d{7}/g, "[PASSPORT]");

const exporter = new MemorySpanExporter();

beforeAll(() => {
  initTelemetry({ serviceName: "ts-common-test", mask, exporter });
});

beforeEach(() => exporter.clear());

async function exported(): Promise<MemorySpanExporter["spans"]> {
  await forceFlush();
  return exporter.spans;
}

describe("telemetry", () => {
  it("names an edge span invoke_workflow, with the case as the session", async () => {
    await withSpan(SPAN.workflow, workflowAttributes("webhook", "TB-2026-0001"), () => undefined);
    const [span] = await exported();
    expect(span?.name).toBe("invoke_workflow");
    expect(span?.attributes["gen_ai.operation.name"]).toBe("invoke_workflow");
    expect(span?.attributes["langfuse.session.id"]).toBe("TB-2026-0001");
    expect(span?.attributes["lanyard.span.type"]).toBe("invoke_workflow");
  });

  it("masks every exported attribute, event and status message (R21-3)", async () => {
    await withSpan("intake", { "lanyard.note": "NIC 912345678V" }, (span) => {
      setAttributes(span, { "lanyard.candidate.email": "kasun@example.test" });
      // A library writing straight onto the span, past the helpers.
      span.setAttribute("free.text", "passport N1234567");
      span.addEvent("read", { text: "NIC 912345678V" });
      span.setStatus({ code: SpanStatusCode.ERROR, message: "bad N1234567" });
    });
    const [span] = await exported();
    const text = JSON.stringify([span?.attributes, span?.events, span?.status]);
    expect(text).not.toContain("912345678V");
    expect(text).not.toContain("N1234567");
    expect(text).not.toContain("kasun@example.test");
    expect(span?.attributes["lanyard.candidate.email"]).toBe("[REDACTED]");
  });

  it("records an error and rethrows it", async () => {
    await expect(
      withSpan("action", {}, () => {
        throw new Error("refused for 912345678V");
      }),
    ).rejects.toThrow("refused");
    const [span] = await exported();
    expect(span?.status.code).toBe(SpanStatusCode.ERROR);
    expect(JSON.stringify(span?.events)).not.toContain("912345678V");
  });

  it("puts the current trace in the traceparent for the next process", async () => {
    let traceparent: string | null = null;
    let traceId: string | null = null;
    await withSpan(SPAN.workflow, {}, () => {
      traceparent = currentTraceparent();
      traceId = currentTraceId();
    });
    expect(traceId).toMatch(/^[0-9a-f]{32}$/);
    expect(traceparent).toBe(`00-${traceId}-${(await exported())[0]?.spanContext().spanId}-01`);
    expect(currentTraceparent()).toBeNull();
    expect(trace.getActiveSpan()).toBeUndefined();
  });

  it("starts a new trace at the edge even inside another one", async () => {
    let inner: string | null = null;
    let outer: string | null = null;
    await withSpan("outer", {}, async () => {
      outer = currentTraceId();
      await withSpan("edge", {}, () => (inner = currentTraceId()), { root: true });
    });
    expect(inner).not.toBe(outer);
  });

  it("keeps numbers and booleans, and hides sensitive keys whole", () => {
    expect(maskAttribute("lanyard.attempt", 2, mask)).toBe(2);
    expect(maskAttribute("x.password", "hunter2", mask)).toBe("[REDACTED]");
    expect(maskAttribute("list", ["912345678V", "ok"], mask)).toEqual(["[NIC]", "ok"]);
  });
});
