// The API's transactional outbox (architecture section 17, SPEC-05 R05-4).
//
// `writeOutbox` inserts a message in the caller's transaction, so it is published if and only if
// the change commits. Rows carry `producer = 'api'` (a row-level policy refuses anything else);
// the SPEC-04 relay publishes them. A repeated idempotency key or message ID inserts nothing.
import { EnvelopeSchema, type Envelope } from "@lanyard/ts-common/contracts";
import { currentTraceparent } from "@lanyard/ts-common/telemetry";

import type { Tx } from "../db/database.js";
import { uuidv7 } from "../ids.js";

type EnvelopeType = Envelope["type"];
type PayloadOf<K extends EnvelopeType> = Extract<Envelope, { type: K }>["payload"];

export interface EnvelopeOptions {
  tenantId: string;
  idempotencyKey: string;
  caseId?: string | null;
  expectedCaseVersion?: number | null;
  messageId?: string;
  occurredAt?: Date;
  traceparent?: string | null;
}

/** Wrap a payload in its envelope and validate the result against the contract. */
export function buildEnvelope<K extends EnvelopeType>(
  type: K,
  payload: PayloadOf<K>,
  options: EnvelopeOptions,
): Extract<Envelope, { type: K }> {
  const envelope = EnvelopeSchema.parse({
    message_id: options.messageId ?? uuidv7(),
    type,
    schema_version: 1,
    tenant_id: options.tenantId,
    case_id: options.caseId ?? null,
    expected_case_version: options.expectedCaseVersion ?? null,
    occurred_at: (options.occurredAt ?? new Date()).toISOString(),
    // The current trace travels with the message, so one case is one trace (SPEC-21).
    traceparent: options.traceparent === undefined ? currentTraceparent() : options.traceparent,
    idempotency_key: options.idempotencyKey,
    payload,
  });
  return envelope as Extract<Envelope, { type: K }>;
}

/** Queue `envelope` for publishing; false when its idempotency key is already queued. */
export async function writeOutbox(
  trx: Tx,
  envelope: Envelope,
  options: { routingKey?: string } = {},
): Promise<boolean> {
  // No conflict target and no RETURNING: both need SELECT on outbox, which the API role lacks.
  const result = await trx
    .insertInto("outbox")
    .values({
      tenant_id: envelope.tenant_id,
      producer: "api",
      message_id: envelope.message_id,
      event_type: envelope.type,
      routing_key: options.routingKey ?? envelope.type,
      case_id: envelope.case_id ?? null,
      idempotency_key: envelope.idempotency_key,
      envelope: JSON.stringify(envelope),
    })
    .onConflict((conflict) => conflict.doNothing())
    .executeTakeFirst();
  return Number(result.numInsertedOrUpdatedRows ?? 0) === 1;
}
