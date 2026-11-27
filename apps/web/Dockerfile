# The Lanyard web app (SPEC-08 R08-3). Build from the repository root:
#   docker build -f apps/web/Dockerfile -t lanyard/web .
# Stateless: it holds no secrets beyond the user's session cookie, which it only forwards to the
# API. On the `edge` network only. Non-root, read-only root filesystem (with a tmpfs for the
# Next.js cache). SPEC-25 pins base images by digest for production.

FROM node:22.23.5-bookworm-slim AS build
# Next.js writes rewrites into the build, so the API's address inside the network is fixed here.
ARG API_INTERNAL_URL=http://api:4000
ENV PNPM_HOME=/pnpm CI=true NEXT_TELEMETRY_DISABLED=1 NEXT_OUTPUT=standalone \
    API_INTERNAL_URL=${API_INTERNAL_URL}
RUN corepack enable && corepack prepare pnpm@10.15.0 --activate
WORKDIR /repo

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY apps/web/package.json apps/web/package.json
COPY packages/ts-common/package.json packages/ts-common/package.json
RUN pnpm install --frozen-lockfile --filter @lanyard/web...

COPY packages/ts-common packages/ts-common
COPY apps/web apps/web
RUN pnpm --filter @lanyard/web build

FROM node:22.23.5-bookworm-slim
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
WORKDIR /app
COPY --from=build --chown=10001:10001 /repo/apps/web/.next/standalone ./
COPY --from=build --chown=10001:10001 /repo/apps/web/.next/static ./apps/web/.next/static
COPY --from=build --chown=10001:10001 /repo/apps/web/public ./apps/web/public
USER 10001
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=5s --retries=4 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/login').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
CMD ["node", "apps/web/server.js"]
