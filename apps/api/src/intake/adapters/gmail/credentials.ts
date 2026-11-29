// Google credentials from the secret store, in Google's own JSON format. Since SPEC-28 the mailbox
// itself is connected from Settings → Email (mailbox/), so this is only the operator's Pub/Sub
// subscriber credential for pull mode (`GMAIL_PUBSUB_CREDENTIALS`):
// - `service_account`: a service account with the Pub/Sub Subscriber role (the usual choice);
// - `authorized_user`: an OAuth client and a refresh token, for a laptop.
import { JWT, UserRefreshClient, type AuthClient } from "google-auth-library";
import { z } from "zod";

import { resolveSecret } from "../../../secrets.js";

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
    subject: credential.subject,
  });
}
