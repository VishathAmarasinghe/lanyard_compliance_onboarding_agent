# The outbox relay (SPEC-04 R04-3). Build from the repository root:
#   docker build -f packages/py-common/Dockerfile -t lanyard/outbox-relay .
# Installs only py-common and the contracts from the locked workspace, without dev tools, and
# runs as a non-root user. SPEC-25 pins base images by digest for production.

FROM python:3.12.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.10.4 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first, so they stay cached while the source changes. uv needs every workspace
# member's pyproject.toml to read the lock file, even the ones it does not install.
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
RUN uv sync --frozen --no-dev --package lanyard-py-common --no-install-workspace

COPY packages/contracts packages/contracts
COPY packages/py-common packages/py-common
RUN uv sync --frozen --no-dev --package lanyard-py-common --no-editable

FROM python:3.12.12-slim-bookworm
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin lanyard
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001
HEALTHCHECK --interval=15s --timeout=5s --retries=4 CMD ["python", "-m", "py_common.outbox.healthcheck"]
ENTRYPOINT ["lanyard-relay"]
