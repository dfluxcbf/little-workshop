"""A background loop that keeps failing is an incident (REQ-000000735).

A pillar's background loops (a supervisor tick, a scheduler pump, a retry loop) catch what one round raises
so the next round can try again. Until 2026-12-02 they only logged it, or dropped it: the Deployment pillar's
Windows server supervisor failed every 20 seconds for at least two days (4546 log lines) and nobody saw it.

`LoopFailures` keeps a loop's run of consecutive failures. Once the loop has been failing for
`after_seconds` (and at least `after_failures` rounds) it files one incident of kind "exception" with the
last exception's traceback; a pillar briefly down during a redeploy never lasts that long. A run of
failures is reported once, and a loop at most once every `interval_seconds` however often it recovers and
fails again. A round that succeeds ends the run.
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from common.incident import KIND_EXCEPTION, report_problem
from common.paths import Paths

logger = logging.getLogger(__name__)

REPORT_AFTER_SECONDS = 600.0
REPORT_AFTER_FAILURES = 3
REPORT_INTERVAL_SECONDS = 86400.0


class LoopFailures:
    def __init__(
        self, target: Paths | Path | Callable[[], Path | None] | None, *, pillar: str, loop: str, report: Callable[..., None] = report_problem,
        clock: Callable[[], float] = time.monotonic, after_seconds: float = REPORT_AFTER_SECONDS,
        after_failures: int = REPORT_AFTER_FAILURES, interval_seconds: float = REPORT_INTERVAL_SECONDS,
    ):
        self.target, self.pillar, self.loop = target, pillar, loop
        self.report, self.clock = report, clock
        self.after_seconds, self.after_failures, self.interval_seconds = after_seconds, after_failures, interval_seconds
        self.failures = 0
        self._since: float | None = None
        self._reported_run = False
        self._last_report: float | None = None
        self._lock = threading.Lock()

    def succeeded(self) -> None:
        with self._lock:
            self.failures, self._since, self._reported_run = 0, None, False

    def failed(self, exc: BaseException) -> bool:
        """Record one failed round (call it from the `except` block); True when this one was reported."""
        logger.error("%s: %s round failed", self.pillar, self.loop, exc_info=exc)
        now = self.clock()
        with self._lock:
            self.failures += 1
            if self._since is None:
                self._since = now
            due = (self.failures >= self.after_failures and now - self._since >= self.after_seconds and not self._reported_run
                   and (self._last_report is None or now - self._last_report >= self.interval_seconds))
            if not due:
                return False
            self._reported_run, self._last_report = True, now
            failures, lasted = self.failures, now - self._since
        target = self.target() if callable(self.target) else self.target  # a lookup is asked only when it reports
        self.report(
            target, pillar=self.pillar, context=f"background loop: {self.loop}", kind=KIND_EXCEPTION,
            title=type(exc).__name__,
            message=f"the {self.pillar} pillar's {self.loop} has failed {failures} times in a row over {lasted / 60:.0f} min "
                    f"and keeps retrying: {exc}",
            detail="".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        )
        return True

    def run_round(self, round_: Callable[[], object]) -> None:
        """Run one round, recording whether it failed; never raises (a failed round must not end the loop)."""
        try:
            round_()
        except Exception as exc:  # noqa: BLE001 - recorded, reported once it keeps failing
            self.failed(exc)
        else:
            self.succeeded()
