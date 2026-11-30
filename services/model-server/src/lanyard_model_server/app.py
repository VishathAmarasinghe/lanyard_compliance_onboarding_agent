"""The HTTP surface: one scoring endpoint and two health checks (Starlette, served by uvicorn).

    POST /v1/rerank    score documents against a query
    GET  /health/live  the process is up
    GET  /health/ready the model is loaded and the batcher is running

Requests are validated before anything is scored: a missing field, an empty query, too many
documents or an over-long text is a 422 with the reason, never a partial answer. Request bodies
are policy text and queries built from requirements; they are never logged.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from lanyard_model_server.batcher import MicroBatcher, Overloaded
from lanyard_model_server.cache import ScoreCache
from lanyard_model_server.scorer import Scorer
from lanyard_model_server.settings import ModelServerSettings

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 4 * 1024 * 1024


class RerankRequest(BaseModel):
    """Body of `POST /v1/rerank`. The model server's own wire shape (internal HTTP only)."""

    model_config = ConfigDict(extra="forbid")

    query: Annotated[str, StringConstraints(min_length=1)]
    documents: list[Annotated[str, StringConstraints(min_length=1)]] = Field(min_length=1)


class RerankResponse(BaseModel):
    model: str
    scores: list[float]


def _problem(status: int, title: str, detail: str | None = None) -> JSONResponse:
    body = {"title": title, "status": status}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status, media_type="application/problem+json")


def build_app(settings: ModelServerSettings, load_scorer: Callable[[], Scorer]) -> Starlette:
    """The app. `load_scorer` runs once at start-up (the model load), so tests pass a fake."""

    state: dict[str, object] = {}
    cache = ScoreCache(settings.score_cache_size)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        scorer = load_scorer()
        batcher = MicroBatcher(
            scorer,
            max_pairs=settings.max_batch_pairs,
            max_wait_s=settings.batch_wait_ms / 1000,
            max_queue=settings.max_queue,
        )
        await batcher.start()
        state["scorer"], state["batcher"] = scorer, batcher
        log.info("model server ready", extra={"model": scorer.model_name})
        try:
            yield
        finally:
            await batcher.stop()
            state.clear()

    async def live(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def ready(request: Request) -> JSONResponse:
        scorer = state.get("scorer")
        if scorer is None:
            return JSONResponse({"status": "starting"}, status_code=503)
        return JSONResponse({"status": "ready", "model": getattr(scorer, "model_name", "")})

    async def rerank(request: Request) -> JSONResponse:
        batcher = state.get("batcher")
        scorer = state.get("scorer")
        if not isinstance(batcher, MicroBatcher) or scorer is None:
            return _problem(503, "Model not loaded")
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return _problem(413, "Request too large")
        try:
            payload = RerankRequest.model_validate_json(body)
        except ValidationError as error:
            first = error.errors(include_url=False, include_input=False)[0]
            where = ".".join(str(p) for p in first["loc"]) or "body"
            return _problem(422, "Invalid rerank request", f"{where}: {first['msg']}")
        if len(payload.documents) > settings.max_documents:
            return _problem(
                422, "Too many documents", f"at most {settings.max_documents} per request"
            )
        if len(payload.query) > settings.max_query_chars:
            return _problem(422, "Query too long", f"at most {settings.max_query_chars} chars")
        if any(len(d) > settings.max_document_chars for d in payload.documents):
            return _problem(
                422, "Document too long", f"at most {settings.max_document_chars} chars each"
            )
        pairs = [(payload.query, d) for d in payload.documents]
        cached = cache.get_many(pairs)
        missing = [pair for pair, score in zip(pairs, cached, strict=True) if score is None]
        try:
            fresh = await batcher.score(missing) if missing else []
        except Overloaded:
            return _problem(503, "Busy", "too many pairs waiting; retry shortly")
        except Exception:
            log.exception("rerank failed")
            return _problem(500, "Scoring failed")
        cache.put_many(missing, fresh)
        computed = iter(fresh)
        scores = [score if score is not None else next(computed) for score in cached]
        response = RerankResponse(model=getattr(scorer, "model_name", ""), scores=scores)
        return JSONResponse(response.model_dump())

    return Starlette(
        routes=[
            Route("/v1/rerank", rerank, methods=["POST"]),
            Route("/health/live", live, methods=["GET"]),
            Route("/health/ready", ready, methods=["GET"]),
        ],
        lifespan=lifespan,
    )
