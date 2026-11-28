// The audit log (architecture section 20): every decision and every admin change, written in the
// same transaction as the change it records. The table is append-only (a trigger refuses updates
// and deletes); details never carry personal values, only IDs and codes.
import type { Tx } from "../db/database.js";

export interface AuditEntry {
  tenantId: string;
  actor: string;
  action: string;
  target: string;
  details?: Record<string, unknown>;
}

export async function audit(trx: Tx, entry: AuditEntry): Promise<void> {
  await trx
    .insertInto("audit_log")
    .values({
      tenant_id: entry.tenantId,
      actor: entry.actor,
      action: entry.action,
      target: entry.target,
      details: JSON.stringify(entry.details ?? {}),
    })
    .execute();
}
