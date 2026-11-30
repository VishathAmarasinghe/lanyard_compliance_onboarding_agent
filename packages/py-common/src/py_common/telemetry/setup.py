"""Install the OpenTelemetry SDK for one process (SPEC-21 commit 1).

    configure_logging("workflow-normal")
    init_telemetry("workflow-normal")

Always installs a recording tracer provider, so trace IDs exist and travel in envelopes. With
`OTEL_EXPORTER_OTLP_ENDPOINT` set (the collector, `http://otel-collector:4318` in the stack) it
also exports, over OTLP/HTTP:

- spans, each masked by `MaskingSpanExporter` before it is sent;
- metrics, every `OTEL_METRIC_EXPORT_INTERVAL` milliseconds;
- log lines: the same masked JSON the process writes to stdout, with trace and span IDs.

With Langfuse keys set it registers the Langfuse client on the same provider, for the agent's
callback handler (`py_common.telemetry.langfuse`). Unit tests and scripts set nothing and get a
provider that records but sends nothing.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
from importlib.metadata import PackageNotFoundError, version

from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from py_common.telemetry.logs import OtelLogHandler
from py_common.telemetry.masking import MaskingSpanExporter
from py_common.telemetry.propagation import TraceAttributeProcessor

log = logging.getLogger(__name__)


class TelemetrySettings(BaseSettings):
    """Where telemetry goes. Empty endpoint: record locally, export nothing."""

    model_config = SettingsConfigDict(extra="ignore")

    otlp_endpoint: str = Field(
        default="", validation_alias=AliasChoices("OTEL_EXPORTER_OTLP_ENDPOINT")
    )
    environment: str = Field(default="local", validation_alias=AliasChoices("LANYARD_ENVIRONMENT"))
    metric_interval_ms: int = Field(
        default=15_000, ge=1_000, validation_alias=AliasChoices("OTEL_METRIC_EXPORT_INTERVAL")
    )
    export_logs: bool = Field(default=True, validation_alias=AliasChoices("LANYARD_OTEL_LOGS"))
    sdk_disabled: bool = Field(default=False, validation_alias=AliasChoices("OTEL_SDK_DISABLED"))


class _State:
    service: str | None = None
    tracer_provider: TracerProvider | None = None
    meter_provider: MeterProvider | None = None
    logger_provider: LoggerProvider | None = None
    log_handler: logging.Handler | None = None


_state = _State()


def _service_version() -> str:
    try:
        return version("lanyard-py-common")
    except PackageNotFoundError:  # pragma: no cover - always installed in the workspace
        return "0.0.0"


def resource_for(service_name: str, environment: str) -> Resource:
    return Resource.create(
        {
            "service.name": service_name,
            "service.namespace": "lanyard",
            "service.version": os.environ.get("LANYARD_RELEASE", _service_version()),
            "deployment.environment.name": environment,
        }
    )


def init_telemetry(
    service_name: str,
    *,
    settings: TelemetrySettings | None = None,
    span_exporter: SpanExporter | None = None,
    span_processor: SpanProcessor | None = None,
    langfuse: bool = True,
) -> TracerProvider | None:
    """Start telemetry for this process once; later calls return the same provider.

    `span_exporter` replaces the OTLP exporter (still behind masking) and `span_processor` is
    added as is: tests use them to collect spans in memory.
    """
    if _state.tracer_provider is not None:
        return _state.tracer_provider
    settings = settings or TelemetrySettings()
    if settings.sdk_disabled:
        return None
    resource = resource_for(service_name, settings.environment)
    endpoint = settings.otlp_endpoint.rstrip("/")

    provider = TracerProvider(resource=resource)
    # First, so every exporter sees a child span with its case's session, tags and IDs.
    provider.add_span_processor(TraceAttributeProcessor())
    exporter = span_exporter
    if exporter is None and endpoint:
        exporter = OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces")
    if exporter is not None:
        provider.add_span_processor(BatchSpanProcessor(MaskingSpanExporter(exporter)))
    if span_processor is not None:
        provider.add_span_processor(span_processor)
    trace.set_tracer_provider(provider)
    _state.tracer_provider = provider
    _state.service = service_name

    if endpoint:
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics"),
            export_interval_millis=settings.metric_interval_ms,
        )
        _state.meter_provider = MeterProvider(resource=resource, metric_readers=[reader])
        metrics.set_meter_provider(_state.meter_provider)
        if settings.export_logs:
            _state.logger_provider = LoggerProvider(resource=resource)
            _state.logger_provider.add_log_record_processor(
                BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{endpoint}/v1/logs"))
            )
            set_logger_provider(_state.logger_provider)
            _state.log_handler = OtelLogHandler(service_name, _state.logger_provider)
            logging.getLogger().addHandler(_state.log_handler)

    if langfuse:
        from py_common.telemetry.langfuse import configure_langfuse

        configure_langfuse(provider, environment=settings.environment)
    atexit.register(shutdown_telemetry)
    log.info(
        "telemetry started",
        extra={"exporting": bool(endpoint or span_exporter), "service_name": service_name},
    )
    return provider


def shutdown_telemetry() -> None:
    """Flush and stop every provider (on exit; safe to call twice)."""
    from py_common.telemetry.langfuse import shutdown_langfuse

    shutdown_langfuse()
    if _state.log_handler is not None:
        logging.getLogger().removeHandler(_state.log_handler)
        _state.log_handler = None
    for provider in (_state.tracer_provider, _state.meter_provider, _state.logger_provider):
        if provider is not None:
            with contextlib.suppress(Exception):  # shutting down; nothing useful left to do
                provider.shutdown()
    _state.tracer_provider = _state.meter_provider = _state.logger_provider = None


def force_flush(timeout_millis: int = 10_000) -> None:
    """Send everything buffered now (tests and short-lived commands)."""
    if _state.tracer_provider is not None:
        _state.tracer_provider.force_flush(timeout_millis)
    if _state.meter_provider is not None:
        _state.meter_provider.force_flush(timeout_millis)
    if _state.logger_provider is not None:
        _state.logger_provider.force_flush(timeout_millis)


def started_service() -> str | None:
    return _state.service
