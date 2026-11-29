// The API process: connect the stores, build the app, listen, and shut down cleanly on SIGTERM.
import { initTelemetry, shutdownTelemetry } from "@lanyard/ts-common/telemetry";

import { buildApp, type AppDependencies } from "./app.js";
import { ConfigError, loadConfig, type Config } from "./config.js";
import { Database, poolConfig } from "./db/database.js";
import { GooglePubSubApi } from "./intake/adapters/gmail/client.js";
import { googleClient, PUBSUB } from "./intake/adapters/gmail/credentials.js";
import { GooglePushVerifier } from "./intake/adapters/gmail/push.js";
import { GmailRuntime } from "./intake/adapters/gmail/runtime.js";
import { ValkeyStore } from "./kv/store.js";
import { mask } from "./logging/mask.js";
import { TokenSealer } from "./mailbox/crypto.js";
import { GoogleMailboxOAuth } from "./mailbox/google.js";
import type { MailboxGoogle } from "./mailbox/service.js";
import { resolveSecret } from "./secrets.js";
import { S3ObjectStore } from "./storage/object-store.js";
import { CaseChangeHub, PostgresCaseListener } from "./stream/notifications.js";

/** Sign-in with Google for Settings → Email (SPEC-28); null when no OAuth client is set. */
async function mailboxGoogle(config: Config): Promise<MailboxGoogle | null> {
  const settings = config.mailbox;
  if (!settings.oauthClientId) return null;
  const [clientSecret, tokenKey] = await Promise.all([
    resolveSecret(settings.oauthClientSecretRef, config.secretsDir),
    resolveSecret(settings.tokenKeyRef, config.secretsDir),
  ]);
  // .env.example's key is public: the VM reads that file first, so a production settings file
  // without its own LANYARD_SECRET_MAILBOX_TOKEN_KEY would otherwise seal tokens with it.
  if (
    config.environment === "production" &&
    Buffer.from(tokenKey.trim(), "base64").toString("latin1").startsWith("local-dummy")
  ) {
    throw new ConfigError("MAILBOX_TOKEN_KEY is the dummy key from .env.example");
  }
  return {
    oauth: new GoogleMailboxOAuth({
      clientId: settings.oauthClientId,
      clientSecret,
      redirectUri: settings.oauthRedirectUri,
    }),
    sealer: TokenSealer.fromSecret(tokenKey),
  };
}

async function main(): Promise<void> {
  const config = loadConfig();
  // Spans to the collector over OTLP/HTTP, masked first (SPEC-21).
  initTelemetry({
    serviceName: "api",
    mask,
    endpoint: config.telemetry.otlpEndpoint,
    environment: config.environment,
    release: config.telemetry.release,
  });
  const db = Database.connect(config.postgres);
  const kv = ValkeyStore.connect(config.valkey);
  const quarantine = new S3ObjectStore(config.s3);
  const hub = new CaseChangeHub();

  const deps: AppDependencies = {
    config,
    db,
    kv,
    quarantine,
    caseChanges: hub,
    mailbox: { google: await mailboxGoogle(config) },
  };
  if (config.email.mode === "push") {
    deps.pushVerifier = new GooglePushVerifier(
      config.email.pushAudience,
      config.email.pushServiceAccount,
    );
  }
  const { app, gmailSync } = await buildApp(deps);
  const listener = new PostgresCaseListener(
    poolConfig(config.postgres, "lanyard-api"),
    hub,
    app.log,
  );

  let gmail: GmailRuntime | null = null;
  if (gmailSync) {
    const pubsub =
      config.email.mode === "pull"
        ? new GooglePubSubApi(
            await googleClient({
              reference: config.email.pubsubCredentials,
              secretsDir: config.secretsDir,
              scopes: [PUBSUB],
            }),
          )
        : null;
    gmail = new GmailRuntime({
      sync: gmailSync,
      pubsub,
      topic: config.email.pubsubTopic,
      subscription: config.email.pubsubSubscription,
      pullIntervalSeconds: config.email.pullIntervalSeconds,
      watchRenewHours: config.email.watchRenewHours,
      log: app.log,
    });
  }

  let stopping = false;
  const shutdown = async (signal: string) => {
    if (stopping) return;
    stopping = true;
    app.log.info({ signal }, "shutting down");
    const timer = setTimeout(() => process.exit(1), 15_000).unref();
    try {
      await gmail?.stop();
      await app.close();
      await listener.stop();
      await Promise.allSettled([db.close(), kv.close(), shutdownTelemetry()]);
      quarantine.close();
    } finally {
      clearTimeout(timer);
      process.exit(0);
    }
  };
  process.on("SIGTERM", () => void shutdown("SIGTERM"));
  process.on("SIGINT", () => void shutdown("SIGINT"));

  await listener.start();
  await app.listen({ host: config.host, port: config.port });
  gmail?.start();
  app.log.info({ mode: config.email.mode, tenant: config.tenantId }, "lanyard api ready");
}

main().catch((error: unknown) => {
  // Configuration errors name the variables, never their values.
  console.error(error instanceof Error ? error.message : error);
  process.exit(1);
});
