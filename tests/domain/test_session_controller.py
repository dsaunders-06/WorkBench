"""Session lifecycle against market hours (spec M19).

The clock is injected everywhere, so these assert real calendar behaviour -
weekends, holidays, the open and the close - without waiting for one.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from qat.domain.session_controller import SessionController

SYD = ZoneInfo("Australia/Sydney")

# Wednesday 29 July 2026: an ordinary ASX trading day.
MID_SESSION = datetime(2026, 7, 29, 12, 0, tzinfo=SYD)
BEFORE_OPEN = datetime(2026, 7, 29, 7, 0, tzinfo=SYD)
AFTER_CLOSE = datetime(2026, 7, 29, 18, 0, tzinfo=SYD)
SATURDAY = datetime(2026, 7, 25, 12, 0, tzinfo=SYD)
HOLIDAY = datetime(2026, 1, 26, 12, 0, tzinfo=SYD)  # Australia Day


class FakeFeed:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.running = True  # the orchestrator starts it before the controller runs

    async def start(self) -> None:
        self.started += 1
        self.running = True

    async def stop(self) -> None:
        self.stopped += 1
        self.running = False


class FakeEngine:
    def __init__(self) -> None:
        self.emitting = True


def _controller(now: datetime, **kwargs) -> tuple[SessionController, FakeFeed, FakeEngine]:
    feed, engine = FakeFeed(), FakeEngine()
    clock = kwargs.pop("clock", None) or (lambda: now)
    controller = SessionController(feed, engine, market="ASX", clock=clock, **kwargs)
    return controller, feed, engine


@pytest.mark.parametrize(
    ("label", "now"),
    [
        ("before open", BEFORE_OPEN),
        ("after close", AFTER_CLOSE),
        ("weekend", SATURDAY),
        ("holiday", HOLIDAY),
    ],
)
async def test_the_session_stands_down_while_the_market_is_shut(label, now):
    controller, feed, engine = _controller(now)

    await controller.apply_once()

    assert controller.active is False, label
    assert feed.running is False
    assert engine.emitting is False


async def test_the_session_runs_while_the_market_is_open():
    controller, feed, engine = _controller(MID_SESSION)

    await controller.apply_once()

    assert controller.active is True
    assert feed.running is True
    assert engine.emitting is True
    assert feed.stopped == 0  # it was already running; nothing to do


async def test_the_feed_is_restarted_at_the_open():
    """The whole point: a session that stood down overnight must come back."""
    current = {"now": AFTER_CLOSE}
    controller, feed, engine = _controller(AFTER_CLOSE, clock=lambda: current["now"])

    await controller.apply_once()
    assert controller.active is False

    current["now"] = MID_SESSION
    await controller.apply_once()

    assert controller.active is True
    assert feed.started == 1
    assert engine.emitting is True


async def test_repeated_checks_do_not_thrash_the_feed():
    """apply_once runs on a timer, so it must be idempotent - restarting the
    feed every twenty seconds would re-subscribe and lose the tick buffer."""
    controller, feed, _ = _controller(AFTER_CLOSE)

    for _ in range(5):
        await controller.apply_once()

    assert feed.stopped == 1
    assert feed.started == 0


async def test_disabled_control_leaves_everything_running():
    """The default on simulated prices, which have no trading hours."""
    controller, feed, engine = _controller(SATURDAY, enabled=False)

    await controller.apply_once()

    assert controller.active is True
    assert feed.running is True
    assert engine.emitting is True
    assert "always on" in controller.status_line()


# --- manual override ---------------------------------------------------------


async def test_the_override_starts_a_session_against_a_closed_market():
    controller, feed, engine = _controller(SATURDAY)
    await controller.apply_once()
    assert controller.active is False

    await controller.force_start("tester")

    assert controller.active is True
    assert feed.running is True
    assert engine.emitting is True
    assert "manually started" in controller.status_line()


async def test_a_forced_start_does_not_claim_the_market_is_open(caplog):
    """M52. On 6 August these two lines were logged in the same second:

        Trading session force-started by operator (dashboard) while ASX is closed
        Trading session started - ASX is open

    The second contradicted the first. The watcher surfaced only the second, so
    the operator was told the market was open eight minutes before it was."""
    controller, _feed, _engine = _controller(SATURDAY)
    await controller.apply_once()  # stand down first, so the start is a transition

    with caplog.at_level("INFO"):
        await controller.force_start("tester")

    text = caplog.text
    assert "is NOT open" in text
    assert "OPERATOR OVERRIDE" in text
    assert "is open" not in text.replace("is NOT open", ""), "must not assert an open market"
    # And it says what the override turns on, because a forced start disarms
    # the staleness rail's exemption for a shut market.
    assert "staleness rail" in text


async def test_a_real_open_still_reads_as_a_plain_start(caplog):
    controller, _feed, _engine = _controller(MID_SESSION)
    controller.active = False  # as at launch, before the first check

    with caplog.at_level("INFO"):
        await controller.apply_once()

    assert "Trading session started - ASX is open" in caplog.text
    assert "OPERATOR OVERRIDE" not in caplog.text


async def test_the_override_survives_repeated_checks():
    controller, feed, _ = _controller(SATURDAY)
    await controller.apply_once()
    await controller.force_start("tester")

    for _ in range(3):
        await controller.apply_once()

    assert controller.active is True


async def test_the_override_retires_itself_once_the_market_opens():
    """It exists so a closed market never blocks the operator, not as a
    standing exemption from the schedule."""
    current = {"now": BEFORE_OPEN}
    controller, _, _ = _controller(BEFORE_OPEN, clock=lambda: current["now"])

    await controller.apply_once()
    await controller.force_start("tester")
    assert controller.override_until_close is True

    current["now"] = MID_SESSION
    await controller.apply_once()

    assert controller.override_until_close is False
    assert controller.active is True  # still active, but now because it is open

    current["now"] = AFTER_CLOSE
    await controller.apply_once()

    assert controller.active is False, "the override must not outlive the session"


async def test_clearing_the_override_stands_the_session_back_down():
    controller, _, engine = _controller(SATURDAY)
    await controller.apply_once()
    await controller.force_start("tester")

    await controller.clear_override()

    assert controller.active is False
    assert engine.emitting is False


async def test_the_status_line_names_why_the_market_is_shut():
    controller, _, _ = _controller(HOLIDAY)
    await controller.apply_once()

    assert "public holiday" in controller.status_line()


async def test_a_session_that_begins_active_still_announces_itself(caplog):
    """M108. The controller is constructed `active = True` - the orchestrator
    starts the feed before this engine runs - so on an OPEN market the first
    `apply_once` finds `desired == self.active`, calls nothing, and LOGS
    NOTHING.

    A session in the healthy state therefore said nothing at all, and every
    tool that anchors on "Trading session started" fell back to the previous
    run. On 20 August `session_check` reported the 09:49 session's start time,
    its 1,056 errors and its adopted Alpaca positions against a session that
    had begun at 11:12 - three wrong answers from one missing line, about the
    instrument an operator relies on overnight.

    Silence is not a state. A session announces itself whether it transitioned
    into that state or was born in it.
    """
    import logging

    controller, _feed, _engine = _controller(MID_SESSION)

    with caplog.at_level(logging.INFO):
        await controller.start()
    await controller.stop()

    assert controller.active
    assert any("Trading session started" in r.message for r in caplog.records), [
        r.message for r in caplog.records
    ]


async def test_a_session_born_closed_still_says_so(caplog):
    """The other half: the stood-down path already logged because it IS a
    transition. It must keep doing so, and must not be announced twice."""
    import logging

    controller, _feed, _engine = _controller(BEFORE_OPEN)

    with caplog.at_level(logging.INFO):
        await controller.start()
    await controller.stop()

    assert not controller.active
    started = [r for r in caplog.records if "Trading session started" in r.message]
    stood = [r for r in caplog.records if "stood down" in r.message]
    assert not started, "announced a start for a session that never became active"
    assert len(stood) == 1, [r.message for r in stood]


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (MID_SESSION, "Session: ACTIVE - ASX is open"),
        (SATURDAY, "Session: standing by - ASX is weekend"),
    ],
)
async def test_session_status_starting_until_first_check(now, expected):
    controller, _, _ = _controller(now)

    assert controller.status_line() == "Session: starting - market hours not yet checked"
    assert controller.active is True
    assert controller.checked is False
    await controller.apply_once()
    assert controller.checked is True
    assert controller.status_line() == expected


@pytest.mark.parametrize("enabled", [True, False])
async def test_startup_failure_overrides_session_status(enabled):
    controller, _, _ = _controller(MID_SESSION, enabled=enabled)
    await controller.apply_once()
    assert controller.startup_failure is None

    controller.mark_startup_failed("broker refused connection")

    assert controller.startup_failure == "broker refused connection"
    assert controller.status_line() == "Session: startup failed - trading inactive"


async def test_force_start_is_refused_before_first_check(caplog):
    controller, feed, _ = _controller(SATURDAY)

    await controller.force_start("tester")

    assert controller.override_until_close is False
    assert controller.checked is False
    assert feed.started == feed.stopped == 0
    assert any(record.levelname == "WARNING" for record in caplog.records)


@pytest.mark.parametrize("enabled", [True, False])
async def test_force_start_is_refused_after_startup_failure(enabled, caplog):
    controller, feed, _ = _controller(SATURDAY, enabled=enabled)
    await controller.apply_once()
    previous_counts = (feed.started, feed.stopped)
    controller.mark_startup_failed("broker refused connection")

    await controller.force_start("tester")

    assert controller.override_until_close is False
    assert (feed.started, feed.stopped) == previous_counts
    assert any(record.levelname == "WARNING" for record in caplog.records)
