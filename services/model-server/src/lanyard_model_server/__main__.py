"""`lanyard-model-server`: load the reranker, then serve it with uvicorn."""

from __future__ import annotations

import uvicorn
from py_common.log import configure_logging
from py_common.settings import ServiceSettings

from lanyard_model_server.app import build_app
from lanyard_model_server.scorer import FastEmbedScorer
from lanyard_model_server.settings import ModelServerSettings


def main() -> None:
    settings = ModelServerSettings()
    service = ServiceSettings(service_name="model-server")
    configure_logging(service.service_name, service.log_level)

    def load() -> FastEmbedScorer:
        return FastEmbedScorer(
            settings.model,
            cache_dir=settings.cache_dir,
            threads=settings.threads,
            batch_size=settings.max_batch_pairs,
        )

    uvicorn.run(
        build_app(settings, load),
        host=settings.host,
        port=settings.port,
        log_config=None,  # our JSON logging, masked
        access_log=False,  # bodies are never logged; status lines add nothing useful here
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
