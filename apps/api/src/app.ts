// The Fastify application (SPEC-05): Zod validation on every request and response, OpenAPI at
// /v1/docs, problem+json errors, sessions with CSRF and roles, and the /v1 routes.
//
// `buildApp` takes its dependencies, so tests build the same app against a real database and an
// in-memory store, and the server entry point (server.ts) wires the real ones.
import cookie from "@fastify/cookie";
import swagger from "@fastify/swagger";
import swaggerUi from "@fastify/swagger-ui";
import Fastify, { type FastifyBaseLogger, type FastifyInstance } from "fastify";
import type { AuthClient } from "google-auth-library";
import {
  jsonSchemaTransform,
  serializerCompiler,
  validatorCompiler,
  type ZodTypeProvider,
} from "fastify-type-provider-zod";

import { adminRoutes } from "./admin/routes.js";
import { authPlugin } from "./auth/plugin.js";
import { authRoutes } from "./auth/routes.js";
import { AuthService } from "./auth/service.js";
import { batchRoutes } from "./batches/routes.js";
import { activityRoutes } from "./activity/routes.js";
import { agentRunRoutes } from "./agent-runs/routes.js";
import { caseChatRoutes } from "./case-chat/routes.js";
import { caseRoutes } from "./cases/routes.js";
import type { Config } from "./config.js";
import type { Database } from "./db/database.js";
import { healthRoutes, type ReadinessCheck } from "./health/routes.js";
import { idempotencyPlugin } from "./http/idempotency.js";
import { registerProblemHandlers } from "./http/problem.js";
import { tracingPlugin } from "./http/tracing.js";
import { reviewRoutes } from "./review/routes.js";
import { uuidv7 } from "./ids.js";
import { GoogleGmailApi, type GmailApi } from "./intake/adapters/gmail/client.js";
import type { PushVerifier } from "./intake/adapters/gmail/push.js";
import { DatabaseCursorStore, GmailSync } from "./intake/adapters/gmail/sync.js";
import { intakeRoutes } from "./intake/routes.js";
import { IntakeService } from "./intake/service.js";
import type { KeyValueStore } from "./kv/store.js";
import { loggerOptions } from "./logging/logger.js";
import { mailboxRoutes } from "./mailbox/routes.js";
import { peopleRoutes } from "./people/routes.js";
import { MailboxService, type MailboxGoogle } from "./mailbox/service.js";
import { AmqpRpcClient, type RpcClient } from "./rpc/client.js";
import { resolveSecret } from "./secrets.js";
import { signoffRoutes } from "./signoff/routes.js";
import type { QuarantineWriter } from "./storage/object-store.js";
import { S3CleanUrlSigner, type CleanUrlSigner } from "./storage/signer.js";
import type { CaseChangeSource } from "./stream/notifications.js";
import { streamRoutes } from "./stream/routes.js";

export interface AppDependencies {
  config: Config;
  db: Database;
  kv: KeyValueStore;
  quarantine: QuarantineWriter;
  caseChanges: CaseChangeSource;
  /**
   * Pull and push modes: replaces the Gmail sync built from the connected mailbox (tests pass a
   * fake). Without it, one is built whenever EMAIL_MODE is not `test`.
   */
  gmailSync?: (context: {
    intake: IntakeService;
    log: FastifyBaseLogger;
    mailboxes: MailboxService;
  }) => GmailSync;
  /**
   * Google's OAuth client and the token key for Settings → Email (SPEC-28); null or absent when
   * sign-in with Google is not set up. `gmailFor` builds the Gmail client (tests pass a fake).
   */
  mailbox?: { google: MailboxGoogle | null; gmailFor?: (auth: AuthClient) => GmailApi };
  /** Push mode: verifies Pub/Sub's OIDC token on the webhook. */
  pushVerifier?: PushVerifier;
  readiness?: Record<string, ReadinessCheck>;
  logger?: boolean;
  /** Signs short-lived links to clean files (SPEC-17); built from the settings by default. */
  signer?: CleanUrlSigner;
  /** Request and reply to workers (ADR-0040); built from the settings by default. */
  rpc?: RpcClient;
  /** The sign-off link secret (SPEC-18); resolved from its reference by default. */
  signoffSecret?: () => Promise<string>;
}

export interface App {
  app: FastifyInstance;
  auth: AuthService;
  intake: IntakeService;
  gmailSync: GmailSync | null;
  mailbox: MailboxService;
  rpc: RpcClient;
}

const DOCS_PREFIX = "/v1/docs";

export async function buildApp(deps: AppDependencies): Promise<App> {
  const { config } = deps;
  const app = Fastify({
    logger: deps.logger === false ? false : loggerOptions(config.logLevel),
    trustProxy: config.trustProxy,
    genReqId: () => uuidv7(),
    requestIdHeader: false,
    bodyLimit: 1024 * 1024,
    // Bound slow clients; the email webhook carries large bodies, so be generous with time.
    requestTimeout: 120_000,
    return503OnClosing: true,
  }).withTypeProvider<ZodTypeProvider>();

  // Before any route: every handler runs inside its request's span (SPEC-21).
  await app.register(tracingPlugin);
  app.setValidatorCompiler(validatorCompiler);
  app.setSerializerCompiler(serializerCompiler);
  registerProblemHandlers(app);

  app.addHook("onSend", async (request, reply, payload) => {
    reply.header("x-content-type-options", "nosniff");
    reply.header("referrer-policy", "no-referrer");
    reply.header("x-request-id", request.id);
    if (!request.url.startsWith(DOCS_PREFIX)) {
      reply.header("content-security-policy", "default-src 'none'; frame-ancestors 'none'");
      reply.header("x-frame-options", "DENY");
      if (!reply.hasHeader("cache-control")) reply.header("cache-control", "no-store");
    }
    return payload;
  });

  await app.register(swagger, {
    openapi: {
      openapi: "3.1.0",
      info: {
        title: "Lanyard API",
        description:
          "The edge of Lanyard: email intake, uploads, login, cases, review, approvals, " +
          "client sign-off, roster batches and admin.",
        version: "0.1.0",
      },
      components: {
        securitySchemes: {
          session: { type: "apiKey", in: "cookie", name: "lanyard_session" },
          csrf: { type: "apiKey", in: "header", name: "x-csrf-token" },
        },
      },
    },
    transform: jsonSchemaTransform,
  });
  await app.register(swaggerUi, { routePrefix: DOCS_PREFIX });

  await app.register(cookie);
  const auth = new AuthService(deps.db, deps.kv, config);
  await app.register(authPlugin, { auth });
  await app.register(idempotencyPlugin, {
    store: deps.kv,
    ttlSeconds: config.idempotencyTtlSeconds,
  });

  const intake = new IntakeService(deps.db, deps.quarantine, deps.kv, {
    tenantId: config.tenantId,
    limits: config.intake,
    senderRateLimit: config.intake.senderRateLimit,
    senderRateWindowSeconds: config.intake.senderRateWindowSeconds,
  });

  const cursors = new DatabaseCursorStore(deps.db, config.tenantId);
  const mailbox = new MailboxService(
    deps.db,
    deps.kv,
    cursors,
    deps.mailbox?.google ?? null,
    deps.mailbox?.gmailFor ?? ((auth) => new GoogleGmailApi(auth)),
    {
      tenantId: config.tenantId,
      intakeMode: config.email.mode,
      topic: config.email.mode === "test" ? "" : config.email.pubsubTopic,
      stateTtlSeconds: config.mailbox.stateTtlSeconds,
    },
    app.log,
  );
  const gmailSync =
    deps.gmailSync?.({ intake, log: app.log, mailboxes: mailbox }) ??
    (config.email.mode === "test"
      ? null
      : new GmailSync(
          mailbox,
          intake,
          cursors,
          deps.kv,
          { replayWindowSeconds: config.email.replayWindowSeconds },
          app.log,
        ));
  const push =
    config.email.mode === "push" && deps.pushVerifier && gmailSync
      ? { verifier: deps.pushVerifier, sync: gmailSync }
      : undefined;

  await app.register(healthRoutes, {
    checks: deps.readiness ?? {
      postgres: () => deps.db.ping(),
      valkey: () => deps.kv.ping(),
    },
  });

  const signer = deps.signer ?? new S3CleanUrlSigner(config.s3);
  const rpc = deps.rpc ?? new AmqpRpcClient(config.rabbitmq);
  app.addHook("onClose", async () => rpc.close());
  let secret: Promise<string> | null = null;
  const signoffSecret =
    deps.signoffSecret ??
    (() => {
      secret ??= resolveSecret(config.signoff.secretRef, config.secretsDir).catch(
        (error: unknown) => {
          secret = null;
          throw error;
        },
      );
      return secret;
    });

  await app.register(
    async (v1) => {
      const cookies = { secure: config.auth.cookieSecure };
      await v1.register(authRoutes, { auth, cookies });
      await v1.register(caseRoutes, {
        db: deps.db,
        signer,
        traceUrlTemplate: config.telemetry.traceUrlTemplate,
      });
      await v1.register(reviewRoutes, { db: deps.db });
      await v1.register(caseChatRoutes, { db: deps.db });
      await v1.register(batchRoutes, { db: deps.db });
      await v1.register(peopleRoutes, {
        db: deps.db,
        rpc,
        intake,
        maxFileBytes: config.intake.maxFileBytes,
      });
      await v1.register(adminRoutes, {
        db: deps.db,
        rpc,
        signer,
        mcp: {
          ...deps.config.mcp,
          secretsDir: deps.config.secretsDir,
          production: deps.config.environment === "production",
        },
      });
      await v1.register(mailboxRoutes, { mailbox });
      await v1.register(signoffRoutes, {
        db: deps.db,
        tenantId: config.tenantId,
        secret: signoffSecret,
      });
      await v1.register(streamRoutes, { source: deps.caseChanges, auth });
      await v1.register(activityRoutes, {
        db: deps.db,
        settings: config.activity,
        traceUrlTemplate: config.telemetry.traceUrlTemplate,
      });
      await v1.register(agentRunRoutes, {
        db: deps.db,
        showThoughts: config.agentRuns.showThoughts,
        traceUrlTemplate: config.telemetry.traceUrlTemplate,
      });
      await v1.register(intakeRoutes, {
        db: deps.db,
        intake,
        mode: config.email.mode,
        hmacSecret: config.email.hmacSecret,
        replayWindowSeconds: config.intake.replayWindowSeconds,
        webhookMaxBodyBytes: config.intake.webhookMaxBodyBytes,
        maxFileBytes: config.intake.maxFileBytes,
        maxFiles: config.intake.maxFiles,
        mailbox: config.email.mailbox,
        push,
      });
    },
    { prefix: "/v1" },
  );

  return { app, auth, intake, gmailSync, mailbox, rpc };
}
