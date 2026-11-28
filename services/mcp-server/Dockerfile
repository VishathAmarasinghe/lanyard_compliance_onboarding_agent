# The read-only Lanyard MCP server (SPEC-19 R19-5): case status, cases needing review and policy
# lookup over streamable HTTP, scoped to one client per bearer token. Build from the root:
#   docker build -f services/mcp-server/Dockerfile -t lanyard/mcp-server .
# On `core` for Postgres (the read-only lanyard_mcp role) and RabbitMQ (policy lookup), and on
# `edge` so Caddy can route assistants to it. Non-root, read-only root filesystem.
# SPEC-25 pins base images by digest for production.

FROM python:3.12.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.10.4 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# uv needs every workspace member's pyproject.toml to read the lock file.
COPY pyproject.toml uv.lock ./
COPY packages/contracts/pyproject.toml packages/contracts/pyproject.toml
COPY packages/db/pyproject.toml packages/db/pyproject.toml
COPY packages/py-common/pyproject.toml packages/py-common/pyproject.toml
COPY services/fake-orbit-mcp/pyproject.toml services/fake-orbit-mcp/pyproject.toml
COPY services/ingestion/pyproject.toml services/ingestion/pyproject.toml
COPY services/mcp-server/pyproject.toml services/mcp-server/pyproject.toml
COPY services/model-server/pyproject.toml services/model-server/pyproject.toml
COPY services/scan/pyproject.toml services/scan/pyproject.toml
COPY services/workflow/pyproject.toml services/workflow/pyproject.toml
COPY tools/agent_tools/pyproject.toml tools/agent_tools/pyproject.toml
COPY tools/checks/pyproject.toml tools/checks/pyproject.toml
COPY tools/read_document/pyproject.toml tools/read_document/pyproject.toml
COPY tools/registry/pyproject.toml tools/registry/pyproject.toml
COPY tools/resolvers/pyproject.toml tools/resolvers/pyproject.toml
COPY tools/search_policy/pyproject.toml tools/search_policy/pyproject.toml
RUN uv sync --frozen --no-dev --package lanyard-mcp-server --no-install-workspace

COPY packages/contracts packages/contracts
COPY packages/py-common packages/py-common
COPY services/mcp-server/src services/mcp-server/src
COPY services/mcp-server/pyproject.toml services/mcp-server/pyproject.toml
RUN uv sync --frozen --no-dev --package lanyard-mcp-server --no-editable

FROM python:3.12.12-slim-bookworm
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin lanyard
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp \
    MCP_SERVER_HOST=0.0.0.0 MCP_SERVER_PORT=8095
USER 10001
EXPOSE 8095
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=4 \
  CMD ["python", "-m", "lanyard_mcp_server.healthcheck"]
ENTRYPOINT ["lanyard-mcp-server"]
