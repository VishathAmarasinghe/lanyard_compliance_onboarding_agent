// Pub/Sub push requests (EMAIL_MODE=push, SPEC-06 R06-9 step 3).
//
// Each push carries a Google-signed OIDC token in `Authorization: Bearer`. It is verified for
// signature, issuer, audience (the webhook URL), expiry, and the push service account's verified
// email; this replaces the HMAC check. A missing or bad token gets 401 and creates nothing.
import { OAuth2Client, type LoginTicket } from "google-auth-library";
import { z } from "zod";

import { HttpProblem } from "../../../http/problem.js";

const ISSUERS = ["https://accounts.google.com", "accounts.google.com"];

/** Pub/Sub's push body (`PubsubMessage` inside a wrapper); Google's format, not a Lanyard one. */
export const PushBodySchema = z.object({
  message: z.object({
    data: z.base64().default(""),
    messageId: z.string().min(1).max(200).optional(),
    message_id: z.string().min(1).max(200).optional(),
    publishTime: z.iso.datetime({ offset: true }).optional(),
    publish_time: z.iso.datetime({ offset: true }).optional(),
  }),
  subscription: z.string().max(500).optional(),
});

/** What Gmail puts in the Pub/Sub message data. */
export const GmailNotificationSchema = z.object({
  emailAddress: z.email(),
  historyId: z
    .union([z.string().regex(/^\d{1,30}$/), z.number().int().nonnegative()])
    .transform(String),
});

export type GmailNotification = z.infer<typeof GmailNotificationSchema>;

export interface Notification {
  pubsubMessageId: string;
  publishTime: Date;
  gmail: GmailNotification;
}

export function decodeNotification(
  messageId: string,
  publishTime: string,
  data: string,
): Notification {
  const gmail = GmailNotificationSchema.parse(
    JSON.parse(Buffer.from(data, "base64").toString("utf8")),
  );
  return { pubsubMessageId: messageId, publishTime: new Date(publishTime), gmail };
}

export function notificationFromPush(body: unknown): Notification {
  const parsed = PushBodySchema.safeParse(body);
  if (!parsed.success) throw new HttpProblem(400, "This is not a Pub/Sub push message.");
  const message = parsed.data.message;
  const id = message.messageId ?? message.message_id;
  const publishTime = message.publishTime ?? message.publish_time;
  if (!id || !publishTime)
    throw new HttpProblem(400, "The push message has no ID or publish time.");
  try {
    return decodeNotification(id, publishTime, message.data);
  } catch {
    throw new HttpProblem(400, "The push message does not hold a Gmail notification.");
  }
}

export interface PushVerifier {
  /** Throws 401 unless the bearer token is a valid push token for this endpoint. */
  verify(authorization: string | undefined): Promise<void>;
}

type TicketSource = (token: string) => Promise<LoginTicket>;

export class GooglePushVerifier implements PushVerifier {
  readonly #tickets: TicketSource;

  constructor(
    private readonly audience: string,
    private readonly serviceAccount: string,
    tickets?: TicketSource,
  ) {
    const client = new OAuth2Client();
    this.#tickets =
      tickets ?? ((token) => client.verifyIdToken({ idToken: token, audience: this.audience }));
  }

  async verify(authorization: string | undefined): Promise<void> {
    const token = /^Bearer\s+([A-Za-z0-9._-]+)$/.exec(authorization ?? "")?.[1];
    if (!token) throw new HttpProblem(401, "The push request has no bearer token.");
    let payload: ReturnType<LoginTicket["getPayload"]>;
    try {
      payload = (await this.#tickets(token)).getPayload();
    } catch {
      throw new HttpProblem(401, "The push token is not valid.");
    }
    const audience = Array.isArray(payload?.aud) ? payload?.aud : [payload?.aud];
    if (
      !payload ||
      !ISSUERS.includes(payload.iss) ||
      !audience.includes(this.audience) ||
      payload.email_verified !== true ||
      payload.email?.toLowerCase() !== this.serviceAccount
    ) {
      throw new HttpProblem(401, "The push token was not issued for this endpoint.");
    }
  }
}
