"""common.loop_failures.LoopFailures: a background loop that keeps failing is one incident, not a log line
every round (2026-12-02: the Windows server supervisor failed every 20 s for two days unseen)."""

from __future__ import annotations

import pytest

from common.loop_failures import LoopFailures


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def setup():
    reported, clock = [], Clock()
    failures = LoopFailures("agent.sock", pillar="usage", loop="tick", report=lambda target, **kw: reported.append((target, kw)),
                            clock=clock, after_seconds=600, after_failures=3, interval_seconds=86400)
    return failures, reported, clock


def fail(failures, clock, rounds, every=20.0, message="boom"):
    for _ in range(rounds):
        failures.run_round(lambda: (_ for _ in ()).throw(RuntimeError(message)))
        clock.now += every


# --- REQ-000000735: A background loop that keeps failing is an incident ---


def test_a_loop_failing_for_ten_minutes_is_reported_once_with_its_traceback(setup):
    failures, reported, clock = setup

    fail(failures, clock, 30)  # 0 .. 580 s: not long enough yet
    assert reported == []
    fail(failures, clock, 200)  # past ten minutes, and on and on

    ((target, kw),) = reported
    assert target == "agent.sock" and kw["kind"] == "exception" and kw["title"] == "RuntimeError"
    assert kw["pillar"] == "usage" and kw["context"] == "background loop: tick"
    assert "failed 31 times in a row over 10 min" in kw["message"] and "boom" in kw["message"]
    assert "Traceback" in kw["detail"] and "RuntimeError: boom" in kw["detail"]


def test_a_short_outage_is_no_incident(setup):
    failures, reported, clock = setup
    for _ in range(10):  # a redeploy: a few failed rounds, then it works again, over and over
        fail(failures, clock, 5, every=60)
        failures.run_round(lambda: None)
    assert reported == [] and failures.failures == 0


def test_a_loop_that_recovers_and_fails_again_is_reported_at_most_once_a_day(setup):
    failures, reported, clock = setup
    fail(failures, clock, 40)
    failures.run_round(lambda: None)
    fail(failures, clock, 40)  # a second long run of failures the same day
    assert len(reported) == 1
    clock.now += 86400
    failures.run_round(lambda: None)
    fail(failures, clock, 40)
    assert len(reported) == 2


def test_a_lookup_target_is_asked_only_when_it_reports():
    asked, reported, clock = [], [], Clock()
    failures = LoopFailures(lambda: asked.append(1) or "agent.sock", pillar="orchestration", loop="scheduler tick",
                            report=lambda target, **kw: reported.append(target), clock=clock)
    fail(failures, clock, 2)
    assert asked == []
    fail(failures, clock, 40)
    assert asked == [1] and reported == ["agent.sock"]
