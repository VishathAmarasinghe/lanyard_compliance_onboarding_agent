"""Ship log lines to Loki through the collector (architecture section 23).

`OtelLogHandler` sends the exact line `JsonFormatter` writes to stdout, so personal data is
already masked (RULES rule 12) and Loki stores the same JSON a developer sees locally. The log
record carries the current trace context, so Grafana links each line to its trace in Tempo.
"""

from __future__ import annotations

import logging

from opentelemetry._logs import SeverityNumber
from opentelemetry.context import get_current
from opentelemetry.sdk._logs import LoggerProvider

_SEVERITY = {
    logging.DEBUG: SeverityNumber.DEBUG,
    logging.INFO: SeverityNumber.INFO,
    logging.WARNING: SeverityNumber.WARN,
    logging.ERROR: SeverityNumber.ERROR,
    logging.CRITICAL: SeverityNumber.FATAL,
}
_TEXT = {"WARNING": "WARN", "CRITICAL": "FATAL"}
# The exporters log through these; shipping those lines would loop.
_SKIP = ("opentelemetry", "urllib3", "langfuse")


class OtelLogHandler(logging.Handler):
    """Emit each record, formatted as masked JSON, as an OpenTelemetry log record."""

    keep_on_reconfigure = True

    def __init__(self, service: str, provider: LoggerProvider) -> None:
        super().__init__()
        # Imported here: py_common.log imports py_common.telemetry for trace IDs.
        from py_common.log import JsonFormatter

        self.setFormatter(JsonFormatter(service))
        self._logger = provider.get_logger("lanyard")

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(_SKIP):
            return
        try:
            body = self.format(record)
            self._logger.emit(
                timestamp=int(record.created * 1e9),
                context=get_current(),
                severity_number=_SEVERITY.get(record.levelno, SeverityNumber.INFO),
                severity_text=_TEXT.get(record.levelname, record.levelname),
                body=body,
                attributes={"logger": record.name},
            )
        except Exception:
            self.handleError(record)
