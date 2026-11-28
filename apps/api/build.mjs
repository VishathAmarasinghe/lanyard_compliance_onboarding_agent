// Bundles the API into dist/server.js for the container. Workspace packages (the generated
// contracts are TypeScript source) are compiled in; npm dependencies stay external and are
// installed in the image by `pnpm deploy`.
import { readFileSync } from "node:fs";

import { build } from "esbuild";

const pkg = JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8"));
const external = Object.keys(pkg.dependencies ?? {}).filter(
  (name) => !name.startsWith("@lanyard/"),
);

await build({
  entryPoints: ["src/server.ts"],
  outfile: "dist/server.js",
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node22",
  sourcemap: true,
  external: [...external, ...external.map((name) => `${name}/*`)],
  // Bundled CommonJS code (the OpenTelemetry SDK from ts-common) calls require() for externals
  // such as @opentelemetry/api; an ES module has no require, so give the bundle a real one.
  banner: {
    js: 'import { createRequire as __lanyardCreateRequire } from "node:module"; const require = __lanyardCreateRequire(import.meta.url);',
  },
  logLevel: "info",
});
