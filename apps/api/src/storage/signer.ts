// Short-lived signed links to clean files (architecture section 18, SPEC-17 R17-1).
//
// The browser loads a document straight from storage with a presigned GET, valid for a few
// minutes; storage itself refuses the link once it expires. The API's S3 identity may read the
// clean bucket and nothing else there, and only signs links for documents the caller can see.
// Signing is local (no request to storage), with the address a browser reaches.
import { GetObjectCommand, S3Client } from "@aws-sdk/client-s3";
import { getSignedUrl } from "@aws-sdk/s3-request-presigner";

import type { Config } from "../config.js";

export interface SignedLink {
  url: string;
  expiresAt: Date;
}

export interface CleanUrlSigner {
  /** A GET link to `key` in the clean bucket, valid for the configured minutes. */
  sign(key: string, filename: string | null): Promise<SignedLink>;
}

function contentDisposition(filename: string | null): string {
  if (!filename) return "inline";
  // RFC 6266: an ASCII fallback, and the UTF-8 name percent-encoded.
  const ascii = filename.replace(/[^\x20-\x7e]|["\\]/g, "_");
  return `inline; filename="${ascii}"; filename*=UTF-8''${encodeURIComponent(filename)}`;
}

export class S3CleanUrlSigner implements CleanUrlSigner {
  readonly #client: S3Client;
  readonly #bucket: string;
  readonly #ttl: number;

  constructor(config: Config["s3"]) {
    this.#bucket = config.cleanBucket;
    this.#ttl = config.documentUrlTtlSeconds;
    this.#client = new S3Client({
      endpoint: config.publicEndpoint,
      region: config.region,
      forcePathStyle: true,
      credentials: { accessKeyId: config.accessKeyId, secretAccessKey: config.secretAccessKey },
    });
  }

  async sign(key: string, filename: string | null): Promise<SignedLink> {
    const command = new GetObjectCommand({
      Bucket: this.#bucket,
      Key: key,
      ResponseContentDisposition: contentDisposition(filename),
      ResponseCacheControl: "private, no-store",
    });
    const url = await getSignedUrl(this.#client, command, { expiresIn: this.#ttl });
    return { url, expiresAt: new Date(Date.now() + this.#ttl * 1000) };
  }

  close(): void {
    this.#client.destroy();
  }
}
