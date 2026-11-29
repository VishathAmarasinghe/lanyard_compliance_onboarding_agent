// The mailbox's refresh token, sealed before it is stored (SPEC-28, ADR-0045, PRD R7).
//
// AES-256-GCM with a 32-byte key from the secret store (`MAILBOX_TOKEN_KEY`). The sealed form is
// `v1.<base64url(iv ‖ ciphertext ‖ tag)>`, the same layout Python's `AESGCM` reads, so the action
// runner opens what the API sealed. The tenant and the connection's ID are the additional data:
// a token copied to another row or tenant does not open.
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";

const VERSION = "v1";
const IV_BYTES = 12;
const TAG_BYTES = 16;

export interface SealContext {
  tenantId: string;
  connectionId: string;
}

export class TokenKeyError extends Error {
  override readonly name = "TokenKeyError";
}

export class SealedTokenError extends Error {
  override readonly name = "SealedTokenError";
}

/** The additional data both languages bind into the seal. */
export function sealContext({ tenantId, connectionId }: SealContext): Buffer {
  return Buffer.from(`lanyard.mailbox.${VERSION}|${tenantId}|${connectionId}`, "utf8");
}

export class TokenSealer {
  readonly #key: Buffer;

  private constructor(key: Buffer) {
    this.#key = key;
  }

  /** The key as stored in the secret store: 32 bytes, base64 or base64url. */
  static fromSecret(secret: string): TokenSealer {
    const text = secret.trim();
    if (!/^[A-Za-z0-9+/_-]+={0,2}$/.test(text)) {
      throw new TokenKeyError("the mailbox token key is not base64");
    }
    const key = Buffer.from(text.replaceAll("-", "+").replaceAll("_", "/"), "base64");
    if (key.length !== 32) {
      throw new TokenKeyError("the mailbox token key must be 32 bytes (openssl rand -base64 32)");
    }
    return new TokenSealer(key);
  }

  seal(plaintext: string, context: SealContext): string {
    const iv = randomBytes(IV_BYTES);
    const cipher = createCipheriv("aes-256-gcm", this.#key, iv, { authTagLength: TAG_BYTES });
    cipher.setAAD(sealContext(context));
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
      decipher.setAAD(sealContext(context));
      decipher.setAuthTag(tag);
      return Buffer.concat([decipher.update(body), decipher.final()]).toString("utf8");
    } catch {
      // Wrong key, wrong row or tenant, or a changed byte: never say which.
      throw new SealedTokenError("the sealed token does not open with this key and row");
    }
  }
}
