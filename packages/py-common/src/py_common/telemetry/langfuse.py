"""Agent steps and review scores in Langfuse (SPEC-21 commit 3, R21-4).

**Spans.** The Langfuse client is registered on this process's tracer provider with an exporter
that sends nothing. Its LangChain callback handler turns every agent step, model call and tool
call into an OpenTelemetry span on that provider, so the steps join the case's trace, and the
process's own exporter sends them, masked, to the collector, which forwards them to Langfuse
over OTLP/HTTP. Nothing goes from a worker straight to Langfuse, so the collector's redaction
always runs (architecture section 23: no personal data leaves the app VM unmasked).

**Scores.** Coordinator corrections and review decisions are posted as scores on the agent
run's observation (the `invoke_agent` span) through Langfuse's API, with masked comments.

Without `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` everything here is a no-op.
"""

from __future__ import annotations

import contextlib
import logging
import os
from typing import Any

from opentelemetry.sdk.trace import TracerProvider

from py_common.masking import mask, mask_value
from py_common.telemetry.masking import NullSpanExporter

log = logging.getLogger(__name__)


class _State:
    client: Any = None


_state = _State()


def langfuse_configured() -> bool:
    return bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))


def _mask(*, data: Any, **_: Any) -> Any:
    return mask_value(data)


def configure_langfuse(provider: TracerProvider, *, environment: str | None = None) -> Any:
    """Register the Langfuse client on `provider`; None when Langfuse is not configured."""
    if _state.client is not None or not langfuse_configured():
        return _state.client
    from langfuse import Langfuse

    _state.client = Langfuse(
        tracer_provider=provider,
        span_exporter=NullSpanExporter(),
        mask=_mask,
        environment=environment,
        # Model calls are generations whatever the scope; keep Langfuse's own filter permissive
        # (it decides nothing here, since the exporter it feeds is the null one).
        should_export_span=lambda span: True,
    )
    log.info("langfuse client registered", extra={"environment": environment})
    return _state.client


def langfuse_client() -> Any:
    return _state.client


def standalone_client() -> Any:
    """A Langfuse client for its API only (prompts, labels, scores), with tracing off: for the
    prompt scripts and the watchdog, and for a worker whose telemetry is not started."""
    from langfuse import Langfuse

    return Langfuse(tracing_enabled=False)


def langfuse_callback() -> Any:
    """A LangChain callback handler for one agent run, or None without Langfuse."""
    if _state.client is None:
        return None
    from langfuse.langchain import CallbackHandler

    return CallbackHandler(public_key=os.environ.get("LANGFUSE_PUBLIC_KEY"))


def trace_metadata(
    *, case_id: str, client_id: str, tags: list[str] | None = None
) -> dict[str, Any]:
    """Run-config metadata the callback handler turns into trace attributes."""
    return {
        "langfuse_session_id": case_id,
        "langfuse_tags": [f"client:{client_id}", *(tags or [])],
    }


def send_score(
    *,
    name: str,
    value: float | str,
    trace_id: str | None,
    observation_id: str | None = None,
    comment: str | None = None,
    data_type: str | None = None,
    metadata: dict[str, Any] | None = None,
    score_id: str | None = None,
) -> bool:
    """Post a score; False (never raises) when Langfuse is off or the call fails."""
    if _state.client is None or not trace_id:
        return False
    try:
        _state.client.create_score(
            name=name,
            value=value,
            trace_id=trace_id,
            observation_id=observation_id,
            comment=mask(comment)[:1000] if comment else None,
            data_type=data_type,
            metadata=mask_value(metadata) if metadata else None,
            score_id=score_id,
        )
    except Exception as error:
        log.warning("langfuse score not sent", extra={"score": name, "error": type(error).__name__})
        return False
    return True


def shutdown_langfuse() -> None:
    client, _state.client = _state.client, None
    if client is not None:
        with contextlib.suppress(Exception):  # shutting down
            client.shutdown()
