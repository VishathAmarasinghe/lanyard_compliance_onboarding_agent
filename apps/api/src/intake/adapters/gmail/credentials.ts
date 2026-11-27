// Google credentials for the API (SPEC-06 R06-9, step 7). The API reads mail with the
// `gmail.readonly` scope only; sending is the action runner's job, with its own credential.
//
// The secret is Google's own JSON credential format:
// - `authorized_user` (a free Gmail account): an OAuth client and a stored refresh token. If the
//   OAuth consent screen is in "Testing", Google expires the refresh token after 7 days.
// - `service_account` (a Google Workspace mailbox): domain-wide delegation, impersonating the
//   mailbox named by `subject` (or GMAIL_MAILBOX).
import { JWT, UserRefreshClient, type AuthClient } from "google-auth-library";
import { z } from "zod";

import { resolveSecret } from "../../../secrets.js";

export const GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly";
export const PUBSUB = "https://www.googleapis.com/auth/pubsub";

const CredentialSchema = z.discriminatedUnion("type", [
  z.object({
    type: z.literal("authorized_user"),
    client_id: z.string().min(1),
    client_secret: z.string().min(1),
    refresh_token: z.string().min(1),
  }),
  z.object({
    type: z.literal("service_account"),
    client_email: z.email(),
    private_key: z.string().min(1),
    subject: z.email().optional(),
  }),
]);

export async function googleClient(options: {
  reference: string;
  secretsDir: string;
  scopes: string[];
  /** The mailbox to act as, for service accounts with delegation. */
  subject?: string;
}): Promise<AuthClient> {
  const raw = await resolveSecret(options.reference, options.secretsDir);
  const credential = CredentialSchema.parse(JSON.parse(raw));
  if (credential.type === "authorized_user") {
    return new UserRefreshClient({
      clientId: credential.client_id,
      clientSecret: credential.client_secret,
      refreshToken: credential.refresh_token,
    });
  }
  return new JWT({
    email: credential.client_email,
    key: credential.private_key,
    scopes: options.scopes,
    subject: credential.subject ?? options.subject,
  });
}
