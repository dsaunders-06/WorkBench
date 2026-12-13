"""Tests IBAdapter's own logic (connection lifecycle, backoff reconnect,
heartbeat, safety gates) against a FakeIBClient - no real socket or IB
Gateway/TWS process involved. Translation correctness is covered
separately in test_ib_translate.py using real ib_async data classes."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from ib_async.order import OrderStatus, Trade

from qat.config import Settings
from qat.data.broker.adapter import Order
from qat.data.broker.ib_adapter import (
    _LIVE_PORTS,
    IBAdapter,
    LivePortInPaperModeError,
    LiveTradingNotConfirmedError,
    ReadOnlyModeError,
)
from qat.domain.bus import EventBus
from qat.domain.events import KillSwitchEvent


class _FakeTicker:
    bid = 99.0
    ask = 101.0
    last = 100.0


class FakeIBClient:
    def __init__(self, connect_should_fail: bool = False) -> None:
        self.connected = False
        self.connect_calls = 0
        self.connect_should_fail = connect_should_fail
        self.placed_orders: list[tuple[Any, Any]] = []
        self.cancelled_orders: list[Any] = []

    def isConnected(self) -> bool:
        return self.connected

    async def connectAsync(
        self,
        host: str,
        port: int,
        clientId: int,
        timeout: float = 4.0,
        readonly: bool = False,
        **_kwargs: Any,
    ) -> None:
        self.connect_calls += 1
        if self.connect_should_fail:
            raise ConnectionError("simulated connect failure")
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def managedAccounts(self) -> list[str]:
        return ["DU_TEST"]

    async def reqCurrentTimeAsync(self) -> datetime:
        if not self.connected:
            raise ConnectionError("not connected")
        return datetime.now()

    def placeOrder(self, contract: Any, order: Any) -> Trade:
        self.placed_orders.append((contract, order))
        order_status = OrderStatus(
            status="Filled", avgFillPrice=100.0, filled=order.totalQuantity, remaining=0
        )
        return Trade(contract=contract, order=order, orderStatus=order_status)

    def cancelOrder(self, order: Any, manualCancelOrderTime: str = "") -> Trade | None:
        self.cancelled_orders.append(order)
        return None

    def positions(self, account: str = "") -> list[Any]:
        return []

    def accountSummary(self, account: str = "") -> list[Any]:
        return []

    async def reqHistoricalDataAsync(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    def reqMktData(
        self,
        contract: Any,
        genericTickList: str = "",
        snapshot: bool = False,
        regulatorySnapshot: bool = False,
    ) -> _FakeTicker:
        return _FakeTicker()

    async def reqTickersAsync(
        self, *contracts: Any, regulatorySnapshot: bool = False
    ) -> list[_FakeTicker]:
        """Item 37. `get_market_data` no longer calls `reqMktData` and then
        yields once - a single event-loop yield never gave IBKR time to deliver
        a tick, so the caller read `nan` on every field and the autonomy gate's
        price-drift check was skipped in silence. It now WAITS via
        `reqTickersAsync`, so the fake grows the same method."""
        return [self.reqMktData(c) for c in contracts]


def _candidate_order(symbol: str = "BHP.AX") -> Order:
    return Order(symbol=symbol, side="buy", quantity=10, order_id="order-1")


@pytest.mark.asyncio
async def test_connect_calls_client_connect_and_starts_heartbeat():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(
        client,
        bus,
        settings=Settings(_env_file=None, ibkr_account_id="DU_TEST"),
        heartbeat_interval_seconds=1000,
    )

    await adapter.connect()

    assert client.connect_calls == 1
    assert client.connected is True
    await adapter.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("accounts", [[], ["DU_OTHER"], ["DU_TEST", "DU_OTHER"]])
async def test_connect_refuses_any_managed_account_set_except_the_configured_one(accounts):
    client = FakeIBClient()
    client.managedAccounts = lambda: accounts  # type: ignore[method-assign]
    adapter = IBAdapter(
        client,
        EventBus(),
        settings=Settings(_env_file=None, ibkr_account_id="DU_TEST"),
        max_connect_attempts=1,
    )

    with pytest.raises(ValueError, match="managed account"):
        await adapter.connect()
    assert not client.connected


@pytest.mark.asyncio
async def test_connect_refuses_when_managed_account_source_is_missing():
    client = FakeIBClient()
    client.managedAccounts = None  # type: ignore[method-assign]
    adapter = IBAdapter(
        client,
        EventBus(),
        settings=Settings(_env_file=None, ibkr_account_id="DU_TEST"),
        max_connect_attempts=1,
    )

    with pytest.raises(ValueError, match="managed account"):
        await adapter.connect()
    assert not client.connected


@pytest.mark.asyncio
async def test_asx_trading_connection_requires_a_configured_account() -> None:
    client = FakeIBClient()
    adapter = IBAdapter(
        client,
        EventBus(),
        settings=Settings(_env_file=None, market="ASX", ibkr_account_id=""),
    )
    with pytest.raises(ValueError, match="configured IBKR account"):
        await adapter.connect()
    assert client.connect_calls == 0


def test_live_trading_without_confirmation_raises():
    client = FakeIBClient()
    bus = EventBus()
    settings = Settings(_env_file=None, trading_mode="live")

    with pytest.raises(LiveTradingNotConfirmedError):
        IBAdapter(client, bus, settings=settings, live_trading_confirmed=False)


def test_live_trading_with_explicit_confirmation_constructs():
    client = FakeIBClient()
    bus = EventBus()
    settings = Settings(_env_file=None, trading_mode="live")

    adapter = IBAdapter(client, bus, settings=settings, live_trading_confirmed=True)
    assert adapter is not None


@pytest.mark.asyncio
async def test_read_only_blocks_place_order():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(client, bus, settings=Settings(_env_file=None), read_only=True)

    with pytest.raises(ReadOnlyModeError):
        await adapter.place_order(_candidate_order())

    assert client.placed_orders == []


@pytest.mark.asyncio
async def test_read_only_blocks_cancel_order():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(client, bus, settings=Settings(_env_file=None), read_only=True)

    with pytest.raises(ReadOnlyModeError):
        await adapter.cancel_order("does-not-matter")


@pytest.mark.asyncio
async def test_place_order_fills_and_tracks_ib_order():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(client, bus, settings=Settings(_env_file=None))

    filled = await adapter.place_order(_candidate_order())

    assert filled.status == "filled"
    assert filled.filled_price == 100.0
    assert len(client.placed_orders) == 1


@pytest.mark.asyncio
async def test_cancel_order_calls_broker_cancel():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(client, bus, settings=Settings(_env_file=None))
    order = await adapter.place_order(_candidate_order())

    cancelled = await adapter.cancel_order(order.order_id)

    assert cancelled.status == "cancelled"
    assert len(client.cancelled_orders) == 1


@pytest.mark.asyncio
async def test_get_market_data_returns_bid_ask_last():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(client, bus, settings=Settings(_env_file=None))

    quote = await adapter.get_market_data("BHP.AX")

    assert quote == {"bid": 99.0, "ask": 101.0, "last": 100.0}


@pytest.mark.asyncio
async def test_reconnect_succeeds_within_backoff_budget():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(
        client,
        bus,
        settings=Settings(_env_file=None, ibkr_account_id="DU_TEST"),
        initial_backoff_seconds=0.001,
        max_backoff_seconds=0.01,
        max_reconnect_attempts=3,
    )
    await adapter.connect()
    client.connected = False

    await adapter._reconnect_with_backoff()

    assert client.connected is True
    assert client.connect_calls >= 2
    await adapter.disconnect()


@pytest.mark.asyncio
async def test_reconnect_exhausted_publishes_kill_switch_event():
    client = FakeIBClient(connect_should_fail=True)
    bus = EventBus()
    received: list[KillSwitchEvent] = []

    async def handler(event: KillSwitchEvent) -> None:
        received.append(event)

    bus.subscribe(KillSwitchEvent, handler)
    adapter = IBAdapter(
        client,
        bus,
        settings=Settings(_env_file=None),
        initial_backoff_seconds=0.001,
        max_backoff_seconds=0.01,
        max_reconnect_attempts=2,
    )

    await adapter._reconnect_with_backoff()

    assert len(received) == 1
    assert received[0].triggered_by == "ib-adapter"


@pytest.mark.asyncio
async def test_heartbeat_loop_triggers_reconnect_when_unhealthy():
    client = FakeIBClient()
    bus = EventBus()
    adapter = IBAdapter(
        client,
        bus,
        settings=Settings(_env_file=None, ibkr_account_id="DU_TEST"),
        heartbeat_interval_seconds=0.01,
        initial_backoff_seconds=0.001,
        max_backoff_seconds=0.01,
        max_reconnect_attempts=2,
    )
    await adapter.connect()
    client.connected = False

    await asyncio.sleep(0.1)

    assert client.connected is True
    await adapter.disconnect()


@pytest.mark.parametrize("live_port", sorted(_LIVE_PORTS))
def test_paper_mode_with_a_live_port_refuses_to_construct(live_port: int):
    """W1.4. This used to warn and then connect, which is the one direction
    that cannot be allowed to be a log line: `is_live` is `trading_mode ==
    "live"` and nothing else, so a paper claim against a live Gateway leaves
    the autonomy gate, promotion-evidence enforcement, the cost model and the
    mode banner all reading 'paper' while real orders are reachable."""
    client = FakeIBClient()
    bus = EventBus()
    settings = Settings(_env_file=None, trading_mode="paper", ibkr_port=live_port)

    with pytest.raises(LivePortInPaperModeError):
        IBAdapter(client, bus, settings=settings)


def test_the_port_refusal_says_which_ports_are_the_paper_ones():
    """An operator who has just been refused needs the fix in the message, not
    a trip to the source - the same argument M39's wording tests make."""
    client = FakeIBClient()
    bus = EventBus()
    settings = Settings(_env_file=None, trading_mode="paper", ibkr_port=4001)

    with pytest.raises(LivePortInPaperModeError) as raised:
        IBAdapter(client, bus, settings=settings)
    message = str(raised.value)
    assert "4002" in message
    assert "7497" in message


def test_live_mode_against_a_paper_port_still_constructs():
    """The asymmetry is deliberate. Claiming live while reaching a paper
    Gateway is the SAFE direction - costs are applied, autonomy is gated and
    the banner says DANGER - so it is not refused."""
    client = FakeIBClient()
    bus = EventBus()
    settings = Settings(_env_file=None, trading_mode="live", ibkr_port=4002)

    adapter = IBAdapter(client, bus, settings=settings, live_trading_confirmed=True)
    assert adapter is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [False, True], ids=["startup", "reconnect"])
async def test_open_orders_are_unavailable_during_and_after_failed_sync(reconnect):
    class SyncClient(FakeIBClient):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()
            self.finish = asyncio.Event()
            self.failed_sync = True
            self.requests = 0
            self.position_requests = 0

        async def connectAsync(self, *_args, raiseSyncErrors=False, **_kwargs):
            self.connected = True
            self.started.set()
            await self.finish.wait()
            if self.failed_sync:
                raise ConnectionError("simulated startup synchronization failure")

        async def reqAllOpenOrdersAsync(self):
            self.requests += 1
            return []

        async def reqPositionsAsync(self):
            self.position_requests += 1
            return []

    client = SyncClient()
    settings = Settings(_env_file=None, ibkr_account_id="DU_TEST")
    adapter = IBAdapter(
        client,
        EventBus(),
        settings=settings,
        initial_backoff_seconds=0,
        max_connect_attempts=1,
        max_reconnect_attempts=1,
    )
    connect = adapter._reconnect_with_backoff if reconnect else adapter.connect
    syncing = asyncio.create_task(connect())
    await asyncio.wait_for(client.started.wait(), timeout=1)
    try:
        with pytest.raises(ConnectionError, match="synchronization"):
            await adapter.open_orders()
        with pytest.raises(ConnectionError, match="synchronization"):
            await adapter.execution_positions()
        assert client.position_requests == 0
        with pytest.raises(ConnectionError, match="synchronization"):
            await adapter.place_order(
                Order("BHP.AX", "sell", 10, "stop-id", order_type="stop", stop_price=50)
            )
        assert client.requests == 0
        assert client.placed_orders == []
    finally:
        client.finish.set()
        if reconnect:
            await syncing
        else:
            with pytest.raises(ConnectionError, match="simulated startup"):
                await syncing

    with pytest.raises(ConnectionError, match="synchronization"):
        await adapter.open_orders()
    assert client.requests == 0
    assert not client.connected

    client.failed_sync = False
    try:
        await connect()
        assert await adapter.open_orders() == []
        assert client.requests == 1
        assert await adapter.execution_positions() == []
        assert client.position_requests == 1
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_reconnect_invalidates_an_outstanding_open_order_snapshot():
    class PendingBookClient(FakeIBClient):
        def __init__(self):
            super().__init__()
            self.read_started = asyncio.Event()
            self.old_response = asyncio.get_running_loop().create_future()
            self.requests = 0

        async def reqAllOpenOrdersAsync(self):
            self.requests += 1
            if self.requests == 1:
                self.read_started.set()
                return await self.old_response
            return []

    client = PendingBookClient()
    adapter = IBAdapter(
        client,
        EventBus(),
        settings=Settings(_env_file=None, ibkr_account_id="DU_TEST"),
        initial_backoff_seconds=0,
        max_reconnect_attempts=1,
    )
    await adapter.connect()
    try:
        old_read = asyncio.create_task(adapter.open_orders())
        await asyncio.wait_for(client.read_started.wait(), timeout=1)
        reconnecting = asyncio.create_task(adapter._reconnect_with_backoff())
        await asyncio.sleep(0)
        client.old_response.set_result([])
        with pytest.raises(ConnectionError, match="synchronization"):
            await old_read
        await reconnecting
        assert client.connect_calls == 2
        assert await adapter.open_orders() == []
        assert client.requests == 2
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True], ids=["before-first-cancel", "before-retry"])
async def test_cancel_does_not_cross_broker_sessions(monkeypatch, retry):
    client = FakeIBClient()
    adapter = IBAdapter(
        client,
        EventBus(),
        settings=Settings(_env_file=None, ibkr_account_id="DU_TEST"),
        initial_backoff_seconds=0,
    )
    await adapter.connect()
    stop = Order("BHP.AX", "sell", 10, "stop-id", order_type="stop", stop_price=50)
    native = adapter._ib_orders[stop.order_id] = object()

    async def known_order(_order_id):
        if not retry:
            await adapter._reconnect_with_backoff()
        return stop

    async def working(_group, _open_trades):
        await adapter._reconnect_with_backoff()
        return [SimpleNamespace(order=native)]

    monkeypatch.setattr(adapter, "_known_order", known_order)
    if retry:
        monkeypatch.setattr(client, "openTrades", lambda: [], raising=False)
        monkeypatch.setattr(adapter, "_legs_still_working", working)
    try:
        with pytest.raises(ConnectionError, match="session changed"):
            await adapter.cancel_order(stop.order_id)
        assert client.cancelled_orders == ([native] if retry else [])
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_closed_recovery_requests_account_executions_without_a_broker_time_filter():
    from qat.domain.oms.exit_recovery import ExitRecovery

    class Client(FakeIBClient):
        async def reqExecutionsAsync(self, request):
            assert request.acctCode == "DU_TEST"
            assert not request.time
            return []

    adapter = IBAdapter(Client(), EventBus(), settings=Settings(ibkr_account_id="DU_TEST"))
    rows = await adapter.closing_executions(
        ExitRecovery("BHP.AX", 10, 35, capture_account="DU_TEST", capture_con_id=182)
    )
    assert rows == []
