"""The model layer (SPEC-10): every model call goes through roles, pinned snapshots, retry,
fallback, a shared rate limit and usage accounting; tests use the scripted fake model.

See `factory.ModelLayer` for the entry point and `config/models.yaml` for the settings.
"""

from py_common.llm.config import (
    ModelsConfig,
    Provider,
    Role,
    load_models_config,
    parse_models_config,
)
from py_common.llm.embeddings import EmbeddingsClient, EmbeddingStamp
from py_common.llm.errors import (
    EmbeddingModelMismatch,
    EmbeddingsUnavailable,
    LlmError,
    ModelConfigError,
    ModelRefused,
    ModelRequestInvalid,
    ModelUnavailable,
    RateLimitWaitExceeded,
    is_infrastructure_error,
)
from py_common.llm.factory import HttpClients, ModelLayer, ProviderKeys, open_model_layer
from py_common.llm.ledger import ModelCall, RunLedger, current_run, mark_degraded, model_run
from py_common.llm.limiter import patient, urgent_priority

__all__ = [
    "EmbeddingModelMismatch",
    "EmbeddingStamp",
    "EmbeddingsClient",
    "EmbeddingsUnavailable",
    "HttpClients",
    "LlmError",
    "ModelCall",
    "ModelConfigError",
    "ModelLayer",
    "ModelRefused",
    "ModelRequestInvalid",
    "ModelUnavailable",
    "ModelsConfig",
    "Provider",
    "ProviderKeys",
    "RateLimitWaitExceeded",
    "Role",
    "RunLedger",
    "current_run",
    "is_infrastructure_error",
    "load_models_config",
    "mark_degraded",
    "model_run",
    "open_model_layer",
    "parse_models_config",
    "patient",
    "urgent_priority",
]
