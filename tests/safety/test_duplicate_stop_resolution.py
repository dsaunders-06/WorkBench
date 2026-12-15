"""Offline checks at the operator and broker boundaries for duplicate sell stops."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from ib_async import Contract, Order, OrderStatus, Trade

from qat.config import Settings
from qat.data.broker.adapter import Position, RestingOrder
from qat.data.broker.ib_adapter import IBAdapter
from qat.data.broker.ib_translate import from_ib_open_order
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
        self.incomplete = set()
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

    async def cancel_selected_orders(self, selected, retained, session):
        self.events.append("cancel")
        assert session == self.session
        for order in selected:
            self.sent.append(order.perm_id)
            if self.complete_cancel and order.perm_id not in self.incomplete:
                self.orders.remove(order)
                self.cancelled.append(replace(order, status="Cancelled"))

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
async def test_missing_retained_stop_at_authorization_is_journalled(tmp_path, monkeypatch):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)

    async def preflight(*_args):
        return (broker.orders[1],), None

    monkeypatch.setattr(oms.duplicate_stops, "_preflight", preflight)

    reason = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22,), keep_perm_id=11
    )

    assert reason == "The retained stop could not be verified."
    assert broker.sent == []
    assert oms.duplicate_stop_alerts() == [alert]
    decisions = audit(tmp_path)
    assert [(row["result"], row["message"]) for row in decisions] == [("refused", reason)]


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
    assert intent["selection"] == {"cancel_perm_ids": [11], "keep_perm_id": 22}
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
async def test_multiple_extra_stops_require_one_complete_selection(tmp_path):
    oms, broker = make_oms(tmp_path)
    broker.orders.append(stop(33))
    alert = await alert_for(oms)
    await oms.resolve_duplicate_stop(alert, operator="DS", cancel_perm_id=22, keep_perm_id=11)
    assert broker.sent == []
    assert not oms.kill_switch.tripped
    await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22, 33), keep_perm_id=11
    )
    assert broker.sent == [22, 33]
    assert oms.duplicate_stop_alerts() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["extra-filled", "outside-cancel", "closed"])
async def test_completed_same_session_reads_close_stale_alert(tmp_path, event):
    oms, broker = make_oms(tmp_path)
    await alert_for(oms)
    broker.orders.pop()
    if event == "extra-filled":
        broker.holdings[0] = replace(broker.holdings[0], quantity=6)
        broker.orders[0] = stop(11, 6)
    if event == "closed":
        broker.holdings[0] = replace(broker.holdings[0], quantity=0)
        broker.orders.clear()

    await oms.check_resting_orders()

    assert oms.duplicate_stop_alerts() == []
    result = audit(tmp_path)[-1]
    assert result["result"] == "condition-cleared"
    assert result["after"]["session"] == broker.session
    assert result["after"]["holding"]["quantity"] == broker.holdings[0].quantity
    assert oms.resting_order_anomalies.get("AAA.AX")
    await oms.check_resting_orders()
    assert oms.resting_order_anomalies.get("AAA.AX") is None
    assert broker.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", ["changed-session", "position-timeout", "position-omitted", "pending"]
)
async def test_incomplete_or_uncorrelated_read_keeps_alert_and_quarantine(tmp_path, fault):
    oms, broker = make_oms(tmp_path)
    await alert_for(oms)
    extra = broker.orders.pop()
    if fault == "changed-session":
        broker.change_session = True
    if fault == "position-omitted":
        broker.holdings = []
    if fault == "pending":
        broker.orders.append(replace(extra, status="PendingCancel"))
    if fault == "position-timeout":

        async def timeout():
            raise TimeoutError("missing position End")

        broker.execution_positions = timeout

    await oms.check_resting_orders()

    assert oms.duplicate_stop_alerts()
    assert oms.resting_order_anomalies.get("AAA.AX")
    assert broker.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("select_target", [False, True])
async def test_linked_target_must_be_selected_with_the_extra_stop(tmp_path, select_target):
    oms, broker = make_oms(tmp_path)
    broker.orders[1] = replace(broker.orders[1], oca_group="extra")
    broker.orders.append(replace(stop(33), order_type="LMT", oca_group="extra", limit_price=110))
    alert = await alert_for(oms)

    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22, 33) if select_target else (22,), keep_perm_id=11
    )

    assert (11, 22, 33) == tuple(order.perm_id for order in alert.orders)
    if select_target:
        assert "confirmed" in result.lower()
        assert broker.sent == [22, 33]
        assert not oms.duplicate_stop_alerts()
    else:
        assert "sell quantity" in result.lower()
        assert broker.sent == []
        assert oms.duplicate_stop_alerts()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "should_cancel"),
    [
        ({"status": "Submitted"}, True),
        ({"status": "PendingSubmit"}, False),
        ({"status": "Submitted", "limit_price": 60.30}, False),
        ({"status": "Submitted", "order_ref": "other"}, False),
        ({"status": "Submitted", "filled_quantity": 1}, False),
    ],
)
async def test_request_c_target_can_change_working_status_only(tmp_path, change, should_cancel):
    oms, broker = make_oms(tmp_path)
    symbol, account, con_id = "BHP.AX", "DU000000", 123
    keeper = replace(
        stop(11, 20),
        symbol=symbol,
        account=account,
        con_id=con_id,
        stop_price=54.02,
        status="PreSubmitted",
        owner_client_id=100,
        broker_order_id=28,
        tif="DAY",
        oca_type=3,
        order_ref="keeper",
    )
    extra = replace(
        stop(22, 20),
        symbol=symbol,
        account=account,
        con_id=con_id,
        stop_price=53.45,
        status="PreSubmitted",
        owner_client_id=101,
        tif="DAY",
        oca_type=1,
        oca_group="linked-group",
        order_ref="extra-stop",
    )
    target = replace(
        extra,
        order_id="33",
        perm_id=33,
        broker_order_id=539,
        order_type="LMT",
        stop_price=None,
        limit_price=60.29,
        order_ref="extra-target",
    )
    broker.holdings = [Position(symbol, 20, 56.87, account=account, con_id=con_id)]
    broker.orders = [keeper, extra, target]
    alert = await alert_for(oms)
    broker.orders[-1] = replace(target, **change)

    result = await oms.resolve_duplicate_stop(
        alert,
        operator="DS",
        cancel_perm_ids=(extra.perm_id, target.perm_id),
        keep_perm_id=keeper.perm_id,
    )

    if should_cancel:
        assert "confirmed" in result.lower()
        assert broker.sent == [extra.perm_id, target.perm_id]
        assert broker.orders == [keeper]
    else:
        assert broker.sent == []


def wire_sell(perm_id, *, kind="STP", group="", status="Submitted", quantity=10):
    return Trade(
        contract=Contract(symbol="AAA", conId=123),
        order=Order(
            account="DU000000",
            clientId=1,
            orderId=perm_id,
            permId=perm_id,
            action="SELL",
            orderType=kind,
            totalQuantity=quantity,
            auxPrice=90 if kind == "STP" else 0,
            lmtPrice=110 if kind == "LMT" else 0,
            ocaGroup=group,
            ocaType=1 if group else 0,
            tif="DAY",
        ),
        orderStatus=OrderStatus(status=status, remaining=quantity, filled=0),
    )


def use_wire_cancellations(broker, live, open_trades, cancel):
    async def open_orders():
        return [from_ib_open_order(trade) for trade in live]

    client = SimpleNamespace(isConnected=lambda: True, openTrades=open_trades, cancelOrder=cancel)
    adapter = IBAdapter.__new__(IBAdapter)
    adapter.ib_client = client
    adapter.read_only = False
    adapter.settings = Settings(_env_file=None, ibkr_account_id="DU000000", ibkr_client_id=1)
    adapter._open_order_session_id = broker.session
    broker.open_orders = open_orders
    broker.cancel_selected_orders = adapter.cancel_selected_orders
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["send", "between"])
@pytest.mark.parametrize(
    "change",
    [
        "submit",
        "presubmit",
        "price",
        "quantity",
        "oca-group",
        "oca-type",
        "order-type",
        "tif",
        "pending",
        "duplicate-perm-id",
    ],
)
async def test_retained_stop_revalidation_uses_live_broker_terms(tmp_path, stage, change):
    oms, broker = make_oms(tmp_path)
    initial_status = "PreSubmitted" if change == "submit" else "Submitted"
    kept = wire_sell(11, status=initial_status)
    live = [kept, wire_sell(22, group="extra"), wire_sell(33, kind="LMT", group="extra")]

    def change_kept_order():
        if change in {"submit", "presubmit", "pending"}:
            kept.orderStatus.status = {
                "submit": "Submitted",
                "presubmit": "PreSubmitted",
                "pending": "PendingSubmit",
            }[change]
        elif change == "quantity":
            kept.order.totalQuantity = kept.orderStatus.remaining = 9
        elif change == "duplicate-perm-id":
            live.append(wire_sell(11, kind="LMT", status="Cancelled"))
        else:
            attr, value = {
                "price": ("auxPrice", 91),
                "oca-group": ("ocaGroup", "new-group"),
                "oca-type": ("ocaType", 3),
                "order-type": ("orderType", "STP LMT"),
                "tif": ("tif", "GTC"),
            }[change]
            setattr(kept.order, attr, value)

    def open_trades():
        if stage == "send" and not broker.sent:
            change_kept_order()
        return live

    def cancel(order):
        trade = next(trade for trade in live if trade.order is order)
        broker.sent.append(order.permId)
        live.remove(trade)
        broker.cancelled.append(replace(from_ib_open_order(trade), status="Cancelled"))
        if stage == "between" and len(broker.sent) == 1:
            change_kept_order()

    use_wire_cancellations(broker, live, open_trades, cancel)
    alert = await alert_for(oms)

    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22, 33), keep_perm_id=11
    )

    if change in {"submit", "presubmit"}:
        assert "were confirmed" in result
        assert broker.sent == [22, 33]
        assert [row["result"] for row in audit(tmp_path)] == ["authorized", "confirmed"]
        assert not oms.kill_switch.tripped
    elif stage == "send":
        assert "changed before cancellation" in result
        assert broker.sent == []
        assert [row["result"] for row in audit(tmp_path)] == ["authorized", "refused"]
        assert not oms.kill_switch.tripped
    else:
        assert "changed after an earlier cancellation was sent" in result
        assert broker.sent == [22]
        assert [row["result"] for row in audit(tmp_path)] == ["authorized", "uncertain"]
        assert oms.kill_switch.tripped


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arrival_after", "extra_group", "selected", "missing_wire_terms"),
    [
        (1, "", (22, 33), False),
        (1, "extra", (22, 33), False),
        (2, "", (22, 33, 44), False),
        (1, "", (22, 33), True),
    ],
    ids=["unrelated-stop", "oca-peer", "extra-stop-before-third-send", "missing-wire-terms"],
)
async def test_later_cancel_refuses_a_new_stop_in_projected_book(
    tmp_path, arrival_after, extra_group, selected, missing_wire_terms
):
    oms, broker = make_oms(tmp_path)
    live = [wire_sell(11), wire_sell(22, group="extra")]
    live.extend(wire_sell(perm_id, kind="LMT", group="extra") for perm_id in selected[1:])

    def cancel(order):
        trade = next(trade for trade in live if trade.order is order)
        broker.sent.append(order.permId)
        live.remove(trade)
        broker.cancelled.append(replace(from_ib_open_order(trade), status="Cancelled"))
        if len(broker.sent) == arrival_after:
            live.append(wire_sell(55, group=extra_group))

    adapter = use_wire_cancellations(broker, live, lambda: live, cancel)
    if missing_wire_terms:
        adapter._wire_order_terms = {
            (trade.order.clientId, trade.order.orderId, trade.order.permId): (
                trade.order,
                trade.contract,
                trade.orderStatus.status,
            )
            for trade in live
        }
    alert = await alert_for(oms)

    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=selected, keep_perm_id=11
    )

    assert broker.sent == list(selected[:arrival_after])
    assert "The order book changed after an earlier cancellation was sent." in result
    assert [row["result"] for row in audit(tmp_path)] == ["authorized", "uncertain"]
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["replacement", "duplicate", "earlier-alias", "later-alias"])
async def test_later_cancel_requires_unambiguous_selected_identity(tmp_path, conflict):
    oms, broker = make_oms(tmp_path)
    first = wire_sell(22, group="extra")
    live = [wire_sell(11), first, wire_sell(33, kind="LMT", group="extra")]
    selected = (22, 33, 44) if conflict == "later-alias" else (22, 33)
    if conflict == "later-alias":
        live.append(wire_sell(44, kind="LMT", group="extra"))

    def cancel(order):
        broker.sent.append(order.permId)
        trade = next(trade for trade in live if trade.order is order)
        if order is not first.order or conflict == "replacement":
            live.remove(trade)
            broker.cancelled.append(replace(from_ib_open_order(trade), status="Cancelled"))
        else:
            first.orderStatus.status = "PendingCancel"
        if order is not first.order:
            return
        if conflict == "duplicate":
            live.append(replace(first))
        else:
            alias = wire_sell(44 if conflict == "later-alias" else 22, group="extra")
            alias.order.clientId = 8
            alias.order.orderId = 999
            alias.order.orderRef = "unselected"
            live.append(alias)

    use_wire_cancellations(broker, live, lambda: live, cancel)
    alert = await alert_for(oms)
    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=selected, keep_perm_id=11
    )

    assert broker.sent == [22]
    assert "The order book changed after an earlier cancellation was sent." in result
    assert [row["result"] for row in audit(tmp_path)] == ["authorized", "uncertain"]
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier_status", ["PendingCancel", "Submitted"])
@pytest.mark.parametrize("retained_status", ["Submitted", "PreSubmitted"])
async def test_later_cancel_accepts_a_selected_order_still_visible_and_keeper_status_flip(
    tmp_path, earlier_status, retained_status
):
    oms, broker = make_oms(tmp_path)
    kept = wire_sell(11, status=retained_status)
    earlier = wire_sell(22, group="extra")
    live = [kept, earlier, wire_sell(33, kind="LMT", group="extra")]

    def cancel(order):
        broker.sent.append(order.permId)
        if order is earlier.order:
            earlier.orderStatus.status = earlier_status
            kept.orderStatus.status = (
                "PreSubmitted" if retained_status == "Submitted" else "Submitted"
            )
            return
        assert earlier in live
        assert earlier.orderStatus.status == earlier_status
        for trade in (earlier, next(trade for trade in live if trade.order is order)):
            live.remove(trade)
            broker.cancelled.append(replace(from_ib_open_order(trade), status="Cancelled"))

    use_wire_cancellations(broker, live, lambda: live, cancel)
    alert = await alert_for(oms)

    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22, 33), keep_perm_id=11
    )

    assert broker.sent == [22, 33]
    assert "were confirmed" in result
    assert [row["result"] for row in audit(tmp_path)] == ["authorized", "confirmed"]
    assert not oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_second_remaining_sell_stop_appearing_after_preview_is_refused(tmp_path):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    # Keep the total under the quantity tolerance so the one-stop check decides.
    broker.orders.append(stop(33, 0.0000005))

    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22,), keep_perm_id=11
    )

    assert "exactly one covering stop" in result
    assert broker.sent == []
    assert [row["result"] for row in audit(tmp_path)] == ["refused"]
    assert not oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_partial_multi_order_completion_trips_and_recheck_never_resends(tmp_path):
    oms, broker = make_oms(tmp_path)
    broker.orders[1] = replace(broker.orders[1], oca_group="extra")
    broker.orders.append(replace(stop(33), order_type="LMT", oca_group="extra", limit_price=110))
    broker.incomplete = {33}
    alert = await alert_for(oms)
    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22, 33), keep_perm_id=11
    )
    assert "could not confirm" in result.lower()
    assert oms.kill_switch.tripped
    assert audit(tmp_path)[-1]["result"] == "uncertain"
    assert broker.sent == [22, 33]
    broker.cancelled.append(replace(broker.orders.pop(), status="Cancelled"))
    alert = oms.duplicate_stop_alerts()[0]
    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22, 33), keep_perm_id=11, recheck=True
    )
    assert "confirmed" in result.lower()
    assert broker.sent == [22, 33]


@pytest.mark.asyncio
async def test_a_working_parent_is_never_cancelled(tmp_path):
    oms, broker = make_oms(tmp_path)
    broker.orders.append(replace(stop(33), order_type="LMT", parent_perm_id=22))
    alert = await alert_for(oms)
    result = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_ids=(22, 33), keep_perm_id=11
    )
    assert "parent" in result.lower()
    assert broker.sent == []


@pytest.mark.asyncio
async def test_later_quarantine_release_uses_completed_holding_for_other_sell_risk(tmp_path):
    oms, broker = make_oms(tmp_path)
    await alert_for(oms)
    broker.orders.pop()
    await oms.check_resting_orders()
    assert not oms.duplicate_stop_alerts()
    broker.orders.append(replace(stop(33), order_type="LMT", limit_price=110))
    completed = list(broker.holdings)

    async def cached_higher_holding():
        return [replace(completed[0], quantity=20)]

    broker.positions = cached_higher_holding
    await oms.check_resting_orders()
    assert oms.resting_order_anomalies.get("AAA.AX")
    assert audit(tmp_path)[-1]["result"] != "quarantine-cleared"


@pytest.mark.asyncio
@pytest.mark.parametrize("price", [1, None])
async def test_repriced_or_missing_trigger_on_keeper_is_refused(tmp_path, price):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    broker.orders[0] = replace(broker.orders[0], stop_price=price)
    await oms.resolve_duplicate_stop(alert, operator="DS", cancel_perm_id=22, keep_perm_id=11)
    assert broker.sent == []
    assert oms.duplicate_stop_alerts()


@pytest.mark.asyncio
async def test_ambiguous_open_order_never_uses_completed_order_as_substitute(tmp_path):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    broker.complete_cancel = False
    await oms.resolve_duplicate_stop(alert, operator="DS", cancel_perm_id=22, keep_perm_id=11)
    selected = broker.orders[-1]
    broker.orders.append(selected)
    broker.cancelled.append(replace(selected, status="Cancelled"))
    result = await oms.resolve_duplicate_stop(
        alert,
        operator="DS",
        cancel_perm_id=22,
        keep_perm_id=11,
        recheck=True,
    )
    assert "could not confirm" in result.lower()
    assert audit(tmp_path)[-1]["result"] == "uncertain"
    assert broker.sent == [22]


@pytest.mark.asyncio
@pytest.mark.parametrize("completion", [None, 3, 0])
async def test_terminal_without_zero_fill_proof_cannot_confirm_even_if_holding_matches(
    tmp_path, completion
):
    oms, broker = make_oms(tmp_path)
    alert = await alert_for(oms)
    broker.complete_cancel = False

    async def cancel(selected, retained, session):
        broker.sent.extend(order.perm_id for order in selected)
        for order in selected:
            broker.orders.remove(order)
            # The completed position still shows the old size, e.g. after an offsetting fill.
            broker.orders.append(replace(order, status="Cancelled", filled_quantity=None))
            broker.cancelled.append(replace(order, status="Cancelled", filled_quantity=completion))

    broker.cancel_selected_orders = cancel
    message = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_id=22, keep_perm_id=11
    )
    if completion == 0:
        assert "confirmed" in message.lower()
        assert audit(tmp_path)[-1]["result"] == "confirmed"
        assert not oms.kill_switch.tripped
    else:
        assert "could not confirm" in message.lower()
        assert audit(tmp_path)[-1]["result"] == "uncertain"
        assert oms.kill_switch.tripped
    assert broker.sent == [22]


@pytest.mark.asyncio
async def test_closed_in_prior_session_can_clear_alert_with_omitted_position_after_reconnect(
    tmp_path,
):
    oms, broker = make_oms(tmp_path)
    await alert_for(oms)

    broker.session += 1
    broker.orders.clear()
    broker.holdings.clear()
    await oms.check_resting_orders()

    assert not oms.duplicate_stop_alerts()
    assert oms.resting_order_anomalies.get("AAA.AX")
    result = audit(tmp_path)[-1]
    assert result["result"] == "condition-cleared-no-working-sells"
    assert result["after"]["session"] == broker.session
    assert result["after"]["holding"] is None
    await oms.check_resting_orders()
    assert not oms.resting_order_anomalies.get("AAA.AX")
    assert broker.sent == []


@pytest.mark.asyncio
async def test_omission_cannot_clear_alert_with_a_remaining_sell_target(tmp_path):
    oms, broker = make_oms(tmp_path)
    await alert_for(oms)
    broker.session += 1
    broker.holdings.clear()
    broker.orders[:] = [replace(stop(22), order_type="LMT", limit_price=110)]
    await oms.check_resting_orders()
    assert oms.duplicate_stop_alerts()
    assert broker.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [False, True])
async def test_binding_reconfirms_the_entire_visible_manual_scope(tmp_path, drift):
    oms, broker = make_oms(tmp_path)
    existing = replace(stop(22), owner_client_id=0, broker_order_id=0)
    extra = replace(stop(33), owner_client_id=0, broker_order_id=0, symbol="BBB.AX", con_id=456)
    broker.orders = [stop(11), existing, extra]

    async def preview():
        return tuple(order for order in broker.orders if not order.broker_order_id)

    async def bind(approved, authorize):
        if approved != await preview():
            raise ValueError("Binding inventory changed")
        authorize()
        return tuple(replace(order, broker_order_id=-order.perm_id) for order in approved)

    broker.preview_manual_binding = preview
    broker.bind_manual_orders = bind
    alert = await alert_for(oms)
    shown = await oms.preview_manual_stop_binding(alert)
    assert {row.perm_id for row in shown} == {22, 33}
    assert not audit(tmp_path)
    if drift:
        broker.orders.append(replace(extra, perm_id=44))
    result = await oms.confirm_manual_stop_binding(alert, shown, operator="DS")
    assert ("changed" if drift else "bound") in result.lower()
    assert broker.sent == []
    rows = audit(tmp_path)
    if drift:
        assert [row["result"] for row in rows] == ["binding-refused"]
    else:
        assert [row["result"] for row in rows] == ["binding-authorized", "binding-confirmed"]
        assert {row["perm_id"] for row in rows[-1]["after"]} == {22, 33}
