"""reqExecutions time, never streamed callback time, owns fill attribution."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from test_ib_recent_fills import FillsIB, _adapter, _fill

from qat.config import Settings
from qat.data.broker.adapter import Position
from qat.data.broker.ib_adapter import IBAdapter
from qat.data.broker.ib_translate import from_ib_fill
from qat.domain.bus import EventBus
from qat.domain.oms.oms import OMS
from qat.domain.performance.trades import TradeLedger
from qat.domain.risk_engine.engine import RiskEngine
from qat.domain.risk_engine.kill_switch import KillSwitch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested", "streamed"),
    [
        (
            datetime(2026, 10, 12, 23, 25, 18, tzinfo=UTC),
            datetime(2026, 10, 12, 12, 25, 18, tzinfo=UTC),
        ),
        (
            datetime(2026, 10, 13, 23, 31, 47, tzinfo=UTC),
            datetime(2026, 10, 13, 12, 31, 47, tzinfo=UTC),
        ),
    ],
)
async def test_monday_and_wednesday_pairs_attribute_requested_utc_and_log_discrepancy(
    caplog, requested: datetime, streamed: datetime
) -> None:
    class Client(FillsIB):
        TimezoneTWS = ""

        def fills(self):  # type: ignore[override]
            return [_fill(when=streamed)]

    client = Client([_fill(when=requested)])
    fills = await _adapter(client).recent_fills(requested - timedelta(minutes=1))

    assert len(fills) == 1
    assert fills[0].filled_at == requested
    assert fills[0].filled_at.tzinfo is UTC
    assert "39600" in caplog.text
    assert "TimezoneTWS" in caplog.text


@pytest.mark.parametrize(
    "local",
    [
        datetime(2026, 10, 4, 1, 59, tzinfo=ZoneInfo("Australia/Sydney")),
        datetime(2026, 10, 4, 3, 1, tzinfo=ZoneInfo("Australia/Sydney")),
        datetime(2026, 10, 13, 0, 1, tzinfo=ZoneInfo("Australia/Sydney")),
    ],
)
def test_cross_midnight_and_dst_are_normalized_from_non_utc_zone(local: datetime) -> None:
    raw = _fill(when=local)
    translated = from_ib_fill(raw, "ASX")

    assert translated is not None
    assert translated.filled_at == local.astimezone(UTC)
    assert translated.filled_at.tzinfo is UTC


def test_naive_execution_time_is_not_attributed_by_guessing_host_zone() -> None:
    raw = _fill(when=datetime(2026, 10, 13, 23, 31, 47))
    assert from_ib_fill(raw, "ASX") is None


@pytest.mark.asyncio
async def test_valid_row_in_incomplete_response_is_delivered() -> None:
    requested = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
    valid = _fill(when=requested)
    invalid = _fill(perm_id=234, when=datetime(2026, 10, 26, 23, 30))
    invalid.execution.execId = "invalid-time"
    client = FillsIB([invalid, valid])

    result = await _adapter(client).recent_fills(requested - timedelta(hours=2), ["BHP.AX"])

    [fill] = result
    assert fill.order_id == str(valid.execution.permId)
    assert fill.filled_at == requested


async def _recovery_stack(tmp_path, broker, clock, *, persistent_halt=False):
    settings = Settings(_env_file=None, market="ASX", data_dir=str(tmp_path))
    bus = EventBus()
    switch = KillSwitch(tmp_path if persistent_halt else None)
    adapter = IBAdapter(broker, bus, settings=settings)
    adapter.execution_positions = lambda: adapter.positions()
    oms = OMS(
        adapter,
        RiskEngine(bus, switch, settings=settings),
        switch,
        bus=bus,
        settings=settings,
        clock=clock,
    )
    oms.watch_symbols_for_fills(["BHP.AX"])
    ledger = TradeLedger(bus, tmp_path, settings=settings)
    await ledger.start()
    return oms, ledger


@pytest.mark.parametrize(
    "first_response", ["empty", "bad-quantity", "bad-price", "bad-increment", "missing-increment"]
)
async def test_late_earlier_fill_survives_newer_fill_and_restart(tmp_path, first_response):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    earlier = start + timedelta(minutes=1)
    later = start + timedelta(minutes=3)
    now = start
    a = _fill(side="BOT", shares=3, perm_id=701, when=earlier)
    b = _fill(side="BOT", shares=5, perm_id=702, when=later)
    a.execution.execId = "early"
    b.execution.execId = "late"
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    now = start + timedelta(minutes=5)
    if first_response == "empty":
        assert await oms.absorb_broker_fills() == []
        broker._executions = [b]
    else:
        invalid = _fill(side="BOT", shares=3, perm_id=701, when=earlier)
        invalid.execution.execId = a.execution.execId
        if first_response == "bad-quantity":
            invalid.execution.cumQty = float("nan")
        elif first_response == "bad-price":
            invalid.execution.avgPrice = float("inf")
        elif first_response == "bad-increment":
            invalid.execution.shares = float("nan")
        else:
            invalid.execution.shares = None  # type: ignore[assignment]
        broker._executions = [invalid, b]
    [booked] = await oms.absorb_broker_fills()
    assert booked.order_id == "702"
    assert [lot.quantity for lot in ledger.open_lots("BHP.AX")] == [5]
    assert oms.kill_switch.tripped == (first_response != "empty")
    await ledger.stop()

    restarted, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    old = _fill(side="BOT", shares=7, perm_id=700, when=start - timedelta(minutes=1))
    broker._executions = [b, a, old]
    [recovered] = await restarted.absorb_broker_fills(record_only=True)
    assert (recovered.order_id, recovered.filled_at, recovered.quantity) == ("701", earlier, 3)
    assert await restarted.absorb_broker_fills(record_only=True) == []
    assert [lot.quantity for lot in ledger.open_lots("BHP.AX")] == [3]
    state = json.loads((tmp_path / "absorbed_fills.json").read_text(encoding="utf-8"))
    assert set(state["absorbed"]) == {"701", "702"}


@pytest.mark.parametrize(
    "scenario",
    [
        "during-read",
        "straddles",
        "straddles-late-prefix",
        "during-read-prefix",
        "during-read-with-omission",
    ],
)
async def test_adopted_shares_are_not_added_again_on_late_reports(tmp_path, monkeypatch, scenario):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    adopted = 3 if scenario.startswith("straddles") or scenario == "during-read-prefix" else 5
    final_quantity = 10 if scenario == "during-read-with-omission" else 5
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)

    async def positions():
        nonlocal now
        now = max(now, start + timedelta(minutes=3))
        actual = final_quantity if now > start + timedelta(minutes=3) else adopted
        return [Position("BHP.AX", actual, 58.25)]

    async def stops():
        return {"BHP.AX": 55.0}

    monkeypatch.setattr(oms.broker, "positions", positions)
    monkeypatch.setattr(oms.broker, "resting_stops", stops)
    now = (
        start + timedelta(minutes=2)
        if scenario.startswith("straddles")
        else start + timedelta(seconds=30)
    )
    assert await oms.adopt_broker_positions() == {"BHP.AX": adopted}
    assert await oms.absorb_broker_fills() == []
    early = start + timedelta(minutes=1)
    late = start + timedelta(minutes=2 if scenario == "during-read-prefix" else 5)
    broker._executions = [_fill(side="BOT", shares=adopted, perm_id=710, when=early)]
    if adopted == 3:
        partial = _fill(side="BOT", shares=2, perm_id=710, when=late)
        partial.execution.execId = "remainder"
        partial.execution.cumQty = 5
        broker._executions.append(partial)
    now = start + timedelta(minutes=6)

    if scenario == "straddles-late-prefix":
        complete = list(broker._executions)
        broker._executions = complete[1:]
        assert await oms.absorb_broker_fills() == []
        assert oms.filled_quantities() == {"BHP.AX": 3}
        broker._executions = complete
    fills = await oms.absorb_broker_fills()
    assert oms.filled_quantities() == {"BHP.AX": final_quantity}
    expected = [(5, early)] if adopted == 5 else [(3, early), (2, late)]
    assert [(fill.quantity, fill.filled_at) for fill in fills] == expected
    assert [(lot.quantity, lot.opened_at) for lot in ledger.open_lots("BHP.AX")] == expected
    if scenario == "during-read-with-omission":
        missing = _fill(side="BOT", shares=5, perm_id=711, when=late)
        missing.execution.execId = "omitted"
        broker._executions.append(missing)
        [recovered] = await oms.absorb_broker_fills()
        assert (recovered.order_id, recovered.quantity, recovered.filled_at) == ("711", 5, late)
    assert await oms.absorb_broker_fills() == []
    assert oms.filled_quantities() == {"BHP.AX": final_quantity}


async def test_startup_replay_resync_does_not_add_omitted_shares_again(tmp_path, monkeypatch):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    oms.watch_symbols_for_fills(["WOW.AX"])

    async def positions():
        if now == start:
            return []
        return [Position("BHP.AX", 1, 58.25), Position("WOW.AX", 5, 58.25)]

    monkeypatch.setattr(oms.broker, "positions", positions)
    assert await oms.adopt_broker_positions() == {}
    now = start + timedelta(minutes=5)
    visible = _fill(side="BOT", shares=1, perm_id=721, when=start + timedelta(minutes=1))
    omitted = _fill("WOW", side="BOT", shares=5, perm_id=722, when=start + timedelta(minutes=2))
    omitted.execution.execId = "omitted"
    broker._executions = [visible]
    snapshot = await oms.prepare_missed_fill_replay()
    assert snapshot is not None
    [first] = await oms.absorb_broker_fills(record_only=True, replay_snapshot=snapshot)
    assert first.order_id == "721"
    assert oms.filled_quantities() == {"BHP.AX": 1, "WOW.AX": 5}

    broker._executions = [visible, omitted]
    [recovered] = await oms.absorb_broker_fills()
    assert recovered.order_id == "722"
    assert oms.filled_quantities() == {"BHP.AX": 1, "WOW.AX": 5}
    assert [lot.quantity for lot in ledger.open_lots("WOW.AX")] == [5]
    assert await oms.absorb_broker_fills() == []


@pytest.mark.parametrize("field", ["shares", "cumQty", "avgPrice"])
async def test_nonnumeric_execution_does_not_block_valid_sibling(tmp_path, field):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    bad = _fill(side="BOT", perm_id=500, when=start + timedelta(seconds=20))
    good = _fill(side="BOT", perm_id=501, when=start + timedelta(seconds=30))
    setattr(bad.execution, field, "not a number")
    broker = FillsIB([good, bad])
    oms, _ = await _recovery_stack(tmp_path, broker, lambda: now)
    now = start + timedelta(minutes=1)

    [booked] = await oms.absorb_broker_fills()
    assert booked.order_id == "501"
    assert oms.kill_switch.tripped


@pytest.mark.parametrize("fault", ["negative-price", "overlapping-shares"])
async def test_impossible_increment_cannot_be_hidden_by_cumulative_collapse(tmp_path, fault):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    first = _fill(side="BOT", perm_id=711, shares=3, when=start + timedelta(seconds=20))
    invalid = _fill(side="BOT", perm_id=711, shares=2, when=start + timedelta(seconds=30))
    invalid.execution.cumQty = 5
    if fault == "negative-price":
        invalid.execution.avgPrice = 20
    else:
        invalid.execution.shares = 3
    valid = _fill(side="BOT", perm_id=712, shares=1, when=start + timedelta(seconds=40))
    broker = FillsIB([first, invalid, valid])
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    now = start + timedelta(minutes=1)

    booked = await oms.absorb_broker_fills()
    assert {(fill.order_id, fill.quantity, fill.price) for fill in booked} == {
        ("711", 3, 58.25),
        ("712", 1, 58.25),
    }
    assert sum(lot.quantity for lot in ledger.open_lots("BHP.AX")) == 4
    assert oms.kill_switch.tripped


async def test_pending_sell_can_fetch_its_missing_buy_after_restart(tmp_path):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    buy = _fill(side="BOT", perm_id=801, shares=5, when=start + timedelta(seconds=20))
    sell = _fill(side="SLD", perm_id=802, shares=5, when=start + timedelta(seconds=40))
    broker = FillsIB([sell])
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    now = start + timedelta(minutes=1)
    assert await oms.absorb_broker_fills() == []
    assert oms.kill_switch.tripped
    assert not ledger.closed_trades()
    await ledger.stop()

    restarted, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    broker._executions = [sell, buy]
    recovered = await restarted.absorb_broker_fills(record_only=True)
    assert [fill.order_id for fill in recovered] == ["801", "802"]
    assert await restarted.absorb_broker_fills() == []
    assert len(ledger.closed_trades()) == 1
    state = json.loads((tmp_path / "absorbed_fills.json").read_text(encoding="utf-8"))
    assert not state["pending_deliveries"]
    assert set(state["absorbed"]) == {"801", "802"}


@pytest.mark.parametrize(
    "startup_path", ["normal", "pending-before-capture", "pending-after-capture"]
)
async def test_missing_buy_prefix_stays_before_pending_sell_and_later_buy_remainder(
    tmp_path, startup_path
):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    buy = _fill(side="BOT", perm_id=810, shares=3, when=start + timedelta(seconds=10))
    sell = _fill(side="SLD", perm_id=811, shares=3, when=start + timedelta(seconds=20))
    remainder = _fill(side="BOT", perm_id=810, shares=2, when=start + timedelta(seconds=30))
    remainder.execution.cumQty = 5
    remainder.execution.execId = "remainder"
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    now = start + timedelta(minutes=1)
    snapshot = None
    if startup_path == "pending-after-capture":
        broker._executions = [remainder, sell, buy]
        snapshot = await oms.prepare_missed_fill_replay()
        assert snapshot is not None
    broker._executions = [sell]
    assert await oms.absorb_broker_fills() == []
    restarted = oms
    if startup_path != "pending-after-capture":
        await ledger.stop()
        restarted, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    broker._executions = [remainder, sell, buy]
    if startup_path == "pending-before-capture":
        snapshot = await restarted.prepare_missed_fill_replay()
        assert snapshot is not None
    fills = await restarted.absorb_broker_fills(record_only=True, replay_snapshot=snapshot)
    assert [(fill.order_id, fill.quantity) for fill in fills] == [
        ("810", 3),
        ("811", 3),
        ("810", 2),
    ]
    assert [(lot.quantity, lot.opened_at) for lot in ledger.open_lots("BHP.AX")] == [
        (2, remainder.execution.time)
    ]
    assert len(ledger.closed_trades()) == 1
    assert await restarted.absorb_broker_fills() == []


async def test_old_startup_snapshot_cannot_overwrite_newer_fill_scan(tmp_path, monkeypatch):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    actual = 0
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)

    async def positions():
        return [Position("BHP.AX", actual, 58.25)] if actual else []

    monkeypatch.setattr(oms.broker, "positions", positions)
    assert await oms.adopt_broker_positions() == {}
    first = _fill(side="BOT", shares=5, perm_id=901, when=start + timedelta(seconds=20))
    later = _fill(side="BOT", shares=5, perm_id=902, when=start + timedelta(seconds=40))
    now = start + timedelta(seconds=30)
    actual = 5
    broker._executions = [first]
    snapshot = await oms.prepare_missed_fill_replay()
    assert snapshot is not None and dict(snapshot.positions) == {"BHP.AX": 5}
    now = start + timedelta(minutes=1)
    actual = 10
    broker._executions = [later]
    [newer] = await oms.absorb_broker_fills()
    assert newer.order_id == "902"

    [earlier] = await oms.absorb_broker_fills(record_only=True, replay_snapshot=snapshot)
    assert earlier.order_id == "901"
    broker._executions = [first, later]
    assert await oms.absorb_broker_fills() == []
    assert oms.filled_quantities() == {"BHP.AX": actual}
    assert sum(lot.quantity for lot in ledger.open_lots("BHP.AX")) == actual


async def test_prior_execution_is_rechecked_when_startup_position_cache_lags(tmp_path, monkeypatch):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    actual = 0
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)

    async def positions():
        return [Position("BHP.AX", actual, 58.25)] if actual else []

    async def no_protection_change():
        return None

    monkeypatch.setattr(oms.broker, "positions", positions)
    monkeypatch.setattr(oms, "verify_position_stops", no_protection_change)
    now = start + timedelta(seconds=30)
    assert await oms.adopt_broker_positions() == {}
    now = start + timedelta(minutes=1)
    actual = 5
    broker._executions = [
        _fill(side="BOT", shares=5, perm_id=903, when=start + timedelta(seconds=20))
    ]
    assert not await oms.check_reconciliation()
    assert oms.filled_quantities() == {"BHP.AX": 5}
    assert [lot.quantity for lot in ledger.open_lots("BHP.AX")] == [5]
    assert await oms.absorb_broker_fills() == []


@pytest.mark.parametrize("case", ["included", "outside", "offset-by-sell"])
async def test_rebase_never_uses_an_acknowledgement_to_explain_a_later_mismatch(
    tmp_path, monkeypatch, case
):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    actual = 5
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)

    async def positions():
        nonlocal now
        now = max(now, start + timedelta(seconds=30))
        return [Position("BHP.AX", actual, 58.25)]

    async def no_protection_change():
        return None

    monkeypatch.setattr(oms.broker, "positions", positions)
    monkeypatch.setattr(oms, "verify_position_stops", no_protection_change)
    now = start + timedelta(seconds=10)
    assert await oms.adopt_broker_positions() == {"BHP.AX": 5}
    now = start + timedelta(seconds=40)
    order = oms._new_pending_order("BHP.AX", "buy", 5)
    order.status = "filled"
    order.filled_quantity = 5
    order.filled_price = 58.25
    await oms._announce_fill(order, "fixture operator")
    if case == "offset-by-sell":
        assert ledger.restore_open_lot("BHP.AX", 5, 58.25, 55.0, "swing", start)
    actual = 10 if case == "included" else 5
    now = start + timedelta(minutes=1)
    broker._executions = [
        _fill(
            side="SLD" if case == "offset-by-sell" else "BOT",
            shares=5,
            perm_id=904,
            when=start + timedelta(seconds=20),
        )
    ]
    await oms.absorb_broker_fills()
    assert oms.filled_quantities() == {"BHP.AX": actual}
    assert not oms.kill_switch.tripped
    actual += 5
    assert await oms.check_reconciliation()
    assert oms.kill_switch.tripped


@pytest.mark.parametrize(
    ("rebase", "sell_omitted", "history_expired"),
    [
        ("overlap", True, False),
        ("startup-replay", True, False),
        ("overlap", False, False),
        ("startup-replay", False, False),
        ("overlap", True, True),
    ],
    ids=[
        "omitted-sell",
        "omitted-sell-startup",
        "later-buy",
        "later-buy-startup",
        "expired-history",
    ],
)
async def test_omitted_offsetting_sell_halts_until_requested_executions_and_positions_agree(
    tmp_path, monkeypatch, rebase, sell_omitted, history_expired
):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start + timedelta(seconds=10)
    actual = 5
    request_completed = True
    requested_quantity = None
    position_requests = 0
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now, persistent_halt=True)

    async def positions():
        nonlocal now
        now = max(now, start + timedelta(seconds=30))
        return [Position("BHP.AX", actual, 58.25)]

    async def requested_positions():
        nonlocal position_requests
        position_requests += 1
        if not request_completed:
            raise TimeoutError("position request did not complete")
        if requested_quantity is not None:
            return [Position("BHP.AX", requested_quantity, 58.25)]
        return await positions()

    async def verify_stops():
        pass

    def wire_reads(oms):
        monkeypatch.setattr(oms.broker, "positions", positions)
        monkeypatch.setattr(oms.broker, "execution_positions", requested_positions)
        monkeypatch.setattr(oms, "verify_position_stops", verify_stops)

    def execution(perm_id, side, seconds):
        row = _fill(side=side, shares=5, perm_id=perm_id, when=start + timedelta(seconds=seconds))
        row.execution.execId = str(perm_id)
        return row

    wire_reads(oms)
    assert await oms.adopt_broker_positions() == {"BHP.AX": 5}
    now = start + timedelta(seconds=40)
    order = oms._new_pending_order("BHP.AX", "buy", 5)
    order.status = "filled"
    order.filled_quantity = 5
    order.filled_price = 58.25
    await oms._announce_fill(order, "fixture operator")
    earlier_buy = execution(905, "BOT", 20)
    omitted_sell = execution(906, "SLD", 35)
    acknowledged_buy = execution(907, "BOT", 50 if sell_omitted else 70)
    acknowledged_buy.execution.orderRef = order.order_id
    assert oms._order_identity is not None
    oms._order_identity.put(order.order_id, order, stage="accepted")
    unrelated_buy = execution(908, "BOT", 70)
    now = start + timedelta(seconds=60)
    broker._executions = [earlier_buy]
    if rebase == "startup-replay":
        assert len(await oms.absorb_broker_fills(record_only=True)) == 1
    assert not await oms.check_reconciliation()
    assert position_requests == 1

    now = start + timedelta(seconds=80)
    actual = 10
    assert await oms.check_reconciliation()
    reason = oms.kill_switch.reason or ""
    for fragment in (
        "BHP.AX",
        "acknowledged buy",
        order.order_id,
        "omitted offsetting sell",
        "reqExecutions",
        "completed position request",
    ):
        assert fragment in reason
    assert not oms.kill_switch.reset("operator")
    assert oms.kill_switch.tripped

    now += timedelta(hours=11)
    actual = 5
    assert not await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")
    assert oms.kill_switch.tripped
    actual = 10
    await ledger.stop()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now, persistent_halt=True)
    wire_reads(oms)
    assert await oms.adopt_broker_positions() == {"BHP.AX": 10}
    # The startup bridge restores already-booked open lots before delivering missed fills.
    assert ledger.restore_open_lot("BHP.AX", 5, 58.25, 55.0, "swing", earlier_buy.execution.time)
    assert oms.kill_switch.reason == reason
    assert not oms.kill_switch.reset("operator")

    if history_expired:
        now += timedelta(days=30)
        broker._executions = []
        requests_before = len(broker.filters)
        assert not await oms.check_reconciliation()
        assert len(broker.filters) > requests_before
        assert not oms.kill_switch.reset("DS operator")
        evidence = tmp_path / "activity-statement.csv"
        evidence.write_text("BHP.AX,SELL,5\nBHP.AX,BUY,5\nBHP.AX,BUY,5\n", encoding="utf-8")
        state = tmp_path / "kill_switch.json"
        oms.kill_switch.override_execution_reconciliation(
            operator="DS operator",
            ds_approval_ref="DS-2026-12-12-01",
            reason="history-unavailable",
            state_sha256=hashlib.sha256(state.read_bytes()).hexdigest(),
            evidence_path=evidence,
            evidence_sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),
            evidence_reference="IBKR activity statement, BHP.AX trade and position sections",
            reconciliation_summary=(
                "The missing buy and sell net to zero. The later buy explains 10 held."
            ),
        )
        journal = tmp_path / "kill_switch_overrides.jsonl"
        [record] = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        assert record["operator"] == "DS operator"
        assert record["ds_approval_ref"] == "DS-2026-12-12-01"
        assert record["symbols"] == ["BHP.AX"]
        assert record["evidence_sha256"] == hashlib.sha256(evidence.read_bytes()).hexdigest()
        restarted = KillSwitch(tmp_path)
        assert restarted.tripped
        assert not restarted.execution_holds
        assert restarted.reset("DS operator")
        assert journal.exists()
        return

    broker._executions = [earlier_buy, acknowledged_buy] if sell_omitted else [earlier_buy]
    await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")

    complete = (
        [earlier_buy, omitted_sell, acknowledged_buy, unrelated_buy]
        if sell_omitted
        else [earlier_buy, acknowledged_buy]
    )
    broker._executions = complete
    request_completed = False
    await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")
    assert oms.kill_switch.tripped

    request_completed = True
    await oms.absorb_broker_fills()
    request_completed = False
    assert not await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")
    request_completed = True
    requested_quantity = 5
    assert not await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")
    requested_quantity = None
    broker._executions = complete[:-1]
    assert not await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")
    invalid = execution(909, "BOT", 74)
    invalid.execution.cumQty = float("nan")
    broker._executions = [*complete, invalid]
    assert not await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")
    invalid.execution.cumQty = 5
    invalid.execution.time = invalid.execution.time.replace(tzinfo=None)
    assert not await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")

    broker._executions = complete
    earlier_buy.execution.side = "SLD"
    assert not await oms.check_reconciliation()
    assert not oms.kill_switch.reset("operator")
    earlier_buy.execution.side = "BOT"
    reads_before = position_requests
    assert not await oms.check_reconciliation()
    assert position_requests > reads_before
    oms.kill_switch.trip("a subsequent failed safety check")
    assert not oms.kill_switch.reset("operator")
    assert not await oms.check_reconciliation()
    broker._executions = []
    assert await oms.absorb_broker_fills() == []
    assert not oms.kill_switch.reset("operator")
    broker._executions = complete
    assert not await oms.check_reconciliation()
    assert oms.kill_switch.tripped
    assert oms.kill_switch.reset("operator")
    assert not oms.kill_switch.tripped
    assert await oms.absorb_broker_fills() == []
    assert sum(lot.quantity for lot in ledger.open_lots("BHP.AX")) == 10
    assert len(ledger.closed_trades()) == int(sell_omitted)


async def test_execution_position_snapshot_uses_completed_request_not_cache(tmp_path, monkeypatch):
    fill = _fill()
    fill.contract.conId = 934
    requested = SimpleNamespace(account="DU1", contract=fill.contract, position=5.0, avgCost=58.25)

    class SnapshotClient(FillsIB):
        async def reqPositionsAsync(self):
            return [requested]

    client = SnapshotClient()
    settings = Settings(_env_file=None, market="ASX", ibkr_account_id="DU1", data_dir=str(tmp_path))
    adapter = IBAdapter(client, EventBus(), settings=settings)

    async def qualified(_symbol):
        return fill.contract

    monkeypatch.setattr(adapter, "_qualified_contract", qualified)
    assert await adapter.positions() == []
    [position] = await adapter.execution_positions()
    assert (position.symbol, position.quantity, position.qat_holding) == ("BHP.AX", 5, True)


async def test_late_position_end_cannot_complete_replacement_snapshot(tmp_path):
    class SnapshotClient(FillsIB):
        def __init__(self):
            super().__init__()
            self.requests = []

        def reqPositionsAsync(self):
            response = asyncio.get_running_loop().create_future()
            self.requests.append(response)
            return response

    client = SnapshotClient()
    settings = Settings(_env_file=None, data_dir=str(tmp_path), ibkr_call_timeout_seconds=0.01)
    adapter = IBAdapter(client, EventBus(), settings=settings)
    with pytest.raises(TimeoutError):
        await adapter.execution_positions()
    with pytest.raises(RuntimeError, match="still pending"):
        await adapter.execution_positions()
    assert len(client.requests) == 1
    client.requests[0].set_result([])
    settings.ibkr_call_timeout_seconds = 1.0
    retry = asyncio.create_task(adapter.execution_positions())
    await asyncio.sleep(0)
    assert len(client.requests) == 2
    client.requests[1].set_result([])
    assert await retry == []


async def test_replay_can_retry_a_failed_position_refresh_before_committing_fill(
    tmp_path, monkeypatch
):
    start = datetime(2026, 10, 26, 2, tzinfo=UTC)
    now = start
    broker = FillsIB()
    oms, ledger = await _recovery_stack(tmp_path, broker, lambda: now)
    now = start + timedelta(seconds=30)
    assert await oms.adopt_broker_positions() == {}
    now = start + timedelta(minutes=1)
    broker._executions = [
        _fill(side="BOT", shares=5, perm_id=930, when=start + timedelta(seconds=20))
    ]
    snapshot = await oms.prepare_missed_fill_replay()
    assert snapshot is not None
    refresh_failed = True

    async def positions():
        if refresh_failed:
            raise TimeoutError("fixture: fresh position snapshot unavailable")
        return [Position("BHP.AX", 5, 58.25)]

    monkeypatch.setattr(oms.broker, "execution_positions", positions)
    assert await oms.absorb_broker_fills(record_only=True, replay_snapshot=snapshot) == []
    assert oms.filled_quantities() == {}
    assert not ledger.open_lots("BHP.AX")
    state = json.loads((tmp_path / "absorbed_fills.json").read_text(encoding="utf-8"))
    assert not state["absorbed"]

    refresh_failed = False
    [recovered] = await oms.absorb_broker_fills(record_only=True, replay_snapshot=snapshot)
    assert recovered.order_id == "930"
    assert oms.filled_quantities() == {"BHP.AX": 5}
    assert len(ledger.open_lots("BHP.AX")) == 1
    assert await oms.absorb_broker_fills() == []
