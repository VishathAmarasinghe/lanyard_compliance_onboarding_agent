// Secrets sealed before they are stored: the mailbox's refresh token (SPEC-28, ADR-0045, PRD R7)
// and an MCP connection's pasted token, key or headers (SPEC-32, ADR-0050).
//
// AES-256-GCM with a 32-byte key from the secret store (`MAILBOX_TOKEN_KEY`, `MCP_TOKEN_KEY`). The
// sealed form is `v1.<base64url(iv ‖ ciphertext ‖ tag)>`, the same layout Python's `AESGCM` reads,
// so the workflow opens what the API sealed. The namespace, the tenant, the connection's ID and,
// for MCP, the purpose are the additional data: a secret copied to another row, tenant or
// purpose does not open.
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";

const VERSION = "v1";
const IV_BYTES = 12;
const TAG_BYTES = 16;

export interface SealContext {
  tenantId: string;
  connectionId: string;
  /** MCP only: what the secret is for (`secret`), bound like the row. */
  purpose?: string;
}

export class TokenKeyError extends Error {
  override readonly name = "TokenKeyError";
}

export class SealedTokenError extends Error {
  override readonly name = "SealedTokenError";
}

/** The additional data both languages bind into the seal. */
export function sealContext(
  { tenantId, connectionId, purpose }: SealContext,
  namespace = "mailbox",
): Buffer {
  const suffix = purpose ? `|${purpose}` : "";
  return Buffer.from(
    `lanyard.${namespace}.${VERSION}|${tenantId}|${connectionId}${suffix}`,
    "utf8",
  );
}

export class TokenSealer {
  readonly #key: Buffer;
  readonly #namespace: string;

  private constructor(key: Buffer, namespace: string) {
    this.#key = key;
    this.#namespace = namespace;
  }

  /** The key as stored in the secret store: 32 bytes, base64 or base64url. `namespace` is
   * `mailbox` (SPEC-28) or `mcp` (SPEC-32). */
  static fromSecret(secret: string, namespace = "mailbox"): TokenSealer {
    const text = secret.trim();
    if (!/^[A-Za-z0-9+/_-]+={0,2}$/.test(text)) {
      throw new TokenKeyError("the token key is not base64");
    }
    const key = Buffer.from(text.replaceAll("-", "+").replaceAll("_", "/"), "base64");
    if (key.length !== 32) {
      throw new TokenKeyError("the token key must be 32 bytes (openssl rand -base64 32)");
    }
    return new TokenSealer(key, namespace);
  }

  seal(plaintext: string, context: SealContext): string {
    const iv = randomBytes(IV_BYTES);
    const cipher = createCipheriv("aes-256-gcm", this.#key, iv, { authTagLength: TAG_BYTES });
    cipher.setAAD(sealContext(context, this.#namespace));
    const body = Buffer.concat([cipher.update(plaintext, "utf8"), cipher.final()]);
    return `${VERSION}.${Buffer.concat([iv, body, cipher.getAuthTag()]).toString("base64url")}`;
  }

  open(sealed: string, context: SealContext): string {
    const [version, payload, ...rest] = sealed.split(".");
    if (version !== VERSION || !payload || rest.length > 0) {
      throw new SealedTokenError("not a sealed mailbox token");
    }
    const bytes = Buffer.from(payload, "base64url");
    if (bytes.length <= IV_BYTES + TAG_BYTES) throw new SealedTokenError("sealed token too short");
    const iv = bytes.subarray(0, IV_BYTES);
    const tag = bytes.subarray(bytes.length - TAG_BYTES);
    const body = bytes.subarray(IV_BYTES, bytes.length - TAG_BYTES);
    try {
      const decipher = createDecipheriv("aes-256-gcm", this.#key, iv, {
        authTagLength: TAG_BYTES,
      });
      decipher.setAAD(sealContext(context, this.#namespace));
      decipher.setAuthTag(tag);
      return Buffer.concat([decipher.update(body), decipher.final()]).toString("utf8");
    } catch {
      // Wrong key, wrong row or tenant, or a changed byte: never say which.
      throw new SealedTokenError("the sealed token does not open with this key and row");
    }
  }
}
