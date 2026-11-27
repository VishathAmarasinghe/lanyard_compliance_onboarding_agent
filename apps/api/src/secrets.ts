// Credentials by reference (architecture section 20): settings hold `secret://<name>`, never the
// secret. A reference resolves to a file in SECRETS_DIR (Docker secrets: /run/secrets/<name>),
// or, for local runs, to the environment variable LANYARD_SECRET_<NAME>.
import { readFile } from "node:fs/promises";
import { join } from "node:path";

const REFERENCE = /^secret:\/\/([a-z0-9][a-z0-9_-]{0,62})$/;

export class SecretNotFoundError extends Error {
  override readonly name = "SecretNotFoundError";
}

export async function resolveSecret(
  reference: string,
  secretsDir: string,
  env: NodeJS.ProcessEnv = process.env,
): Promise<string> {
  const match = REFERENCE.exec(reference);
  if (!match?.[1]) throw new SecretNotFoundError("a secret reference looks like secret://<name>");
  const name = match[1];
  const fromEnv = env[`LANYARD_SECRET_${name.toUpperCase().replaceAll("-", "_")}`];
  if (fromEnv) return fromEnv;
  try {
    return (await readFile(join(secretsDir, name), "utf8")).trim();
  } catch {
    throw new SecretNotFoundError(`secret ${name} is not in the secret store`);
  }
}
