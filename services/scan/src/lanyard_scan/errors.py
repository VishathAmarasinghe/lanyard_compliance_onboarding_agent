"""The two ways a check can stop: the file is refused, or the scanner itself cannot decide.

A refusal is a verdict (`scan.failed` with its reason). A scanner error is never a verdict: the
file waits for the scanner (held, `SCAN_OUTAGE_HOLD_HOURS`), then retries and dead-letters, so a
file is never passed because a check broke (fail closed, architecture section 21, ADR-0044).
"""

from __future__ import annotations

from lanyard_contracts.events import FailureReason


class FileRejected(Exception):  # noqa: N818 - an outcome, not a bug
    """The file failed a check. `detail` is for staff only, never sent to the candidate."""

    def __init__(self, reason: FailureReason, detail: str, *, true_type: str | None = None) -> None:
        super().__init__(f"{reason.value}: {detail}")
        self.reason = reason
        self.detail = detail[:2000]
        self.true_type = true_type


class ScannerUnavailable(RuntimeError):  # noqa: N818 - a state of the scanner
    """ClamAV is down, timed out, answered an error, or has stale signatures."""
