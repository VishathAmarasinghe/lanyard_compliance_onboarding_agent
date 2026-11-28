"""How a handler tells the consumer what went wrong."""

from __future__ import annotations

from pydantic import ValidationError
from sqlalchemy.exc import DataError, IntegrityError

from py_common.db import MissingTenantError


class PermanentError(Exception):
    """A failure that will happen again on every attempt: dead-letter now, do not retry."""


class StaleMessage(Exception):  # noqa: N818 - a signal, not an error
    """The message is out of date (for example its expected case version has passed).

    The consumer records it as handled, acknowledges it and changes nothing else.
    """


class DependencyUnavailable(Exception):  # noqa: N818 - a state of a dependency
    """Something the handler needs is down (for example the virus scanner), and retrying soon
    will not help. The consumer holds the message: it goes round the longest delay queue
    without counting a failure, for up to `hold_s` seconds after the event occurred. After that
    it fails like any other error (the usual retries, then the dead-letter queue), so an outage
    that outlasts the hold still ends somewhere a person looks."""

    def __init__(self, message: str, *, hold_s: float) -> None:
        super().__init__(message)
        self.hold_s = max(hold_s, 0.0)


_PERMANENT: tuple[type[BaseException], ...] = (
    PermanentError,
    ValidationError,
    IntegrityError,
    DataError,
    MissingTenantError,
)


def is_permanent(error: BaseException) -> bool:
    """True for failures a retry cannot fix (poison messages, R04-2)."""
    return isinstance(error, _PERMANENT)
