# The Lanyard API (SPEC-05 R05-5). Build from the repository root:
#   docker build -f apps/api/Dockerfile -t lanyard/api .
# Runs as a non-root user on a read-only root filesystem; it holds no case logic and never opens
# file contents. SPEC-25 pins base images by digest for production.

FROM node:22.23.5-bookworm-slim AS build
ENV PNPM_HOME=/pnpm CI=true
RUN corepack enable && corepack prepare pnpm@10.15.0 --activate
WORKDIR /repo

# Manifests first, so dependencies stay cached while the source changes.
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY apps/api/package.json apps/api/package.json
COPY packages/ts-common/package.json packages/ts-common/package.json
RUN pnpm install --frozen-lockfile --filter @lanyard/api...

COPY packages/ts-common packages/ts-common
COPY apps/api apps/api
RUN pnpm --filter @lanyard/api build \
 && pnpm --filter @lanyard/api deploy --prod --legacy /out \
 && cp -r apps/api/dist /out/dist

FROM node:22.23.5-bookworm-slim
ENV NODE_ENV=production
WORKDIR /app
COPY --from=build --chown=10001:10001 /out/node_modules ./node_modules
COPY --from=build --chown=10001:10001 /out/package.json ./package.json
COPY --from=build --chown=10001:10001 /out/dist ./dist
USER 10001
EXPOSE 4000
HEALTHCHECK --interval=15s --timeout=5s --retries=4 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:'+(process.env.API_PORT||4000)+'/healthz').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
CMD ["node", "--enable-source-maps", "dist/server.js"]
