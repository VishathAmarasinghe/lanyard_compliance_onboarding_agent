# The model server (SPEC-13): the bge-reranker-v2-m3 cross-encoder (int8) on CPU. Build from the root:
#   docker build -f services/model-server/Dockerfile -t lanyard/model-server .
# On the internal `core` network only: it has no route to the internet, so the ONNX model is
# downloaded at build time and the server runs offline. Non-root, read-only root filesystem.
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
RUN uv sync --frozen --no-dev --package lanyard-model-server --no-install-workspace

# The model next: it changes only when the dependency lock or the model name does.
ARG MODEL_SERVER_MODEL=BAAI/bge-reranker-v2-m3-int8
ENV HF_HOME=/tmp/hf
RUN /app/.venv/bin/python -c "import sys; from fastembed.rerank.cross_encoder import \
TextCrossEncoder; TextCrossEncoder(sys.argv[1], cache_dir='/models/fastembed')" \
    "$MODEL_SERVER_MODEL" \
 && chmod -R a+rX /models

COPY packages/contracts packages/contracts
COPY packages/py-common packages/py-common
COPY services/model-server/src services/model-server/src
COPY services/model-server/pyproject.toml services/model-server/pyproject.toml
RUN uv sync --frozen --no-dev --package lanyard-model-server --no-editable

FROM python:3.12.12-slim-bookworm
ARG MODEL_SERVER_MODEL=BAAI/bge-reranker-v2-m3-int8
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin lanyard
COPY --from=build /app/.venv /app/.venv
COPY --from=build /models /models
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp HF_HOME=/tmp/hf HF_HUB_OFFLINE=1 XDG_CACHE_HOME=/tmp/cache \
    MODEL_SERVER_HOST=0.0.0.0 MODEL_SERVER_PORT=8080 \
    MODEL_SERVER_MODEL=$MODEL_SERVER_MODEL MODEL_SERVER_CACHE_DIR=/models/fastembed
USER 10001
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=120s --retries=4 \
  CMD ["python", "-m", "lanyard_model_server.healthcheck"]
ENTRYPOINT ["lanyard-model-server"]
