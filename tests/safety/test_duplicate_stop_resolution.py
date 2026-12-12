"""Offline checks at the operator and broker boundaries for duplicate sell stops."""

import asyncio
import json
from dataclasses import replace

import pytest

from qat.config import Settings
from qat.data.broker.adapter import Position, RestingOrder
from qat.data.broker.mock_broker import MockBroker
from qat.domain.bus import EventBus
from qat.domain.oms.oms import OMS
from qat.domain.risk_engine.engine import RiskEngine
from qat.domain.risk_engine.kill_switch import KillSwitch


def stop(perm_id, quantity=10):
    return RestingOrder(
        symbol="AAA.AX",
        order_id=str(perm_id),
        side="sell",
        order_type="STP",
        quantity=quantity,
        total_quantity=quantity,
        status="Submitted",
        stop_price=90,
        account="DU000000",
        con_id=123,
        broker_order_id=perm_id,
        perm_id=perm_id,
    )


class Broker(MockBroker):
    def __init__(self):
        super().__init__()
        self.orders = [stop(11), stop(22)]
        self.holdings = [Position("AAA.AX", 10, 100, account="DU000000", con_id=123)]
        self.session = 1
        self.sent = []
        self.cancelled = []
        self.events = []
        self.complete_cancel = True
        self.change_session = False
        self.stall = False

    def open_order_session(self):
        return self.session

    async def open_orders(self):
        self.events.append("orders")
        if self.stall:
            await asyncio.Event().wait()
        return list(self.orders)

    async def positions(self):
        return list(self.holdings)

    async def execution_positions(self):
        self.events.append("positions")
        if self.change_session:
            self.session += 1
        return list(self.holdings)

    def owns_resting_order(self, order):
        return order.perm_id == 11

    async def cancel_selected_stop(self, selected, retained, session):
        self.events.append("cancel")
        assert session == self.session
        self.sent.append(selected.perm_id)
        if self.complete_cancel:
            self.orders.remove(selected)
            self.cancelled.append(replace(selected, status="Cancelled"))

    async def completed_orders(self):
        return list(self.cancelled)


def make_oms(tmp_path, broker=None):
    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        ibkr_call_timeout_seconds=0.05,
        resting_order_cancel_enabled=True,
    )
    switch = KillSwitch(tmp_path)
    bus = EventBus()
    broker = broker or Broker()
    return (
        OMS(broker, RiskEngine(bus, switch, settings=settings), switch, settings=settings),
        broker,
    )


async def alert_for(oms):
    await oms.check_resting_orders()
    return oms.duplicate_stop_alerts()[0]


def audit(tmp_path):
    text = (tmp_path / "duplicate_stop_resolutions.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    return [row for row in rows if row["result"] != "detected"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sizes", [(4, 4), (12,)])
async def test_duplicate_or_oversize_stop_quarantines_without_halting(tmp_path, sizes):
    oms, broker = make_oms(tmp_path)
    broker.orders = [stop(11 + i, q) for i, q in enumerate(sizes)]
    alert = await alert_for(oms)
    assert alert.held_quantity == 10
    assert tuple(order.quantity for order in alert.stops) == sizes
    assert oms.resting_order_anomalies.get("AAA.AX")
    assert broker.sent == []
    assert not oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_operator_may_leave_both_stops_and_audit_that_choice(tmp_path):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    assert alert.recommended_perm_id == 11
    assert broker.sent == []
    await oms.resolve_duplicate_stop(alert, operator="DS", cancel_perm_id=None, keep_perm_id=None)
    assert broker.sent == []
    assert oms.duplicate_stop_alerts()
    row = audit(tmp_path)[-1]
    assert (row["operator"], row["result"], row["recommendation"]) == ("DS", "deferred", 11)
    assert {stop["perm_id"] for stop in row["stops_shown"]} == {11, 22}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("changed", "changed"),
        ("partial", "partly filled"),
        ("gone", "no longer"),
        ("keep-not-working", "working"),
        ("under-covered", "cover"),
        ("session-change", "session"),
        ("positions-omitted", "holding"),
        ("last-stop", "different"),
    ],
)
async def test_revalidation_refusals_send_nothing(tmp_path, case, reason):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    selected, kept = broker.orders[1], broker.orders[0]
    keep_id = kept.perm_id
    if case == "changed":
        broker.orders[1] = replace(selected, stop_price=91)
    if case == "partial":
        broker.orders[1] = replace(selected, quantity=9)
    if case == "gone":
        broker.orders.remove(selected)
    if case == "keep-not-working":
        broker.orders[0] = replace(kept, status="PendingCancel")
    if case == "under-covered":
        broker.orders[0] = replace(kept, quantity=8, total_quantity=8)
    if case == "session-change":
        broker.change_session = True
    if case == "positions-omitted":
        broker.holdings = []
    if case == "last-stop":
        keep_id = selected.perm_id
    message = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_id=selected.perm_id, keep_perm_id=keep_id
    )
    assert reason in message.lower()
    assert broker.sent == []
    assert oms.duplicate_stop_alerts()
    assert not oms.kill_switch.tripped
    assert audit(tmp_path)[-1]["result"] == "refused"


@pytest.mark.asyncio
@pytest.mark.parametrize("verify", [True, False])
async def test_cancel_only_selected_requires_positive_broker_confirmation(tmp_path, verify):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    broker.complete_cancel = verify
    broker.events.clear()
    if verify:
        oms.kill_switch.trip("DS halt")
    message = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_id=11, keep_perm_id=22
    )
    assert broker.events[:3] == ["orders", "positions", "cancel"]
    assert broker.sent == [11]
    assert oms.resting_order_anomalies.get("AAA.AX")
    assert oms.kill_switch.tripped
    assert bool(oms.duplicate_stop_alerts()) is not verify
    assert ("confirmed" if verify else "could not confirm") in message.lower()
    intent, result = audit(tmp_path)
    assert intent["selection"] == {"cancel_perm_id": 11, "keep_perm_id": 22}
    assert intent["before"]["holding"]["quantity"] == 10
    assert result["after"]["orders"]
    assert result["result"] == ("confirmed" if verify else "uncertain")


@pytest.mark.asyncio
async def test_stalled_open_orders_are_bounded_and_visible(tmp_path):
    oms, broker = make_oms(tmp_path)
    broker.stall = True
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(oms.check_resting_orders(), timeout=0.4)
    assert "open-order" in oms.resting_orders_read_error.lower()
    broker.stall = False
    await oms.check_resting_orders()
    assert oms.resting_orders_read_error is None


@pytest.mark.asyncio
async def test_an_uncertain_cancel_is_rechecked_after_restart_without_another_send(tmp_path):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    broker.complete_cancel = False
    await oms.resolve_duplicate_stop(alert, operator="DS", cancel_perm_id=22, keep_perm_id=11)
    cancelled = broker.orders.pop()
    broker.cancelled.append(replace(cancelled, status="Cancelled"))
    restarted, _ = make_oms(tmp_path, broker)
    restored = restarted.duplicate_stop_alerts()[0]
    result = await restarted.resolve_duplicate_stop(
        restored, operator="DS", cancel_perm_id=22, keep_perm_id=11, recheck=True
    )
    assert "confirmed" in result.lower()
    assert broker.sent == [22]
    assert restarted.duplicate_stop_alerts() == []
    assert restarted.kill_switch.tripped


@pytest.mark.asyncio
async def test_multiple_extra_stops_each_require_a_new_selection(tmp_path):
    oms, broker = make_oms(tmp_path)
    broker.orders.append(stop(33))
    alert = await alert_for(oms)
    await oms.resolve_duplicate_stop(alert, operator="DS", cancel_perm_id=22, keep_perm_id=11)
    assert broker.sent == [22]
    assert oms.kill_switch.tripped
    alert = oms.duplicate_stop_alerts()[0]
    assert {stop.perm_id for stop in alert.stops} == {11, 33}
    await oms.resolve_duplicate_stop(alert, operator="DS", cancel_perm_id=33, keep_perm_id=11)
    assert broker.sent == [22, 33]
    assert oms.duplicate_stop_alerts() == []
