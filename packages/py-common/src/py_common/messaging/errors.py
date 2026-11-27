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
