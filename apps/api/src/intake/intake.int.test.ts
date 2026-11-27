// SPEC-06 acceptance against real Postgres, Valkey and SeaweedFS (the local stack).
import http from "node:http";
import https from "node:https";

import { HeadObjectCommand, S3Client } from "@aws-sdk/client-s3";
import { sql } from "kysely";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";

import { Database, type Scope, type Tx } from "../db/database.js";
import { MemoryStore } from "../kv/store.js";
import { MemoryQuarantine } from "../storage/object-store.js";
import {
  createTenant,
  login,
  startApp,
  type TestApp,
  type TestTenant,
} from "../testing/fixtures.js";
import { buildEmail, fakePdf, fakePng, forwardOf } from "../testing/mime.js";
import { sign } from "./adapters/test-adapter.js";
import { parseRawEmail } from "./mime.js";
import { IntakeService } from "./service.js";

let tenant: TestTenant;
let api: TestApp;

beforeAll(async () => {
  tenant = await createTenant();
  api = await startApp(tenant);
});

afterAll(async () => {
  await api?.close();
  await tenant?.cleanup();
});

function webhook(
  raw: Buffer,
  extra: Record<string, unknown> = {},
  secret = api.config.email.hmacSecret!,
) {
  const body = JSON.stringify({ raw: raw.toString("base64"), ...extra });
  const timestamp = Math.floor(Date.now() / 1000);
  return api.app.inject({
    method: "POST",
    url: "/v1/webhooks/email",
    headers: {
      "content-type": "application/json",
      "x-lanyard-timestamp": String(timestamp),
      "x-lanyard-signature": sign(secret, timestamp, body),
    },
    payload: body,
  });
}

async function rows<T = Record<string, unknown>>(
  sql: string,
  params: unknown[] = [],
): Promise<T[]> {
  return (await tenant.admin.query(sql, params)).rows as T[];
}

async function emailByMessageId(messageId: string) {
  const [email] = await rows<{
    id: string;
    in_reply_to: string | null;
    references: string[];
    spf: string;
    dkim: string;
    links_found: Array<{ host: string; kind: string }>;
    forwarded_from: string | null;
    is_forward: boolean;
    rate_limited: boolean;
    ignored_parts: Array<{ filename: string }>;
  }>("SELECT * FROM inbound_emails WHERE tenant_id = $1 AND message_id = $2", [
    tenant.tenantId,
    messageId,
  ]);
  return email;
}

async function filesOf(emailId: string) {
  return rows<{
    id: string;
    filename: string;
    scan_status: string;
    scan_failure_reason: string | null;
    quarantine_key: string | null;
    source: string;
    upload_id: string;
  }>(
    `SELECT f.* FROM upload_files f JOIN uploads u ON u.id = f.upload_id
      WHERE u.inbound_email_id = $1 ORDER BY f.filename`,
    [emailId],
  );
}

async function outboxOf(uploadId: string) {
  return rows<{
    event_type: string;
    producer: string;
    envelope: { payload: Record<string, unknown> };
  }>(
    `SELECT event_type, producer, envelope FROM outbox
      WHERE tenant_id = $1 AND (envelope -> 'payload' -> 'file' ->> 'upload_id' = $2 OR envelope -> 'payload' ->> 'upload_id' = $2)`,
    [tenant.tenantId, uploadId],
  );
}

const unique = () => `<${crypto.randomUUID()}@example.test>`;

describe("POST /webhooks/email", () => {
  it("stores the email, its files in quarantine and one scan request per file", async () => {
    const messageId = unique();
    const pdf = fakePdf(3000);
    const response = await webhook(
      buildEmail({
        from: `Kasun <${tenant.emails.kasun}>`,
        messageId,
        inReplyTo: "<request-1@lanyard.example.test>",
        references: ["<start@example.test>", "<request-1@lanyard.example.test>"],
        parts: [{ filename: "nic.pdf", contentType: "application/pdf", data: pdf }],
      }),
      { spf: "pass", dkim: "fail" },
    );
    expect(response.statusCode).toBe(202);
    const email = await emailByMessageId(messageId);
    expect(email).toMatchObject({
      in_reply_to: "<request-1@lanyard.example.test>",
      references: ["<start@example.test>", "<request-1@lanyard.example.test>"],
      spf: "pass",
      dkim: "fail",
    });
    const [file] = await filesOf(email!.id);
    expect(file).toMatchObject({
      filename: "nic.pdf",
      scan_status: "pending",
      source: "attachment",
    });
    expect(file!.quarantine_key).toMatch(
      new RegExp(`^${tenant.tenantId}/${file!.upload_id}/[0-9a-f]{64}$`),
    );

    const outbox = await outboxOf(file!.upload_id);
    expect(outbox.map((row) => [row.event_type, row.producer])).toEqual([
      ["scan.requested", "api"],
    ]);

    const s3 = new S3Client({
      endpoint: process.env.S3_ENDPOINT,
      region: process.env.S3_REGION,
      forcePathStyle: true,
      credentials: {
        accessKeyId: process.env.S3_ADMIN_ACCESS_KEY!,
        secretAccessKey: process.env.S3_ADMIN_SECRET_KEY!,
      },
    });
    const head = await s3.send(
      new HeadObjectCommand({ Bucket: api.config.s3.quarantineBucket, Key: file!.quarantine_key! }),
    );
    expect(head.ContentLength).toBe(pdf.byteLength);
    s3.destroy();
  });

  it("creates nothing new for a repeated webhook", async () => {
    const raw = buildEmail({
      messageId: unique(),
      parts: [{ filename: "a.pdf", contentType: "application/pdf", data: fakePdf(4000) }],
    });
    const count = async () =>
      (await rows("SELECT 1 FROM outbox WHERE tenant_id = $1", [tenant.tenantId])).length;
    expect((await webhook(raw)).statusCode).toBe(202);
    const after = await count();
    const repeat = await webhook(raw);
    expect(repeat.statusCode).toBe(202);
    expect(await count()).toBe(after);
  });

  it("answers 401 to a bad signature and stores nothing", async () => {
    const messageId = unique();
    const response = await webhook(buildEmail({ messageId }), {}, "a-completely-different-secret");
    expect(response.statusCode).toBe(401);
    expect(await emailByMessageId(messageId)).toBeUndefined();
  });

  it("stores the small PDF, records a 40 MB file as rejected, and returns 202", async () => {
    const messageId = unique();
    const response = await webhook(
      buildEmail({
        messageId,
        parts: [
          {
            filename: "video.pdf",
            contentType: "application/pdf",
            data: Buffer.alloc(40 * 1024 * 1024, 7),
          },
          { filename: "offer.pdf", contentType: "application/pdf", data: fakePdf(5000) },
        ],
      }),
    );
    expect(response.statusCode).toBe(202);
    const files = await filesOf((await emailByMessageId(messageId))!.id);
    expect(files.map((f) => [f.filename, f.scan_status, f.scan_failure_reason])).toEqual([
      ["offer.pdf", "pending", null],
      ["video.pdf", "failed", "too_large"],
    ]);
    expect(files.find((f) => f.filename === "video.pdf")?.quarantine_key).toBeNull();
  });

  it("writes one case.files_ready with no files for an email with no attachment", async () => {
    const messageId = unique();
    await webhook(buildEmail({ messageId, text: "Please find my documents (forgot them)" }));
    const email = await emailByMessageId(messageId);
    const [upload] = await rows<{ id: string; expected_file_count: number }>(
      "SELECT id, expected_file_count FROM uploads WHERE inbound_email_id = $1",
      [email!.id],
    );
    expect(upload?.expected_file_count).toBe(0);
    const outbox = await outboxOf(upload!.id);
    expect(outbox).toHaveLength(1);
    expect(outbox[0]?.event_type).toBe("case.files_ready");
    expect(outbox[0]?.envelope.payload).toMatchObject({ verdicts: [], message_id: messageId });
  });

  it("scans the PDF inside a forwarded email and stores the original sender", async () => {
    const messageId = unique();
    const original = buildEmail({
      from: `Kasun <${tenant.emails.kasun}>`,
      parts: [{ filename: "degree.pdf", contentType: "application/pdf", data: fakePdf(6000) }],
    });
    await webhook(forwardOf(original, { from: "Lumio <hiring@lumio.example.test>", messageId }));
    const email = await emailByMessageId(messageId);
    expect(email).toMatchObject({ is_forward: true, forwarded_from: tenant.emails.kasun });
    const files = await filesOf(email!.id);
    expect(files.map((f) => [f.filename, f.source])).toEqual([
      ["degree.pdf", "forwarded_attachment"],
    ]);
    const outbox = await outboxOf(files[0]!.upload_id);
    expect(outbox.map((row) => row.event_type)).toEqual(["scan.requested"]);
  });

  it("sends a pasted phone photo to scan and ignores a 4 KB logo", async () => {
    const messageId = unique();
    await webhook(
      buildEmail({
        messageId,
        text: "photo of my passport below",
        parts: [
          {
            filename: "logo.png",
            contentType: "image/png",
            data: fakePng(120, 40, 4 * 1024),
            disposition: "inline",
            contentId: "logo",
          },
          {
            filename: "IMG_2041.png",
            contentType: "image/png",
            data: fakePng(3024, 4032, 80 * 1024),
            disposition: "inline",
            contentId: "photo",
          },
        ],
      }),
    );
    const email = await emailByMessageId(messageId);
    expect(email?.ignored_parts.map((part) => part.filename)).toEqual(["logo.png"]);
    const files = await filesOf(email!.id);
    expect(files.map((f) => [f.filename, f.source])).toEqual([["IMG_2041.png", "inline_image"]]);
  });

  it("records file-sharing links by host and never fetches them", async () => {
    // Spies keep the real behaviour (the S3 client still talks to SeaweedFS) and record targets.
    const spies = [
      vi.spyOn(http, "request"),
      vi.spyOn(https, "request"),
      vi.spyOn(globalThis, "fetch"),
    ];
    try {
      const messageId = unique();
      await webhook(
        buildEmail({
          messageId,
          text: "All files: https://drive.google.com/drive/folders/1AbCdEf?usp=sharing",
        }),
      );
      const email = await emailByMessageId(messageId);
      expect(email?.links_found).toEqual([{ host: "drive.google.com", kind: "google_drive" }]);
      const targets = spies.flatMap((spy) =>
        spy.mock.calls.map((call) => JSON.stringify(call[0] ?? "")),
      );
      expect(targets.filter((target) => target.includes("google"))).toEqual([]);
    } finally {
      for (const spy of spies) spy.mockRestore();
    }
  });

  it("holds a sender over the rate limit for triage without creating scan work", async () => {
    const intake = new IntakeService(api.db, new MemoryQuarantine(), new MemoryStore(), {
      tenantId: tenant.tenantId,
      limits: api.config.intake,
      senderRateLimit: 3,
      senderRateWindowSeconds: 60,
    });
    const sender = `flood.${crypto.randomUUID().slice(0, 8)}@example.test`;
    const ids = [unique(), unique(), unique(), unique()];
    for (const [index, messageId] of ids.entries()) {
      const email = await parseRawEmail(
        buildEmail({
          from: sender,
          messageId,
          parts: [
            { filename: "x.pdf", contentType: "application/pdf", data: fakePdf(1000 + index) },
          ],
        }),
      );
      await intake.ingestEmail(email);
    }
    const last = await emailByMessageId(ids[3]!);
    expect(last?.rate_limited).toBe(true);
    expect(
      await rows("SELECT 1 FROM uploads WHERE inbound_email_id = $1", [last!.id]),
    ).toHaveLength(0);
    expect((await emailByMessageId(ids[0]!))?.rate_limited).toBe(false);
  });
});

describe("one transaction for upload and outbox rows", () => {
  class FailingDatabase extends Database {
    override async transaction<T>(scope: Scope, work: (trx: Tx) => Promise<T>): Promise<T> {
      return super.transaction(scope, async (trx) => {
        const result = await work(trx);
        // Fail after the intake writes, just before the commit: nothing may remain. `now()` is
        // the transaction's start, so this finds only uploads written by this transaction.
        const written = await trx
          .selectFrom("uploads")
          .select("id")
          .where("created_at", "=", sql<Date>`now()`)
          .execute();
        if (scope.userId === undefined && written.length > 0) {
          throw new Error("simulated crash before commit");
        }
        return result;
      });
    }
  }

  it("commits upload rows and outbox rows together or not at all", async () => {
    const db = new FailingDatabase(api.db.pool);
    const intake = new IntakeService(db, new MemoryQuarantine(), new MemoryStore(), {
      tenantId: tenant.tenantId,
      limits: api.config.intake,
      senderRateLimit: 100,
      senderRateWindowSeconds: 60,
    });
    const messageId = unique();
    const email = await parseRawEmail(
      buildEmail({
        messageId,
        parts: [{ filename: "p.pdf", contentType: "application/pdf", data: fakePdf(7000) }],
      }),
    );
    await expect(intake.ingestEmail(email)).rejects.toThrow("simulated crash");
    expect(await emailByMessageId(messageId)).toBeUndefined();
    const orphans = await rows(
      "SELECT 1 FROM outbox WHERE tenant_id = $1 AND envelope -> 'payload' -> 'file' ->> 'filename' = 'p.pdf'",
      [tenant.tenantId],
    );
    expect(orphans).toHaveLength(0);
  });
});

describe("POST /intake/upload", () => {
  function form(
    fields: Record<string, string>,
    files: Array<{ name: string; type: string; data: Buffer }>,
  ) {
    const boundary = `----lanyard${crypto.randomUUID()}`;
    const chunks: Buffer[] = [];
    for (const [name, value] of Object.entries(fields)) {
      chunks.push(
        Buffer.from(
          `--${boundary}\r\nContent-Disposition: form-data; name="${name}"\r\n\r\n${value}\r\n`,
        ),
      );
    }
    for (const file of files) {
      chunks.push(
        Buffer.from(
          `--${boundary}\r\nContent-Disposition: form-data; name="files"; filename="${file.name}"\r\nContent-Type: ${file.type}\r\n\r\n`,
        ),
        file.data,
        Buffer.from("\r\n"),
      );
    }
    chunks.push(Buffer.from(`--${boundary}--\r\n`));
    return {
      payload: Buffer.concat(chunks),
      contentType: `multipart/form-data; boundary=${boundary}`,
    };
  }

  it("carries a named placement, and one Idempotency-Key gives one effect", async () => {
    const session = await login(api.app, tenant.emails.lumio);
    const body = form({ purpose: "case", placement_id: tenant.placements.kasunLumio }, [
      { name: "passport.pdf", type: "application/pdf", data: fakePdf(8000) },
    ]);
    const send = () =>
      api.app.inject({
        method: "POST",
        url: "/v1/intake/upload",
        headers: {
          cookie: session.cookie,
          "x-csrf-token": session.csrf,
          "idempotency-key": "upload-once-1",
          "content-type": body.contentType,
        },
        payload: body.payload,
      });
    const first = await send();
    const second = await send();
    expect(first.statusCode).toBe(202);
    expect(second.statusCode).toBe(202);
    expect(second.body).toBe(first.body);
    const { upload_id: uploadId } = first.json() as { upload_id: string };
    const uploads = await rows<{ placement_id: string; uploaded_by: string }>(
      "SELECT placement_id, uploaded_by FROM uploads WHERE tenant_id = $1 AND placement_id = $2",
      [tenant.tenantId, tenant.placements.kasunLumio],
    );
    expect(uploads).toEqual([
      { placement_id: tenant.placements.kasunLumio, uploaded_by: tenant.users.lumio },
    ]);
    expect((await outboxOf(uploadId)).map((row) => row.event_type)).toEqual(["scan.requested"]);
  });

  it("refuses another client's placement, and policies from a coordinator", async () => {
    const session = await login(api.app, tenant.emails.lumio);
    const send = (fields: Record<string, string>) => {
      const body = form(fields, [{ name: "x.pdf", type: "application/pdf", data: fakePdf(900) }]);
      return api.app.inject({
        method: "POST",
        url: "/v1/intake/upload",
        headers: {
          cookie: session.cookie,
          "x-csrf-token": session.csrf,
          "content-type": body.contentType,
        },
        payload: body.payload,
      });
    };
    expect(
      (await send({ purpose: "case", placement_id: tenant.placements.priyaNorthbank })).statusCode,
    ).toBe(404);
    expect((await send({ purpose: "policy", scope: "lumio" })).statusCode).toBe(403);
    expect((await send({ purpose: "case", scope: "lumio" })).statusCode).toBe(400);
  });

  it("lets the compliance lead upload a policy for a client", async () => {
    const session = await login(api.app, tenant.emails.lead);
    const body = form({ purpose: "policy", scope: "lumio" }, [
      { name: "lumio-policy.pdf", type: "application/pdf", data: fakePdf(9000) },
    ]);
    const response = await api.app.inject({
      method: "POST",
      url: "/v1/intake/upload",
      headers: {
        cookie: session.cookie,
        "x-csrf-token": session.csrf,
        "content-type": body.contentType,
      },
      payload: body.payload,
    });
    expect(response.statusCode).toBe(202);
    const { upload_id: uploadId } = response.json() as { upload_id: string };
    const [message] = await outboxOf(uploadId);
    expect(message?.envelope.payload).toMatchObject({ client_id: "lumio" });
  });
});
