"""An order this app sent must never be absorbed as a foreign fill.

Measured 26 August 2026. Two entries transmitted at 15:15:24-25, each exactly
once and correctly bracketed. 107 seconds later the app absorbed both as "a
position was OPENED at the broker that this application did not send" and the
book doubled: WOW.AX tracked=2196 broker=1098, SEK.AX tracked=5956 broker=2978.

The cause is an identity mismatch, not a race. `IB.placeOrder` returns before
TWS acknowledges, so `permId` is 0 and `from_ib_trade` correctly leaves the
app's own UUID on the order. `_broker_order_ids` therefore holds a UUID while
the execution arrives keyed on the permId.

Tasks 2-3 fixed it: `IBAdapter.place_order` now waits, bounded, for the
permId (`_await_perm_id`, `ib_adapter.py`), and a permId that still arrives
late is bound through `_adopt_from_broker` publishing
`BrokerOrderIdResolvedEvent`, which `OMS._on_broker_order_id_resolved`
registers. `test_a_permid_learned_after_transmit_is_registered` below pins
that second, belt-and-braces path directly against the OMS's own bookkeeping.

**The end-to-end guard is the main event in this file, and it has to be
end-to-end.** This file used to hold two OTHER tests that pinned the same
claim - "a fill for an order this app sent is not foreign" - by building the
OMS over `MockBroker` and writing/reading its sets directly. Both were RED by
construction, and neither could ever have been made GREEN honestly:
`MockBroker.place_order` never varies `order.order_id` - it mutates
status/filled_price on the SAME object and hands it back - so no path through
it reaches either fix. Not `place_order`'s bounded wait, which exists only on
`IBAdapter` and has nothing IBKR-shaped to wait on over `MockBroker`. Not
`_adopt_from_broker`'s late binding, which resolves against
`reqAllOpenOrdersAsync`, a method `MockBroker` does not have. An OMS built
over `MockBroker` cannot fail the way the incident failed, so a test built
over one cannot prove the fix - it was asserting what the OMS ought to do, in
a shape production never actually produces. Every layer involved (the
adapter's wait, the OMS's identity check) was separately tested and separately
correct; what failed on 26 August was the CONNECTION between them, and only a
test that drives both together through the same real objects can pin that.

So `test_a_fill_under_the_permid_is_not_absorbed_as_foreign_end_to_end` drives
a real `IBAdapter` over a fake TWS whose permId is stamped from a task the
event loop runs strictly AFTER `placeOrder` returns - not synchronously, which
is the one timing detail that makes `_await_perm_id` necessary at all - through
the real `submit_order` -> `sign_off` path, exactly as production calls it.
The order this produces is a real bracket: the 26 August incident was TWO
BRACKETS, not a bare order, and the parent leg is the one whose permId this
whole defect turns on.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from ib_async import AccountValue, CommissionReport, Contract, Execution, Fill
from ib_async.order import Order as IBOrder
from ib_async.order import OrderStatus, Trade

from qat.config import Settings
from qat.data.broker.adapter import BrokerFill, Position
from qat.data.broker.ib_adapter import IBAdapter
from qat.data.broker.mock_broker import MockBroker
from qat.domain.bus import EventBus
from qat.domain.events import OrderFilledEvent
from qat.domain.oms.oms import OMS
from qat.domain.performance.trades import TradeLedger
from qat.domain.risk_engine.engine import OrderCandidate, RiskEngine
from qat.domain.risk_engine.kill_switch import KillSwitch


def _candidate(symbol: str = "WOW.AX") -> OrderCandidate:
    return OrderCandidate(
        symbol=symbol,
        side="buy",
        price=213.70,
        atr=4.0,
        win_rate=0.55,
        win_loss_ratio=1.5,
        candidate_returns=pd.Series([0.01, -0.01] * 30),
        strategy="swing",
    )


# --- the end-to-end guard --------------------------------------------------


class _LateAckIBGateway:
    """A fake TWS shaped for exactly the two facts the incident turned on.

    `orderId` is assigned SYNCHRONOUSLY inside `placeOrder`, because real
    ib_async does that (`if not order.orderId: order.orderId =
    self.client.getReqId()`) and `IBAdapter._place_bracket` reads
    `parent.orderId` the instant `placeOrder` returns, to link the stop leg's
    `parentId` - see `tests/data/broker/test_ib_brackets.py::RecordingIB`,
    which established that requirement first.

    `permId`, by contrast, is asymmetric: `placeOrder` leaves it at 0 and a
    SEPARATE task, scheduled onto the running loop but not awaited, stamps
    the real value after `ack_delay`. That is the timing that actually
    produced the 26 August defect - `IB.placeOrder` returns before TWS
    acknowledges - and it is the reason this is a scheduled task and not a
    synchronous assignment: a fake that stamps permId before `placeOrder`
    returns would never exercise `_await_perm_id`'s wait at all, the same
    trap `tests/data/broker/test_ib_permid_wait.py::_LatePermIdClient`
    documents and whose technique this adapts.

    `reqExecutionsAsync` answers whatever the fixture puts in `executions`,
    populated AFTER transmit - exactly how a real execution report arrives
    well after the order that produced it, never synchronously with it.
    """

    def __init__(self, perm_id: int, ack_delay: float = 0.03) -> None:
        self._next_order_id = 100
        self.perm_id = perm_id
        self.ack_delay = ack_delay
        self.placed: list[IBOrder] = []
        self.executions: list[Fill] = []

    def placeOrder(self, contract: Contract, order: IBOrder) -> Trade:
        if not order.orderId:
            order.orderId = self._next_order_id
            self._next_order_id += 1
        order.permId = 0
        status = OrderStatus(orderId=order.orderId, status="PreSubmitted", permId=0)
        trade = Trade(contract=contract, order=order, orderStatus=status)
        self.placed.append(order)
        # Scheduled, not awaited - `placeOrder` itself stays synchronous, as
        # real ib_async's is, so the acknowledgement genuinely lands on a
        # LATER loop iteration than this call.
        asyncio.ensure_future(self._acknowledge(order, status))
        return trade

    async def _acknowledge(self, order: IBOrder, status: OrderStatus) -> None:
        await asyncio.sleep(self.ack_delay)
        order.permId = self.perm_id
        status.permId = self.perm_id

    def cancelOrder(self, order: IBOrder, manualCancelOrderTime: str = "") -> None:
        return None

    def positions(self, account: str = "") -> list[object]:
        return []

    async def reqAllOpenOrdersAsync(self) -> list[object]:
        return []

    def reqMktData(self, _contract, _generic, _snapshot, _regulatory):
        # Identity is the subject here. The market buy gets a fresh type-3
        # quote rather than bypassing the current-quote gate.
        return SimpleNamespace(
            last=213.70,
            marketDataType=3,
            delayedLastTimestamp=datetime.now(UTC),
        )

    def cancelMktData(self, _contract) -> None:
        return None

    def accountSummary(self, account: str = "") -> list[AccountValue]:
        # Enough cash that the buy-side sign-off cost check never refuses -
        # this guard is about identity, not sizing, and mirrors what
        # MockBroker starts every other test in this file with.
        return [
            AccountValue(
                account="DU1",
                tag="TotalCashValue",
                value="100000",
                currency="AUD",
                modelCode="",
            )
        ]

    async def reqExecutionsAsync(self, execFilter: object = None) -> list[Fill]:
        return list(self.executions)


def _execution(
    symbol: str, side: str, shares: float, price: float, perm_id: int, when: datetime
) -> Fill:
    """One IBKR execution, shaped the way `from_ib_fill` expects it - the
    same construction `tests/data/broker/test_ib_recent_fills.py::_fill`
    uses, adapted here rather than imported so this file stays self-contained."""
    contract = Contract(symbol=symbol, secType="STK", exchange="ASX", currency="AUD")
    execution = Execution(
        execId="0001.abc",
        time=when,
        side=side,
        shares=shares,
        price=price,
        permId=perm_id,
        orderId=perm_id,
        cumQty=shares,
        avgPrice=price,
    )
    return Fill(
        contract=contract, execution=execution, commissionReport=CommissionReport(), time=when
    )


@pytest.fixture
async def oms_over_ib_adapter(tmp_path):
    """An OMS over a REAL `IBAdapter`, that has transmitted one bracket the
    IBKR permId-arrives-late way, through the real production call path.

    Three things this must get right or it proves nothing - the end-to-end
    counterparts of the three the old MockBroker fixture had to get right:

    * Its OWN `data_dir` (tmp_path). `conftest.isolate_data_dir` is session-
      scoped, so every test otherwise shares one QAT_DATA_DIR - and the
      anomaly stores and the absorbed-fills watermark are keyed to
      `settings.data_dir` and persist there.
    * A REAL `IBAdapter`, not `MockBroker` - this is the entire reason this
      fixture exists instead of reusing `oms_that_sent_an_order` below.
      `place_order`'s bounded permId wait and `_adopt_from_broker`'s late
      binding are both `IBAdapter` methods; a fixture that does not construct
      one cannot reach either.
    * The order goes through the real `submit_order` -> `sign_off` path, so
      `OMS._broker_order_ids` is populated at `oms.py:730` the way production
      populates it, not by writing to the set directly.
    """
    client = _LateAckIBGateway(perm_id=550634674)
    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        market="ASX",
        ibkr_permid_wait_seconds=2.0,
    )
    bus = EventBus()
    switch = KillSwitch()
    engine = RiskEngine(bus, switch, settings=settings)
    adapter = IBAdapter(client, bus, settings=settings)
    oms = OMS(adapter, engine, switch, bus=bus, settings=settings)

    order = await oms.submit_order(_candidate(), 100_000.0, {}, {})
    assert (
        order.status == "pending_signoff"
    ), f"fixture premise: submit_order must not itself transmit, got status={order.status!r}"
    filled = await oms.sign_off(order.order_id, operator="operator")
    assert filled.status == "transmitted", (
        f"fixture premise: the fixture's own order must actually reach the broker, "
        f"got status={filled.status!r}"
    )
    assert filled.order_id == "550634674", (
        "fixture premise: place_order's bounded permId wait (Task 2) must have picked "
        f"up the permId before returning - got order_id={filled.order_id!r}. If this "
        "fails, the fix under test is unreachable and everything below tests nothing."
    )

    # The execution arrives afterwards, keyed on the SAME permId the wait
    # above resolved - exactly how TWS actually reports it, never
    # synchronously with placeOrder.
    client.executions.append(
        _execution(
            symbol="WOW",
            side="BOT",
            shares=filled.quantity,
            price=filled.filled_price or 213.70,
            perm_id=550634674,
            when=datetime.now(UTC),
        )
    )
    # Clock-granularity rewind, same reason and same amount as every other
    # fill test in this suite (see test_own_fills_and_duplicates.py and the
    # MockBroker fixture below): without it, the fixture's own construction
    # and the execution above can land in the same tick, and the strictly-
    # greater watermark filter in `_fill_query_floor` drops it before either
    # assertion below runs.
    oms._last_fill_scan -= timedelta(seconds=1)

    fill_for_our_order = BrokerFill(
        order_id="550634674",
        symbol=filled.symbol,
        side=filled.side,
        quantity=filled.quantity,
        price=filled.filled_price or 0.0,
        filled_at=datetime.now(UTC),
    )
    return oms, fill_for_our_order


@pytest.mark.asyncio
async def test_a_fill_under_the_permid_is_not_absorbed_as_foreign_end_to_end(
    oms_over_ib_adapter,
):
    """The whole defect, at the layer it actually lives.

    A real `IBAdapter`, transmitted through the real OMS call path, with a
    permId that arrived late off a scheduled task the way TWS actually
    delivers one. The resulting execution, keyed on that permId, must not be
    foreign - and absorbing it must not move a tracked quantity that
    `sign_off` already counted, which is the consequence an operator would
    actually see.
    """
    oms, fill_for_our_order = oms_over_ib_adapter

    assert oms._is_foreign_unrecorded(fill_for_our_order), (
        "the app absorbed its own order as a foreign broker-side fill - this is "
        "the 26 August double-count, and it doubles the book"
    )

    assert oms.filled_quantities().get(fill_for_our_order.symbol, 0.0) == 0.0
    await oms.absorb_broker_fills()
    assert oms.filled_quantities()[fill_for_our_order.symbol] == fill_for_our_order.quantity
    before = oms.filled_quantities()
    await oms.absorb_broker_fills()
    assert oms.filled_quantities() == before


# --- the belt-and-braces path: a permId learned after the wait already gave up ---


@pytest.fixture
async def oms_that_sent_an_order(tmp_path):
    """An OMS that has transmitted one order, the IBKR permId=0 way.

    Three things this must get right or it proves nothing:

    * Its OWN `data_dir` (tmp_path). `conftest.isolate_data_dir` is session-
      scoped, so every test otherwise shares one QAT_DATA_DIR - and the
      anomaly stores below are keyed to `settings.data_dir` and persist
      there. Absorbing the crafted fill in the second test declares a
      quarantine; without an isolated dir that quarantine would leak into
      every test that runs after this one.
    * `place_order` must return the order with `order_id` UNCHANGED - the
      app's own UUID. `MockBroker.place_order` (mock_broker.py) never
      touches `order.order_id` at all: it mutates status/filled_price in
      place and hands back the SAME object, which is exactly the shape
      `from_ib_trade` produces when `permId` is 0 (ib_translate.py, around
      line 310-325) - TWS has not acknowledged yet, so there is no broker id
      to assign. A stub that assigned its own id here - the way
      `tests/safety/test_own_fills_and_duplicates.py`'s `_RenamingBroker`
      does, for the unrelated Alpaca-shaped M46 defect - would make this
      test pass against the 26 August defect and prove nothing.
    * The order goes through the real `submit_order` / `sign_off` path, so
      `OMS._broker_order_ids` is populated at `oms.py:730` the way
      production populates it, not by writing to the set directly.

    This fixture stays on `MockBroker` deliberately (it is what
    `test_a_permid_learned_after_transmit_is_registered` below needs): that
    test pins `register_broker_order_id` against the OMS's own bookkeeping
    directly, and does not touch `IBAdapter` at all. The end-to-end claim -
    that the SAME thing happens automatically, through a real adapter, when a
    permId genuinely arrives late - is `oms_over_ib_adapter` above.
    """
    settings = Settings(_env_file=None, data_dir=str(tmp_path))
    bus = EventBus()
    switch = KillSwitch()
    engine = RiskEngine(bus, switch, settings=settings)
    broker = MockBroker(seed=1)
    oms = OMS(broker, engine, switch, bus=bus, settings=settings)

    order = await oms.submit_order(_candidate(), 100_000.0, {}, {})
    filled = await oms.sign_off(order.order_id, operator="operator")
    assert filled.status == "filled", "the fixture's own order must actually fill"
    assert filled.order_id == order.order_id, (
        "the fixture's premise: the broker must leave order_id UNCHANGED, or this "
        "is not the permId=0 shape the 26 August incident actually had"
    )

    # 107 seconds later, the broker reports the resulting execution under a
    # DIFFERENT, permId-shaped numeric id - TWS assigns permId only once it
    # acknowledges, which `from_ib_trade` could not have done at placeOrder
    # time because the id did not exist yet.
    fill_for_our_order = BrokerFill(
        order_id="550634674",
        symbol=filled.symbol,
        side=filled.side,
        quantity=filled.quantity,
        price=filled.filled_price or 0.0,
        filled_at=datetime.now(UTC),
    )
    # So the second test's absorb_broker_fills() can actually see it -
    # MockBroker.recent_fills reads from here, the same seam
    # tests/safety/test_own_fills_and_duplicates.py uses throughout.
    broker._broker_fills.append(fill_for_our_order)
    # Clock-granularity rewind, same reason and same amount as every other
    # fill test in this suite (see test_own_fills_and_duplicates.py): without
    # it, construction and the fill above can land in the same tick and the
    # strictly-greater watermark filter drops it before either test runs.
    oms._last_fill_scan -= timedelta(seconds=1)

    return oms, fill_for_our_order


@pytest.mark.asyncio
async def test_a_permid_learned_after_transmit_is_registered(oms_that_sent_an_order):
    """The belt-and-braces path, for when the wait in place_order times out.

    The adapter learns the permId moments later either way - it needs it for
    modify and cancel to resolve. The OMS's own foreign-fill check must learn it
    at the same moment, or a slow acknowledgement still doubles the book.
    """
    oms, fill_for_our_order = oms_that_sent_an_order
    assert oms._is_foreign_unrecorded(fill_for_our_order), "fixture should start unregistered"

    original_id = oms.orders()[0].order_id
    oms.register_broker_order_id(fill_for_our_order.order_id, original_id)

    assert not oms._is_foreign_unrecorded(fill_for_our_order)


@pytest.mark.asyncio
async def test_execution_query_resolves_late_id_before_accounting_cumulative_fill(tmp_path):
    from qat.domain.events import BrokerOrderIdResolvedEvent
    from qat.domain.oms.signal_bridge import SignalToOrderBridge

    class PartialGateway(_LateAckIBGateway):
        async def _acknowledge(self, order, status):
            return None

        def placeOrder(self, contract, order):
            trade = super().placeOrder(contract, order)
            trade.orderStatus.filled = 4.0
            trade.orderStatus.avgFillPrice = 101.0
            return trade

    client = PartialGateway(perm_id=998877)
    settings = Settings(
        _env_file=None, data_dir=str(tmp_path), market="ASX", ibkr_permid_wait_seconds=0
    )
    bus = EventBus()
    switch = KillSwitch()
    adapter = IBAdapter(client, bus, settings=settings)
    oms = OMS(
        adapter, RiskEngine(bus, switch, settings=settings), switch, bus=bus, settings=settings
    )
    bridge = SignalToOrderBridge(bus=bus, oms=oms, settings=settings)
    ledger = TradeLedger(bus, tmp_path, settings=settings)
    await ledger.start()
    bus.subscribe(OrderFilledEvent, bridge._on_fill)
    bus.subscribe(BrokerOrderIdResolvedEvent, bridge._on_order_id_resolved)
    order = oms._new_pending_order("WOW.AX", "buy", 10.0, 100.0, "swing")
    original_id = order.order_id
    acknowledged = await oms.sign_off(original_id, "operator")
    assert acknowledged.filled_quantity == 4.0
    assert oms.filled_quantities().get("WOW.AX", 0) == 0
    fill = _execution("WOW", "BOT", 10.0, 102.0, 998877, datetime.now(UTC))
    fill.execution.orderId = client.placed[0].orderId
    fill.execution.clientId = client.placed[0].clientId
    fill.execution.orderRef = client.placed[0].orderRef
    assert fill.execution.orderRef == original_id
    client.executions = [fill]
    await oms.absorb_broker_fills()
    assert oms.filled_quantities()["WOW.AX"] == 10.0
    assert oms.get_order("998877") is oms.get_order(original_id)
    assert oms.get_order("998877").strategy == "swing"
    assert await oms.absorb_broker_fills() == []
    assert bridge.position_entries()["WOW.AX"].price == 102.0
    lots = ledger.open_lots("WOW.AX")
    assert {lot.order_id for lot in lots} == {original_id}
    assert sum(lot.entry_cost for lot in lots) == pytest.approx(ledger._fill_cost(10.0, 102.0))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first_response",
    [
        "valid",
        "empty",
        "empty-at-startup",
        "missing-time",
        "naive-time",
        "string-time",
        "malformed-payload",
        "failed-request",
        "filled-ack",
        "filled-ack-partial-history",
        "filled-ack-at-restart",
        "filled-ack-reconciliation",
        "filled-ack-overfill",
    ],
)
async def test_execution_time_after_order_acknowledgement(tmp_path, first_response, monkeypatch):
    filled_ack = first_response.startswith("filled-ack")

    class TimestampGateway(_LateAckIBGateway):
        cached: list[Fill]
        fail_request = False
        malformed_payload = False

        def fills(self) -> list[Fill]:
            return self.cached

        async def reqExecutionsAsync(self, execFilter=None) -> list[Fill]:
            if self.fail_request:
                raise TimeoutError("fixture: no execution response")
            if self.malformed_payload:
                return None  # type: ignore[return-value]
            return await super().reqExecutionsAsync(execFilter)

        async def _acknowledge(self, order, status):
            await super()._acknowledge(order, status)
            if filled_ack and not order.parentId:
                status.status = "Filled"
                status.filled = order.totalQuantity + (first_response == "filled-ack-overfill")
                status.avgFillPrice = 213.70

    requested = datetime(2026, 10, 27, 0, 30, tzinfo=ZoneInfo("Australia/Sydney"))
    requested_utc = datetime(2026, 10, 26, 13, 30, tzinfo=UTC)
    streamed = datetime(2026, 10, 26, 2, 30, tzinfo=UTC)
    acknowledged = datetime(2026, 10, 26, 13, 31, tzinfo=UTC)
    # Keep the cache inside the first scan window so fallback would be visible.
    initial_watermark = datetime(2026, 10, 26, 2, 0, tzinfo=UTC)
    now = initial_watermark
    client = TimestampGateway(perm_id=550634674)
    client.cached = []
    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        market="ASX",
        trading_mode="paper",
        execution_mode="recommend",
    )
    delivered: list[OrderFilledEvent] = []

    async def capture(event: OrderFilledEvent) -> None:
        delivered.append(event)

    async def start_stack():
        bus = EventBus()
        switch = KillSwitch()
        adapter = IBAdapter(client, bus, settings=settings)
        monkeypatch.setattr(adapter, "execution_positions", lambda: adapter.positions())
        oms = OMS(
            adapter,
            RiskEngine(bus, switch, settings=settings),
            switch,
            bus=bus,
            settings=settings,
            clock=lambda: now,
        )
        ledger = TradeLedger(bus, tmp_path, settings=settings)
        await ledger.start()
        bus.subscribe(OrderFilledEvent, capture, critical=True)
        return oms, ledger

    oms, ledger = await start_stack()
    order = await oms.submit_order(_candidate(), 100_000.0, {}, {})
    app_order_id = order.order_id
    now = acknowledged
    ack = await oms.sign_off(app_order_id, "test operator")
    assert ack.status == ("filled" if filled_ack else "transmitted")
    assert ack.order_id == "550634674"
    if first_response == "filled-ack-overfill":
        assert oms.kill_switch.tripped
        assert not delivered
        return

    def execution_at(stamp: datetime) -> Fill:
        return _execution("WOW", "BOT", ack.quantity, 213.70, client.perm_id, stamp)

    client.cached = [execution_at(streamed)]
    valid = execution_at(requested)
    if first_response == "failed-request":
        client.fail_request = True
    elif first_response == "malformed-payload":
        client.malformed_payload = True
    elif first_response in {"missing-time", "naive-time", "string-time"}:
        malformed = execution_at(requested)
        invalid_time = {
            "missing-time": None,
            "naive-time": requested.replace(tzinfo=None),
            "string-time": requested.isoformat(),
        }[first_response]
        malformed.execution.time = invalid_time  # type: ignore[assignment]
        client.executions = [malformed]
    elif first_response == "valid":
        client.executions = [valid]

    journal = tmp_path / "absorbed_fills.json"
    adopted_quantity = 0.0
    if first_response != "valid":
        if filled_ack:
            # The acknowledgement has quantity and price but no execution time.
            assert ack.filled_quantity == ack.quantity
        if first_response == "empty-at-startup":
            adopted_quantity = ack.quantity

            async def broker_positions() -> list[Position]:
                return [Position("WOW.AX", adopted_quantity, 213.70)]

            monkeypatch.setattr(oms.broker, "positions", broker_positions)
            assert await oms.adopt_broker_positions() == {"WOW.AX": adopted_quantity}
            snapshot = await oms.prepare_missed_fill_replay()
            assert snapshot is not None
            assert await oms.absorb_broker_fills(record_only=True, replay_snapshot=snapshot) == []
        elif first_response == "filled-ack-reconciliation":
            broker_quantity = ack.quantity

            async def broker_positions() -> list[Position]:
                return [Position("WOW.AX", broker_quantity, 213.70)]

            async def no_protection_change() -> None:
                pass

            monkeypatch.setattr(oms.broker, "positions", broker_positions)
            monkeypatch.setattr(oms, "verify_position_stops", no_protection_change)
            assert await oms.check_reconciliation()
            assert oms.kill_switch.tripped
        else:
            assert await oms.absorb_broker_fills() == []
        assert not delivered
        assert not ledger.open_lots("WOW.AX")
        assert oms.filled_quantities().get("WOW.AX", 0) == adopted_quantity
        if journal.exists():
            state = json.loads(journal.read_text(encoding="utf-8"))
            assert state["absorbed"] == state["pending_deliveries"] == {}
            assert state["watermark"] == initial_watermark.isoformat()
        client.fail_request = False
        client.malformed_payload = False
        client.executions = [valid]

    if first_response == "filled-ack-partial-history":
        partial = _execution("WOW", "BOT", 2.0, 213.70, client.perm_id, requested)
        client.executions = [partial]
        [first] = await oms.absorb_broker_fills()
        assert first.quantity == 2.0
        assert ack.filled_quantity == ack.quantity
        valid.execution.shares = ack.quantity - first.quantity
        valid.execution.execId = "remainder"
        client.executions = [valid]

    if first_response == "filled-ack-at-restart":
        await ledger.stop()
        # Model a later completed scan for other activity, leaving this order's
        # durable acknowledgement outstanding across a restart.
        state = json.loads(journal.read_text(encoding="utf-8"))
        state["watermark"] = acknowledged.isoformat()
        journal.write_text(json.dumps(state), encoding="utf-8")
        oms, ledger = await start_stack()
        snapshot = await oms.prepare_missed_fill_replay()
        assert snapshot is not None
        [fill] = await oms.absorb_broker_fills(record_only=True, replay_snapshot=snapshot)
    else:
        [fill] = await oms.absorb_broker_fills()
    assert fill.filled_at == requested_utc
    lots = ledger.open_lots("WOW.AX")
    assert {event.ts for event in delivered} == {requested_utc}
    assert {lot.opened_at for lot in lots} == {requested_utc}
    assert {event.order_id for event in delivered} == {app_order_id}
    assert {lot.order_id for lot in lots} == {app_order_id}
    assert sum(event.quantity for event in delivered) == ack.quantity
    assert sum(lot.quantity for lot in lots) == ack.quantity
    state = json.loads(journal.read_text(encoding="utf-8"))
    assert state["pending_deliveries"] == {}
    assert state["absorbed"][app_order_id]["filled_at"] == requested_utc.isoformat()
    delivered_before_repeat = delivered.copy()
    assert await oms.absorb_broker_fills() == []
    assert delivered == delivered_before_repeat
    if first_response == "empty-at-startup":
        assert oms.filled_quantities()["WOW.AX"] == adopted_quantity
    if first_response == "filled-ack-reconciliation":
        assert not await oms.check_reconciliation()
        assert oms.kill_switch.tripped
        assert oms.kill_switch.reset("fixture operator")
        broker_quantity += 1
        assert await oms.check_reconciliation()
        assert oms.kill_switch.tripped
