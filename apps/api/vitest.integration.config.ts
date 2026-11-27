// Route tests against a real Postgres, Valkey and SeaweedFS: the local stack (`make up`,
// `make migrate`). Each run creates its own tenant and removes it afterwards.
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["src/**/*.int.test.ts"],
    environment: "node",
    testTimeout: 30_000,
    hookTimeout: 60_000,
    fileParallelism: false,
    setupFiles: ["src/testing/load-env.ts"],
  },
});
