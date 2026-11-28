"""JSON logging with trace IDs and personal data masked before a line is written.

    configure_logging("outbox-relay", level="INFO")
    log = logging.getLogger(__name__)
    with log_context(message_id=..., tenant_id=..., case_id=...):
        log.info("message handled", extra={"queue": "case.files_ready"})

Each line is one JSON object: time, level, logger, message, service, trace and span IDs, the
fields bound by `log_context`, and any `extra` fields. The message, every field and any
exception text pass through `mask_value`, so a NIC or an email address never reaches a log.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, TextIO

from py_common.masking import mask, mask_value
from py_common.telemetry.context import current_trace_ids

_context: ContextVar[Mapping[str, Any]] = ContextVar(
    "lanyard_log_context", default=MappingProxyType({})
)

# Attributes every LogRecord has; anything else on a record came from `extra=`.
_RECORD_FIELDS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "asctime",
    "taskName",
}


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """Add fields to every log line written inside the block (nested blocks merge)."""
    token = _context.set({**_context.get(), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _context.reset(token)


class JsonFormatter(logging.Formatter):
    """One masked JSON object per line."""

    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        trace_id, span_id = current_trace_ids()
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": mask(record.getMessage()),
            "service": self.service,
        }
        if trace_id:
            line["trace_id"], line["span_id"] = trace_id, span_id
        fields = {**_context.get()}
        fields.update({k: v for k, v in vars(record).items() if k not in _RECORD_FIELDS})
        line.update(mask_value(fields))
        if record.exc_info:
            line["error"] = mask(self.formatException(record.exc_info))
        return json.dumps(line, default=str, ensure_ascii=False)


def configure_logging(service: str, level: str = "INFO", stream: TextIO | None = None) -> None:
    """Send every logger's output, as masked JSON, to stdout (or `stream`)."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    # Keep handlers that must survive reconfiguration (telemetry's log shipping).
    kept = [h for h in root.handlers if getattr(h, "keep_on_reconfigure", False)]
    root.handlers[:] = [handler, *kept]
    root.setLevel(level.upper())
    for noisy in ("aiormq", "aio_pika", "botocore", "urllib3"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, root.level))
