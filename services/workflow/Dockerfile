# The case workflow (SPEC-09, SPEC-14): the files-ready intake consumer and one worker pool per
# lane, with the agent in the Checking step, from one image (WORKFLOW_ROLE, WORKFLOW_LANE).
#   docker build -f services/workflow/Dockerfile -t lanyard/workflow .
# Build from the repository root. Non-root, read-only root filesystem. The FastEmbed BM25 files are
# baked in at build time, so query encoding never downloads anything at run time (HF_HUB_OFFLINE).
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
RUN uv sync --frozen --no-dev --package lanyard-workflow --no-install-workspace

# Models next: they change only when the dependency lock does.
ENV HF_HOME=/tmp/hf
RUN /app/.venv/bin/python -c "from fastembed import SparseTextEmbedding; \
SparseTextEmbedding('Qdrant/bm25', cache_dir='/models/fastembed')" \
 && chmod -R a+rX /models

COPY packages/contracts packages/contracts
COPY packages/db packages/db
COPY packages/py-common packages/py-common
COPY tools/agent_tools tools/agent_tools
COPY tools/checks tools/checks
COPY tools/read_document tools/read_document
COPY tools/registry tools/registry
COPY tools/resolvers tools/resolvers
COPY tools/search_policy tools/search_policy
COPY services/workflow/src services/workflow/src
COPY services/workflow/pyproject.toml services/workflow/pyproject.toml
RUN uv sync --frozen --no-dev --package lanyard-workflow --no-editable

FROM python:3.12.12-slim-bookworm
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin lanyard
COPY --from=build /app/.venv /app/.venv
COPY --from=build /models /models
# The model config (roles, snapshots, embedding stamp), the local prompt files (until Langfuse,
# SPEC-22) and the recognised-university list for check_university.
COPY config/models.yaml /app/config/models.yaml
COPY prompts/agent /app/prompts/agent
COPY prompts/draft /app/prompts/draft
COPY prompts/read /app/prompts/read
COPY data/reference/universities.yaml /app/data/reference/universities.yaml
COPY data/reference/holidays.yaml /app/data/reference/holidays.yaml
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp HF_HOME=/tmp/hf HF_HUB_OFFLINE=1 XDG_CACHE_HOME=/tmp/cache \
    LANYARD_MODELS_CONFIG=/app/config/models.yaml PROMPTS_DIR=/app/prompts \
    REFERENCE_DIR=/app/data/reference SEARCH_FASTEMBED_CACHE_DIR=/models/fastembed
USER 10001
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=4 \
  CMD ["python", "-m", "lanyard_workflow.healthcheck"]
ENTRYPOINT ["lanyard-workflow"]
