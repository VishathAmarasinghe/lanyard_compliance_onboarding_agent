// API settings from the environment, validated once at start-up. Every setting has a safe local
// default in .env.example (RULES rule 7); secrets are never logged.
import { z } from "zod";

const bool = z
  .enum(["true", "false", "1", "0", "yes", "no"])
  .transform((value) => value === "true" || value === "1" || value === "yes");

const int = (min: number, max: number) => z.coerce.number().int().min(min).max(max);

const tenant = z.string().regex(/^[a-z][a-z0-9_-]{0,62}$/);

const EnvSchema = z.object({
  LANYARD_ENVIRONMENT: z.enum(["local", "test", "production"]).default("local"),
  LANYARD_LOG_LEVEL: z
    .string()
    .default("INFO")
    .transform((level) => level.toLowerCase())
    .pipe(z.enum(["debug", "info", "warning", "warn", "error"]))
    .transform((level) => (level === "warning" ? "warn" : level)),
  LANYARD_TENANTS: z.string().default("talentbridge"),
  API_TENANT_ID: tenant.optional(),

  API_HOST: z.string().default("0.0.0.0"),
  API_PORT: int(1, 65535).default(4000),
  API_TRUST_PROXY: bool.default(false),
  API_PUBLIC_URL: z.url().default("http://localhost:4000"),
  // Telemetry (SPEC-21): the collector's OTLP/HTTP address (empty: record, export nothing), and
  // the case page's trace link, with {trace_id} where the trace goes (empty: no link).
  OTEL_EXPORTER_OTLP_ENDPOINT: z.union([z.url(), z.literal("")]).default(""),
  TRACE_URL_TEMPLATE: z
    .string()
    .default("")
    .refine((v) => v === "" || (v.includes("{trace_id}") && /^https?:\/\//.test(v)), {
      message: "must be an http(s) URL containing {trace_id}",
    }),
  LANYARD_RELEASE: z.string().optional(),

  POSTGRES_HOST: z.string().default("127.0.0.1"),
  POSTGRES_PORT: int(1, 65535).optional(),
  POSTGRES_HOST_PORT: int(1, 65535).default(5433),
  POSTGRES_DB: z.string().default("lanyard"),
  POSTGRES_API_USER: z.string().default("lanyard_api"),
  POSTGRES_API_PASSWORD: z.string().min(1),
  POSTGRES_POOL_SIZE: int(1, 100).default(10),

  VALKEY_HOST: z.string().default("127.0.0.1"),
  VALKEY_PORT: int(1, 65535).optional(),
  VALKEY_HOST_PORT: int(1, 65535).default(6379),
  VALKEY_API_PASSWORD: z.string().min(1),

  S3_ENDPOINT: z.string().default("http://127.0.0.1:8333"),
  S3_REGION: z.string().default("us-east-1"),
  S3_BUCKET_QUARANTINE: z.string().default("quarantine"),
  S3_BUCKET_CLEAN: z.string().default("clean"),
  S3_API_ACCESS_KEY: z.string().min(1),
  S3_API_SECRET_KEY: z.string().min(1),
  /** The storage address a browser reaches, for signed document links (SPEC-17 R17-1). */
  S3_PUBLIC_ENDPOINT: z.string().optional(),
  DOCUMENT_URL_TTL_SECONDS: int(30, 3600).default(300),

  RABBITMQ_HOST: z.string().default("127.0.0.1"),
  RABBITMQ_PORT: int(1, 65535).optional(),
  RABBITMQ_HOST_PORT: int(1, 65535).default(5672),
  RABBITMQ_VHOST: z.string().default("lanyard"),
  /** Request and reply to workers (ADR-0040); unset turns the admin search and discovery off. */
  RABBITMQ_API_PASSWORD: z.string().optional(),
  API_RPC_TIMEOUT_MS: int(1000, 60_000).default(10_000),

  SIGNOFF_LINK_SECRET: z.string().default("secret://signoff-link"),

  SESSION_TTL_HOURS: int(1, 24 * 30).default(12),
  COOKIE_SECURE: bool.default(true),
  LOGIN_MAX_FAILURES: int(1, 100).default(5),
  LOGIN_IP_MAX_FAILURES: int(1, 10_000).default(30),
  LOGIN_WINDOW_SECONDS: int(10, 86_400).default(900),
  IDEMPOTENCY_TTL_HOURS: int(1, 168).default(24),

  INTAKE_MAX_FILE_BYTES: int(1, 1 << 30).default(20 * 1024 * 1024),
  INTAKE_MAX_EMAIL_BYTES: int(1, 1 << 30).default(25 * 1024 * 1024),
  INTAKE_MAX_FILES: int(1, 500).default(20),
  INTAKE_INLINE_IMAGE_MIN_BYTES: int(0, 1 << 30).default(30 * 1024),
  INTAKE_INLINE_IMAGE_MIN_SHORT_SIDE_PX: int(0, 100_000).default(400),
  INTAKE_SENDER_RATE_LIMIT: int(1, 100_000).default(30),
  INTAKE_SENDER_RATE_WINDOW_SECONDS: int(10, 86_400).default(3600),
  WEBHOOK_MAX_BODY_BYTES: int(1024, 1 << 30).default(100 * 1024 * 1024),
  WEBHOOK_REPLAY_WINDOW_SECONDS: int(10, 7 * 86_400).default(300),

  EMAIL_MODE: z.enum(["test", "pull", "push"]).default("test"),
  WEBHOOK_HMAC_SECRET: z.string().min(16).optional(),
  GMAIL_MAILBOX: z.email().default("compliance@example.test"),
  GMAIL_PUBSUB_TOPIC: z.string().default(""),
  GMAIL_PUBSUB_SUBSCRIPTION: z.string().default(""),
  GMAIL_PUSH_AUDIENCE: z.string().default(""),
  GMAIL_PUSH_SERVICE_ACCOUNT: z.string().default(""),
  GMAIL_PUBSUB_CREDENTIALS: z.string().default("secret://gmail-pubsub"),
  GMAIL_PULL_INTERVAL_SECONDS: int(1, 3600).default(10),
  GMAIL_WATCH_RENEW_HOURS: int(1, 24 * 6).default(24),
  GMAIL_REPLAY_WINDOW_SECONDS: int(60, 7 * 86_400).default(86_400),
  SECRETS_DIR: z.string().default("/run/secrets"),

  // Connecting the mailbox from Settings → Email (SPEC-28, ADR-0045): Lanyard's own OAuth client
  // (a "Web application" client in the operator's Google Cloud project). Empty client ID: the
  // page says sign-in with Google is not set up. The secret and the token key are references.
  GOOGLE_OAUTH_CLIENT_ID: z.string().default(""),
  GOOGLE_OAUTH_CLIENT_SECRET: z.string().default("secret://google-oauth-client"),
  GOOGLE_OAUTH_REDIRECT_URI: z.union([z.url(), z.literal("")]).default(""),
  MAILBOX_TOKEN_KEY: z.string().default("secret://mailbox-token-key"),
  MAILBOX_OAUTH_STATE_TTL_SECONDS: int(60, 3600).default(600),
  // Open MCP (SPEC-32, ADR-0050): the key that seals what an admin pastes for a connection (the
  // workflow opens it), where an MCP server's OAuth sends the admin back (the web origin, which
  // proxies /v1), Lanyard's own MCP server address for the setup snippet, and how long the API
  // waits for discovery or a sign-in step.
  MCP_TOKEN_KEY: z.string().default("secret://mcp-token-key"),
  MCP_OAUTH_REDIRECT_URI: z.url().default("http://localhost:3000/v1/admin/mcp/oauth/callback"),
  MCP_SERVER_PUBLIC_URL: z.url().default("http://localhost:8095/mcp"),
  MCP_RPC_TIMEOUT_MS: int(5_000, 120_000).default(45_000),
  // The live activity board (SPEC-29): how long a finished card stays, and when a running one
  // shows as stalled. The scheduler reads ACTIVITY_RETENTION_HOURS too.
  ACTIVITY_RETENTION_HOURS: int(1, 168).default(3),
  ACTIVITY_STALL_MINUTES: int(1, 1440).default(15),
  // The agent's run trail (SPEC-33): whether staff see its thoughts and notes. Display only;
  // the trail is always saved in full. Checked here, on the server.
  AGENT_SHOW_THOUGHTS: bool.default(true),
});

export type Env = z.infer<typeof EnvSchema>;

export interface IntakeLimits {
  maxFileBytes: number;
  maxEmailBytes: number;
  maxFiles: number;
  inlineImageMinBytes: number;
  inlineImageMinShortSidePx: number;
}

export interface Config {
  environment: Env["LANYARD_ENVIRONMENT"];
  logLevel: string;
  tenantId: string;
  host: string;
  port: number;
  trustProxy: boolean;
  publicUrl: string;
  telemetry: { otlpEndpoint: string; traceUrlTemplate: string; release: string | undefined };
  postgres: {
    host: string;
    port: number;
    database: string;
    user: string;
    password: string;
    poolSize: number;
  };
  valkey: { host: string; port: number; username: string; password: string };
  s3: {
    endpoint: string;
    region: string;
    quarantineBucket: string;
    cleanBucket: string;
    accessKeyId: string;
    secretAccessKey: string;
    publicEndpoint: string;
    documentUrlTtlSeconds: number;
  };
  rabbitmq: {
    host: string;
    port: number;
    vhost: string;
    username: string;
    password: string | undefined;
    rpcTimeoutMs: number;
  };
  signoff: { secretRef: string };
  auth: {
    sessionTtlHours: number;
    cookieSecure: boolean;
    loginMaxFailures: number;
    loginIpMaxFailures: number;
    loginWindowSeconds: number;
  };
  idempotencyTtlSeconds: number;
  intake: IntakeLimits & {
    senderRateLimit: number;
    senderRateWindowSeconds: number;
    webhookMaxBodyBytes: number;
    replayWindowSeconds: number;
  };
  email: {
    mode: Env["EMAIL_MODE"];
    hmacSecret: string | undefined;
    mailbox: string;
    pubsubTopic: string;
    pubsubSubscription: string;
    pushAudience: string;
    pushServiceAccount: string;
    pubsubCredentials: string;
    pullIntervalSeconds: number;
    watchRenewHours: number;
    replayWindowSeconds: number;
  };
  mailbox: {
    oauthClientId: string;
    oauthClientSecretRef: string;
    oauthRedirectUri: string;
    tokenKeyRef: string;
    stateTtlSeconds: number;
  };
  mcp: {
    tokenKeyRef: string;
    oauthRedirectUri: string;
    serverUrl: string;
    rpcTimeoutMs: number;
  };
  activity: { retentionHours: number; stallMinutes: number };
  agentRuns: { showThoughts: boolean };
  secretsDir: string;
}

export class ConfigError extends Error {
  override readonly name = "ConfigError";
}

/** Read and validate the settings; throws `ConfigError` naming every invalid variable. */
export function loadConfig(source: NodeJS.ProcessEnv = process.env): Config {
  const parsed = EnvSchema.safeParse(source);
  if (!parsed.success) {
    const problems = parsed.error.issues.map(
      (issue) => `${issue.path.join(".")}: ${issue.message}`,
    );
    throw new ConfigError(`invalid API settings:\n  ${problems.join("\n  ")}`);
  }
  const env = parsed.data;
  const tenantId = env.API_TENANT_ID ?? env.LANYARD_TENANTS.split(",")[0]?.trim() ?? "";
  if (!tenant.safeParse(tenantId).success) {
    throw new ConfigError("API_TENANT_ID (or the first LANYARD_TENANTS entry) is not a tenant ID");
  }
  if (env.EMAIL_MODE === "test" && !env.WEBHOOK_HMAC_SECRET) {
    throw new ConfigError("EMAIL_MODE=test needs WEBHOOK_HMAC_SECRET (16 characters or more)");
  }
  if (env.EMAIL_MODE === "push" && (!env.GMAIL_PUSH_AUDIENCE || !env.GMAIL_PUSH_SERVICE_ACCOUNT)) {
    throw new ConfigError(
      "EMAIL_MODE=push needs GMAIL_PUSH_AUDIENCE and GMAIL_PUSH_SERVICE_ACCOUNT",
    );
  }
  if (env.EMAIL_MODE === "pull" && !env.GMAIL_PUBSUB_SUBSCRIPTION) {
    throw new ConfigError("EMAIL_MODE=pull needs GMAIL_PUBSUB_SUBSCRIPTION");
  }
  if (env.GOOGLE_OAUTH_CLIENT_ID && !env.GOOGLE_OAUTH_REDIRECT_URI) {
    throw new ConfigError("GOOGLE_OAUTH_CLIENT_ID needs GOOGLE_OAUTH_REDIRECT_URI");
  }
  if (env.EMAIL_MODE !== "test" && !env.GOOGLE_OAUTH_CLIENT_ID) {
    throw new ConfigError(
      `EMAIL_MODE=${env.EMAIL_MODE} reads the mailbox an admin connects, so it needs ` +
        "GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_REDIRECT_URI",
    );
  }
  return {
    environment: env.LANYARD_ENVIRONMENT,
    logLevel: env.LANYARD_LOG_LEVEL,
    tenantId,
    host: env.API_HOST,
    port: env.API_PORT,
    trustProxy: env.API_TRUST_PROXY,
    publicUrl: env.API_PUBLIC_URL,
    telemetry: {
      otlpEndpoint: env.OTEL_EXPORTER_OTLP_ENDPOINT,
      traceUrlTemplate: env.TRACE_URL_TEMPLATE,
      release: env.LANYARD_RELEASE,
    },
    postgres: {
      host: env.POSTGRES_HOST,
      port: env.POSTGRES_PORT ?? env.POSTGRES_HOST_PORT,
      database: env.POSTGRES_DB,
      user: env.POSTGRES_API_USER,
      password: env.POSTGRES_API_PASSWORD,
      poolSize: env.POSTGRES_POOL_SIZE,
    },
    valkey: {
      host: env.VALKEY_HOST,
      port: env.VALKEY_PORT ?? env.VALKEY_HOST_PORT,
      username: "lanyard_api",
      password: env.VALKEY_API_PASSWORD,
    },
    s3: {
      endpoint: env.S3_ENDPOINT,
      region: env.S3_REGION,
      quarantineBucket: env.S3_BUCKET_QUARANTINE,
      cleanBucket: env.S3_BUCKET_CLEAN,
      accessKeyId: env.S3_API_ACCESS_KEY,
      secretAccessKey: env.S3_API_SECRET_KEY,
      publicEndpoint: env.S3_PUBLIC_ENDPOINT || env.S3_ENDPOINT,
      documentUrlTtlSeconds: env.DOCUMENT_URL_TTL_SECONDS,
    },
    rabbitmq: {
      host: env.RABBITMQ_HOST,
      port: env.RABBITMQ_PORT ?? env.RABBITMQ_HOST_PORT,
      vhost: env.RABBITMQ_VHOST,
      username: "lanyard_api",
      password: env.RABBITMQ_API_PASSWORD || undefined,
      rpcTimeoutMs: env.API_RPC_TIMEOUT_MS,
    },
    signoff: { secretRef: env.SIGNOFF_LINK_SECRET },
    auth: {
      sessionTtlHours: env.SESSION_TTL_HOURS,
      cookieSecure: env.COOKIE_SECURE,
      loginMaxFailures: env.LOGIN_MAX_FAILURES,
      loginIpMaxFailures: env.LOGIN_IP_MAX_FAILURES,
      loginWindowSeconds: env.LOGIN_WINDOW_SECONDS,
    },
    idempotencyTtlSeconds: env.IDEMPOTENCY_TTL_HOURS * 3600,
    intake: {
      maxFileBytes: env.INTAKE_MAX_FILE_BYTES,
      maxEmailBytes: env.INTAKE_MAX_EMAIL_BYTES,
      maxFiles: env.INTAKE_MAX_FILES,
      inlineImageMinBytes: env.INTAKE_INLINE_IMAGE_MIN_BYTES,
      inlineImageMinShortSidePx: env.INTAKE_INLINE_IMAGE_MIN_SHORT_SIDE_PX,
      senderRateLimit: env.INTAKE_SENDER_RATE_LIMIT,
      senderRateWindowSeconds: env.INTAKE_SENDER_RATE_WINDOW_SECONDS,
      webhookMaxBodyBytes: env.WEBHOOK_MAX_BODY_BYTES,
      replayWindowSeconds: env.WEBHOOK_REPLAY_WINDOW_SECONDS,
    },
    email: {
      mode: env.EMAIL_MODE,
      hmacSecret: env.WEBHOOK_HMAC_SECRET,
      mailbox: env.GMAIL_MAILBOX.toLowerCase(),
      pubsubTopic: env.GMAIL_PUBSUB_TOPIC,
      pubsubSubscription: env.GMAIL_PUBSUB_SUBSCRIPTION,
      pushAudience: env.GMAIL_PUSH_AUDIENCE,
      pushServiceAccount: env.GMAIL_PUSH_SERVICE_ACCOUNT.toLowerCase(),
      pubsubCredentials: env.GMAIL_PUBSUB_CREDENTIALS,
      pullIntervalSeconds: env.GMAIL_PULL_INTERVAL_SECONDS,
      watchRenewHours: env.GMAIL_WATCH_RENEW_HOURS,
      replayWindowSeconds: env.GMAIL_REPLAY_WINDOW_SECONDS,
    },
    mailbox: {
      oauthClientId: env.GOOGLE_OAUTH_CLIENT_ID,
      oauthClientSecretRef: env.GOOGLE_OAUTH_CLIENT_SECRET,
      oauthRedirectUri: env.GOOGLE_OAUTH_REDIRECT_URI,
      tokenKeyRef: env.MAILBOX_TOKEN_KEY,
      stateTtlSeconds: env.MAILBOX_OAUTH_STATE_TTL_SECONDS,
    },
    mcp: {
      tokenKeyRef: env.MCP_TOKEN_KEY,
      oauthRedirectUri: env.MCP_OAUTH_REDIRECT_URI,
      serverUrl: env.MCP_SERVER_PUBLIC_URL,
      rpcTimeoutMs: env.MCP_RPC_TIMEOUT_MS,
    },
    activity: {
      retentionHours: env.ACTIVITY_RETENTION_HOURS,
      stallMinutes: env.ACTIVITY_STALL_MINUTES,
    },
    agentRuns: { showThoughts: env.AGENT_SHOW_THOUGHTS },
    secretsDir: env.SECRETS_DIR,
  };
}
