// Object storage for the API: it writes raw files to the quarantine bucket and never reads them
// (architecture section 7). Its S3 identity can write quarantine and read clean, nothing else.
import { PutObjectCommand, S3Client } from "@aws-sdk/client-s3";

import type { Config } from "../config.js";

export interface QuarantineWriter {
  /** Store a file under `key` in quarantine; overwriting the same key is harmless. */
  putQuarantine(key: string, data: Uint8Array, contentType: string): Promise<void>;
}

export class S3ObjectStore implements QuarantineWriter {
  readonly #client: S3Client;
  readonly #quarantine: string;

  constructor(config: Config["s3"]) {
    this.#quarantine = config.quarantineBucket;
    this.#client = new S3Client({
      endpoint: config.endpoint,
      region: config.region,
      forcePathStyle: true,
      credentials: { accessKeyId: config.accessKeyId, secretAccessKey: config.secretAccessKey },
      // SeaweedFS speaks the classic S3 API; send checksums only where the API requires them.
      requestChecksumCalculation: "WHEN_REQUIRED",
      responseChecksumValidation: "WHEN_REQUIRED",
      maxAttempts: 3,
    });
  }

  async putQuarantine(key: string, data: Uint8Array, contentType: string): Promise<void> {
    await this.#client.send(
      new PutObjectCommand({
        Bucket: this.#quarantine,
        Key: key,
        Body: data,
        ContentType: contentType,
        ContentLength: data.byteLength,
      }),
    );
  }

  close(): void {
    this.#client.destroy();
  }
}

/** Keeps files in memory: unit tests and local tools. */
export class MemoryQuarantine implements QuarantineWriter {
  readonly objects = new Map<string, { data: Uint8Array; contentType: string }>();

  async putQuarantine(key: string, data: Uint8Array, contentType: string): Promise<void> {
    this.objects.set(key, { data, contentType });
  }
}
