// The web app talks only to the API (architecture section 18). The browser calls same-origin
// `/v1/*`, which Next.js forwards to the API, so the session cookie stays first-party. In
// production Caddy routes `/v1` to the API before it reaches the web app.
import { fileURLToPath } from "node:url";

import type { NextConfig } from "next";

// Read at build time: Next.js writes rewrites into the build output (the image passes it as a
// build argument). The server-side session check reads API_INTERNAL_URL at run time.
const apiUrl = process.env.API_INTERNAL_URL ?? "http://localhost:4000";

const nextConfig: NextConfig = {
  // The container image runs the standalone server; local `next start` uses the normal output.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  // Trace files from the monorepo root, so the standalone server includes workspace packages.
  outputFileTracingRoot: fileURLToPath(new URL("../..", import.meta.url)),
  poweredByHeader: false,
  reactStrictMode: true,
  // The shared contracts are TypeScript source in the workspace, written for Node's resolver
  // (`./generated/zod.js` names `zod.ts`). Turbopack has no extension alias, so this app builds
  // with webpack, which maps `.js` imports to their `.ts` sources.
  transpilePackages: ["@lanyard/ts-common"],
  webpack(config: { resolve: { extensionAlias?: Record<string, string[]> } }) {
    config.resolve.extensionAlias = { ".js": [".ts", ".tsx", ".js"], ".mjs": [".mts", ".mjs"] };
    return config;
  },
  async rewrites() {
    return { beforeFiles: [{ source: "/v1/:path*", destination: `${apiUrl}/v1/:path*` }] };
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default nextConfig;
