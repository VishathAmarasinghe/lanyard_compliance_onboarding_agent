# The case workflow (SPEC-09): the files-ready intake consumer and one worker pool per lane, from
# one image (WORKFLOW_ROLE, WORKFLOW_LANE). Build from the repository root:
#   docker build -f services/workflow/Dockerfile -t lanyard/workflow .
# Non-root, read-only root filesystem. SPEC-25 pins base images by digest for production.

FROM python:3.12.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.10.4 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# uv needs every workspace member's pyproject.toml to read the lock file.
COPY pyproject.toml uv.lock ./
COPY packages/contracts/pyproject.toml packages/contracts/pyproject.toml
COPY packages/db/pyproject.toml packages/db/pyproject.toml
COPY packages/py-common/pyproject.toml packages/py-common/pyproject.toml
COPY services/ingestion/pyproject.toml services/ingestion/pyproject.toml
COPY services/scan/pyproject.toml services/scan/pyproject.toml
COPY services/workflow/pyproject.toml services/workflow/pyproject.toml
COPY tools/checks/pyproject.toml tools/checks/pyproject.toml
COPY tools/read_document/pyproject.toml tools/read_document/pyproject.toml
RUN uv sync --frozen --no-dev --package lanyard-workflow --no-install-workspace

COPY packages/contracts packages/contracts
COPY packages/py-common packages/py-common
COPY services/workflow/src services/workflow/src
COPY services/workflow/pyproject.toml services/workflow/pyproject.toml
RUN uv sync --frozen --no-dev --package lanyard-workflow --no-editable

FROM python:3.12.12-slim-bookworm
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin lanyard
COPY --from=build /app/.venv /app/.venv
# The model config, for the embedding-stamp check at start (SPEC-12 R12-3).
COPY config/models.yaml /app/config/models.yaml
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    LANYARD_MODELS_CONFIG=/app/config/models.yaml
USER 10001
HEALTHCHECK --interval=15s --timeout=5s --retries=4 CMD ["python", "-m", "lanyard_workflow.healthcheck"]
ENTRYPOINT ["lanyard-workflow"]
