# The ingestion worker (SPEC-12 R12-4). Build from the repository root:
#   docker build -f services/ingestion/Dockerfile -t lanyard/ingestion-worker .
# The only holder of the Qdrant write key. Runs on `core` (Postgres, RabbitMQ, Valkey, SeaweedFS,
# Qdrant) and `egress` (OpenAI and Anthropic), as a non-root user on a read-only root filesystem.
# Docling's layout and table models and the FastEmbed BM25 files are baked in at build time, so
# the worker never downloads a model at run time (HF_HUB_OFFLINE). PyTorch comes from the CPU-only
# index on Linux (pyproject.toml). SPEC-25 pins base images by digest for production.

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
RUN uv sync --frozen --no-dev --package lanyard-ingestion --no-install-workspace

# Models next: they change only when the dependency lock does.
ENV HF_HOME=/tmp/hf
RUN /app/.venv/bin/docling-tools models download layout tableformer -o /models/docling \
 && /app/.venv/bin/python -c "from fastembed import SparseTextEmbedding; \
SparseTextEmbedding('Qdrant/bm25', cache_dir='/models/fastembed')" \
 && chmod -R a+rX /models

COPY packages/contracts packages/contracts
COPY packages/py-common packages/py-common
COPY tools/search_policy tools/search_policy
COPY services/ingestion/src services/ingestion/src
COPY services/ingestion/pyproject.toml services/ingestion/pyproject.toml
RUN uv sync --frozen --no-dev --package lanyard-ingestion --no-editable

FROM python:3.12.12-slim-bookworm
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin lanyard
COPY --from=build /app/.venv /app/.venv
COPY --from=build /models /models
COPY config/models.yaml /app/config/models.yaml
# The prompt sources, and the bundled copy when CI wrote one (SPEC-22).
COPY prompts /app/prompts
# Libraries write caches under HOME; the root filesystem is read-only, /tmp is a tmpfs.
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp HF_HOME=/tmp/hf HF_HUB_OFFLINE=1 XDG_CACHE_HOME=/tmp/cache \
    OMP_NUM_THREADS=2 \
    LANYARD_MODELS_CONFIG=/app/config/models.yaml PROMPTS_DIR=/app/prompts \
    INGESTION_DOCLING_ARTIFACTS_PATH=/models/docling \
    INGESTION_FASTEMBED_CACHE_DIR=/models/fastembed SEARCH_FASTEMBED_CACHE_DIR=/models/fastembed
USER 10001
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=4 \
  CMD ["python", "-m", "lanyard_ingestion.healthcheck"]
ENTRYPOINT ["lanyard-ingestion"]
CMD ["serve"]
