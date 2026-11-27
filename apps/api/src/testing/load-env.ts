// Integration tests read the same settings as `make` targets: .env, then .env.example for any
// setting .env does not have. `loadEnvFile` never overrides a variable that is already set.
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

for (const name of [".env", ".env.example"]) {
  const path = fileURLToPath(new URL(`../../../../${name}`, import.meta.url));
  if (existsSync(path)) process.loadEnvFile(path);
}
