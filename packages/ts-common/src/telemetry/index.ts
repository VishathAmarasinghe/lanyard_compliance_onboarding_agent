// OpenTelemetry for the TypeScript processes (architecture section 23, SPEC-21).
//
//   initTelemetry({ serviceName: "api", mask, endpoint: process.env.OTEL_EXPORTER_OTLP_ENDPOINT });
//   await withSpan("invoke_workflow", { "lanyard.workflow.step": "webhook" }, async (span) => ...);
//   buildEnvelope(..., { traceparent: currentTraceparent() });
//
// - A recording tracer provider is always installed, so trace IDs exist and travel in envelopes;
//   with an endpoint set, spans are also exported to the collector over OTLP/HTTP (protobuf).
// - Every span passes `MaskingSpanExporter` first: attribute values, event attributes and the
//   status message go through the caller's `mask` (the API's `logging/mask.ts`, the same rules as
//   the Python platform). The collector's redaction processor is the second layer (R21-3).
// - The context manager is AsyncLocalStorage, so a span is current across `await`s.
// - Span names and keys follow the pinned GenAI conventions (1.44.0), as the Python side does.
import {
  context,
  createContextKey,
  propagation,
  SpanKind,
  SpanStatusCode,
  trace,
  type Attributes,
  type AttributeValue,
  type Context,
  type Span,
  type Tracer,
} from "@opentelemetry/api";
import { ExportResultCode, type ExportResult } from "@opentelemetry/core";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { resourceFromAttributes } from "@opentelemetry/resources";
import {
  BatchSpanProcessor,
  type ReadableSpan,
  type SpanExporter,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";

export { SpanKind, SpanStatusCode, type Span } from "@opentelemetry/api";

export const GENAI_SEMCONV_VERSION = "1.44.0";
export const GENAI_SCHEMA_URL = `https://opentelemetry.io/schemas/${GENAI_SEMCONV_VERSION}`;

/** Section 23 span names (the TypeScript side starts `invoke_workflow` at the edge). */
export const SPAN = {
  workflow: "invoke_workflow",
  scan: "scan",
  agent: "invoke_agent",
  chat: "chat",
  tool: "execute_tool",
  retrieval: "retrieval",
  gate: "policy_gate",
  action: "action",
} as const;

export const ATTR = {
  operation: "gen_ai.operation.name",
  conversation: "gen_ai.conversation.id",
  spanType: "lanyard.span.type",
  caseId: "lanyard.case_id",
  clientId: "lanyard.client_id",
  tenantId: "lanyard.tenant_id",
  step: "lanyard.workflow.step",
  session: "langfuse.session.id",
  observationType: "langfuse.observation.type",
  traceName: "langfuse.trace.name",
  input: "langfuse.observation.input",
  output: "langfuse.observation.output",
} as const;

export type Mask = (text: string) => string;

const REDACTED = "[REDACTED]";
const MAX_TEXT = 4000;
const SENSITIVE_LEAVES = new Set([
  "password",
  "secret",
  "token",
  "authorization",
  "cookie",
  "apikey",
  "nic",
  "passport",
  "email",
  "phone",
  "dob",
  "dateofbirth",
  "accountnumber",
]);

function sensitiveKey(key: string): boolean {
  const leaf = (key.split(".").pop() ?? key).toLowerCase().replace(/[-_]/g, "");
  return SENSITIVE_LEAVES.has(leaf);
}

/** One attribute value with personal data masked (a sensitive key hides the whole value). */
export function maskAttribute(key: string, value: AttributeValue, mask: Mask): AttributeValue {
  if (sensitiveKey(key)) return REDACTED;
  if (typeof value === "string") return mask(value).slice(0, MAX_TEXT);
  if (Array.isArray(value) && value.every((item) => typeof item === "string")) {
    return (value as string[]).map((item) => mask(item).slice(0, MAX_TEXT));
  }
  return value;
}

export function maskAttributes(attributes: Attributes | undefined, mask: Mask): Attributes {
  const out: Attributes = {};
  for (const [key, value] of Object.entries(attributes ?? {})) {
    if (value !== undefined) out[key] = maskAttribute(key, value, mask);
  }
  return out;
}

/** A copy of `span` with its attributes, event attributes and status message masked. */
export function maskedSpan(span: ReadableSpan, mask: Mask): ReadableSpan {
  return {
    name: span.name,
    kind: span.kind,
    spanContext: () => span.spanContext(),
    parentSpanContext: span.parentSpanContext,
    startTime: span.startTime,
    endTime: span.endTime,
    status: span.status.message
      ? { ...span.status, message: mask(span.status.message) }
      : span.status,
    attributes: maskAttributes(span.attributes, mask),
    links: span.links,
    events: span.events.map((event) => ({
      ...event,
      attributes: maskAttributes(event.attributes, mask),
    })),
    duration: span.duration,
    ended: span.ended,
    resource: span.resource,
    instrumentationScope: span.instrumentationScope,
    droppedAttributesCount: span.droppedAttributesCount,
    droppedEventsCount: span.droppedEventsCount,
    droppedLinksCount: span.droppedLinksCount,
  };
}

/** Masks each span, then hands the batch to the wrapped exporter. */
export class MaskingSpanExporter implements SpanExporter {
  constructor(
    private readonly inner: SpanExporter,
    private readonly mask: Mask,
  ) {}

  export(spans: ReadableSpan[], done: (result: ExportResult) => void): void {
    this.inner.export(
      spans.map((span) => maskedSpan(span, this.mask)),
      done,
    );
  }

  shutdown(): Promise<void> {
    return this.inner.shutdown();
  }

  forceFlush(): Promise<void> {
    return this.inner.forceFlush?.() ?? Promise.resolve();
  }
}

/** Keeps every exported span (already masked) in memory: for tests. */
export class MemorySpanExporter implements SpanExporter {
  readonly spans: ReadableSpan[] = [];

  export(spans: ReadableSpan[], done: (result: ExportResult) => void): void {
    this.spans.push(...spans);
    done({ code: ExportResultCode.SUCCESS });
  }

  clear(): void {
    this.spans.length = 0;
  }

  shutdown(): Promise<void> {
    return Promise.resolve();
  }
}

export interface TelemetryOptions {
  serviceName: string;
  mask: Mask;
  /** The collector's OTLP/HTTP base URL (`http://otel-collector:4318`); empty: record only. */
  endpoint?: string | undefined;
  environment?: string | undefined;
  release?: string | undefined;
  /** Replaces the OTLP exporter (still behind masking): tests collect spans in memory. */
  exporter?: SpanExporter;
  /** Extra processors, added as they are. */
  processors?: SpanProcessor[];
}

interface State {
  provider: NodeTracerProvider | null;
  mask: Mask;
}

const state: State = { provider: null, mask: (text) => text };

/** Start telemetry for this process once; later calls return the same provider. */
export function initTelemetry(options: TelemetryOptions): NodeTracerProvider {
  if (state.provider) return state.provider;
  state.mask = options.mask;
  const endpoint = (options.endpoint ?? "").replace(/\/+$/, "");
  const exporter =
    options.exporter ??
    (endpoint ? new OTLPTraceExporter({ url: `${endpoint}/v1/traces` }) : undefined);
  const processors: SpanProcessor[] = [];
  if (exporter) {
    processors.push(new BatchSpanProcessor(new MaskingSpanExporter(exporter, options.mask)));
  }
  processors.push(...(options.processors ?? []));
  const provider = new NodeTracerProvider({
    resource: resourceFromAttributes({
      "service.name": options.serviceName,
      "service.namespace": "lanyard",
      "service.version": options.release ?? "0.1.0",
      "deployment.environment.name": options.environment ?? "local",
    }),
    spanProcessors: processors,
  });
  // AsyncLocalStorage context and the W3C trace-context propagator.
  provider.register();
  state.provider = provider;
  return provider;
}

/** Flush and stop (on shutdown; safe to call twice). */
export async function shutdownTelemetry(): Promise<void> {
  const provider = state.provider;
  state.provider = null;
  await provider?.shutdown();
}

export async function forceFlush(): Promise<void> {
  await state.provider?.forceFlush();
}

/** A tracer. The pinned GenAI version is on every span's attributes' names, not on the tracer:
 * `getTracer` in @opentelemetry/api 1.9 takes no schema URL. */
export function tracer(name = "lanyard"): Tracer {
  return trace.getTracer(name, GENAI_SEMCONV_VERSION);
}

function primitive(value: unknown, mask: Mask): AttributeValue | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value === "string") return mask(value).slice(0, MAX_TEXT);
  if (typeof value === "number" || typeof value === "boolean") return value;
  if (Array.isArray(value) && value.every((item) => typeof item === "string")) {
    return value.map((item: string) => mask(item).slice(0, MAX_TEXT));
  }
  return mask(JSON.stringify(value)).slice(0, MAX_TEXT);
}

/** Attributes ready for a span: no empty values, primitives only, personal data masked. */
export function cleanAttributes(attributes: Record<string, unknown> | undefined): Attributes {
  const out: Attributes = {};
  for (const [key, value] of Object.entries(attributes ?? {})) {
    const clean = primitive(value, state.mask);
    if (clean !== undefined) out[key] = sensitiveKey(key) ? REDACTED : clean;
  }
  return out;
}

export function setAttributes(span: Span, attributes: Record<string, unknown>): void {
  if (span.isRecording()) span.setAttributes(cleanAttributes(attributes));
}

export interface SpanOptions {
  kind?: SpanKind;
  tracerName?: string;
  /** Start a new trace even when one is current (an edge request from outside). */
  root?: boolean;
}

/** Run `fn` inside a current span named `name`; an error is recorded and rethrown. */
export async function withSpan<T>(
  name: string,
  attributes: Record<string, unknown>,
  fn: (span: Span) => Promise<T> | T,
  options: SpanOptions = {},
): Promise<T> {
  return tracer(options.tracerName).startActiveSpan(
    name,
    {
      kind: options.kind ?? SpanKind.INTERNAL,
      attributes: cleanAttributes({ [ATTR.spanType]: name, ...attributes }),
      root: options.root ?? false,
    },
    async (span) => {
      try {
        return await fn(span);
      } catch (error) {
        const failure = error instanceof Error ? error : new Error(String(error));
        span.recordException({ name: failure.name, message: state.mask(failure.message) });
        span.setStatus({ code: SpanStatusCode.ERROR, message: failure.name });
        throw error;
      } finally {
        span.end();
      }
    },
  );
}

/** `invoke_workflow` at the edge: one case step, with the case as the Langfuse session. */
export function workflowAttributes(step: string, caseId?: string | null): Record<string, unknown> {
  return {
    [ATTR.operation]: "invoke_workflow",
    [ATTR.step]: step,
    [ATTR.observationType]: "chain",
    [ATTR.input]: JSON.stringify({ step, case_id: caseId ?? null }),
    [ATTR.caseId]: caseId ?? undefined,
    [ATTR.session]: caseId ?? undefined,
    [ATTR.conversation]: caseId ?? undefined,
  };
}

/** A request's server span as its trace's root; `marked` once the trace reaches a worker. */
export interface TraceRoot {
  span: Span;
  name: string;
  marked: boolean;
}

const TRACE_ROOT = createContextKey("lanyard.trace_root");

/** `ctx` with `root.span` current and recorded as the root of its trace. */
export function withTraceRoot(ctx: Context, root: TraceRoot): Context {
  return trace.setSpan(ctx, root.span).setValue(TRACE_ROOT, root);
}

/**
 * Make the current trace's root visible in Langfuse. Langfuse receives only spans with a
 * Langfuse type and builds the tree from parent links; without its root, a trace has no name
 * ("undefined") and each worker's steps show as separate pieces. Called when the trace leaves
 * this process, so a request that only reads data never becomes a Langfuse trace.
 */
export function markLangfuseRoot(): void {
  const root = context.active().getValue(TRACE_ROOT) as TraceRoot | undefined;
  if (!root || root.marked || !root.span.isRecording()) return;
  root.marked = true;
  root.span.setAttributes({
    [ATTR.observationType]: "span",
    [ATTR.traceName]: root.name,
    // The trace's input in Langfuse is its root's: what was asked of the API.
    [ATTR.input]: JSON.stringify({ request: root.name }),
  });
}

/** The `traceparent` to put in an outgoing envelope or message, or null outside a trace. */
export function currentTraceparent(): string | null {
  const carrier: Record<string, string> = {};
  propagation.inject(context.active(), carrier);
  const traceparent = carrier["traceparent"] ?? null;
  if (traceparent) markLangfuseRoot();
  return traceparent;
}

/** The current trace ID as 32 hex characters, or null outside a recorded span. */
export function currentTraceId(): string | null {
  const span = trace.getSpan(context.active());
  const id = span?.spanContext().traceId;
  return id && !/^0+$/.test(id) ? id : null;
}
