"""The after-hours inventory is read-only and preserves broker identities."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from ib_async import CommissionReport, Contract, Execution, Fill

from qat.config import Settings
from qat.data.broker.ib_adapter import IBAdapter
from qat.domain.bus import EventBus
from qat.domain.events import OrderFilledEvent
from qat.domain.oms.oms import OMS
from qat.domain.performance.trades import TradeLedger
from qat.domain.risk_engine.engine import RiskEngine
from qat.domain.risk_engine.kill_switch import KillSwitch

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "phase3_broker_inventory.py"


def _module():
    spec = importlib.util.spec_from_file_location("phase3_broker_inventory", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeIB:
    def __init__(self, account: str = "DUQ200898") -> None:
        self.account = account
        self.calls: list[object] = []
        self.wrapper = SimpleNamespace(clientId=None)
        self.client = SimpleNamespace(connectAsync=self._connect_socket)
        self.contract = SimpleNamespace(
            symbol="BOQ", conId=11470910, secType="STK", exchange="ASX", currency="AUD"
        )

    async def _connect_socket(self, host, port, client_id, timeout):
        self.calls.append(("socket_connect", host, port, client_id, timeout))

    async def connectAsync(self, *args, **kwargs):
        raise AssertionError("IB.connectAsync would make unguarded startup requests")

    def managedAccounts(self):
        self.calls.append("du_check")
        return [self.account]

    async def reqPositionsAsync(self):
        self.calls.append("positions")
        return [SimpleNamespace(account=self.account, contract=self.contract, position=13586)]

    def positions(self):
        return [SimpleNamespace(account=self.account, contract=self.contract, position=13586)]

    async def accountSummaryAsync(self, account):
        self.calls.append(("summary", account))
        return [
            SimpleNamespace(
                account=account, tag="NetLiquidation", value="991122.01", currency="AUD"
            )
        ]

    async def reqAllOpenOrdersAsync(self):
        self.calls.append("all_open")
        return [self._trade("Submitted")]

    async def reqCompletedOrdersAsync(self, api_only):
        self.calls.append(("completed", api_only))
        return [self._trade("Filled")]

    async def reqExecutionsAsync(self, execution_filter):
        self.calls.append(("executions", execution_filter.acctCode))
        time = datetime(2026, 10, 15, 6, 0, tzinfo=timezone(timedelta(hours=10)))
        execution = SimpleNamespace(
            execId="EX123",
            acctNumber=self.account,
            time=time,
            side="BOT",
            orderId=42,
            permId=7001,
            orderRef="legacy-ref",
            shares=1,
            cumQty=1,
            price=6.38,
            avgPrice=6.38,
        )
        return [SimpleNamespace(contract=self.contract, execution=execution, commissionReport=None)]

    def _trade(self, status: str):
        order = SimpleNamespace(
            account=self.account,
            orderId=42,
            permId=7001,
            clientId=7,
            orderRef="legacy-ref",
            action="SELL",
            orderType="STP",
            totalQuantity=13586,
            auxPrice=5.75,
            lmtPrice=0.0,
            tif="GTC",
            ocaGroup="group-1",
            parentId=0,
        )
        log = [SimpleNamespace(time=datetime(2026, 10, 15, 6, 0, tzinfo=UTC), status=status)]
        return SimpleNamespace(
            contract=self.contract,
            order=order,
            orderStatus=SimpleNamespace(status=status),
            log=log,
        )

    def disconnect(self):
        self.calls.append("disconnect")


@pytest.mark.asyncio
async def test_inventory_uses_nonbinding_requests_with_du_check_before_each():
    module = _module()
    ib = FakeIB()
    await module._connect(ib)
    payload: dict[str, object] = {}
    await module._capture(ib, payload)

    assert ib.wrapper.clientId == 99
    assert ib.calls[0] == ("socket_connect", "127.0.0.1", 4002, 99, 15)
    requests = [row["method"] for row in payload["requests"]]
    assert requests == [
        "reqPositionsAsync",
        "accountSummaryAsync",
        "reqAllOpenOrdersAsync",
        "reqCompletedOrdersAsync",
        "reqExecutionsAsync",
    ]
    assert ib.calls.count("du_check") >= len(requests) + 1
    assert payload["positions_cache"][0]["quantity"] == "13586"
    order = payload["all_open_orders"][0]
    assert order["order_id"] == 42
    assert order["perm_id"] == 7001
    assert order["client_id"] == 7
    assert order["order_ref"] == "legacy-ref"
    assert order["con_id"] == 11470910
    assert order["action"] == "SELL"
    assert order["order_type"] == "STP"
    assert order["quantity"] == "13586"
    assert order["aux_price"] == "5.75"
    assert order["tif"] == "GTC"
    assert order["oca_group"] == "group-1"
    assert order["status"] == "Submitted"
    fill = payload["executions"][0]
    assert fill["exec_id"] == "EX123"
    assert fill["execution_time_type"] == "datetime"
    assert fill["execution_time_utc"] == "2026-10-14T20:00:00+00:00"


def test_inventory_guard_refuses_binding_and_order_methods():
    module = _module()
    ib = FakeIB()
    guarded = module.InventoryReadOnlyClient(ib, expected_account="DUQ200898")
    for name in ("reqOpenOrdersAsync", "reqAutoOpenOrders", "placeOrder", "cancelOrder"):
        with pytest.raises(RuntimeError, match="read-only"):
            getattr(guarded, name)()


@pytest.mark.asyncio
async def test_wrong_account_stops_before_inventory_requests():
    module = _module()
    ib = FakeIB("U123")
    await module._connect(ib)
    with pytest.raises(ValueError, match="exact DU"):
        await module._capture(ib, {})
    assert not any(call == "all_open" for call in ib.calls)


@pytest.mark.asyncio
async def test_requested_execution_time_survives_receipt_replay_and_export(tmp_path, monkeypatch):
    inventory = _module()
    account = inventory.EXPECTED_ACCOUNT
    sydney = ZoneInfo("Australia/Sydney")
    # Same execution, but the streamed stamp puts it on the previous Sydney day
    # and before the entry lot. The requested response arrives with a +11 offset.
    requested = datetime(2026, 10, 27, 0, 30, tzinfo=sydney)
    streamed = datetime(2026, 10, 26, 2, 30, tzinfo=UTC)
    requested_utc = "2026-10-26T13:30:00+00:00"
    opened = datetime(2026, 10, 26, 4, 0, tzinfo=UTC)
    initial_watermark = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
    scan_started = datetime(2026, 10, 26, 13, 31, tzinfo=UTC)
    assert requested - streamed == timedelta(hours=11)
    assert streamed.astimezone(sydney).date().isoformat() == "2026-10-26"

    def sell_at(stamp: datetime) -> Fill:
        return Fill(
            Contract(conId=11470910, symbol="BOQ", secType="STK", exchange="ASX", currency="AUD"),
            Execution(
                execId="paired-sell",
                orderId=42,
                permId=7001,
                acctNumber=account,
                time=stamp,
                side="SLD",
                shares=10,
                cumQty=10,
                price=6.50,
                avgPrice=6.50,
            ),
            CommissionReport(),
            scan_started,
        )

    class PairedIB(FakeIB):
        requested_available = True

        def fills(self):
            return [sell_at(streamed)]

        async def reqExecutionsAsync(self, execution_filter):
            self.calls.append(("executions", execution_filter.acctCode))
            return [sell_at(requested)] if self.requested_available else []

        async def reqPositionsAsync(self):
            return self.positions()

        def positions(self):
            return []

    client = PairedIB(account)
    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        market="ASX",
        trading_mode="paper",
        execution_mode="recommend",
        ibkr_account_id=account,
    )
    now = initial_watermark

    def stack():
        bus = EventBus()
        switch = KillSwitch()
        oms = OMS(
            IBAdapter(client, bus, settings=settings),
            RiskEngine(bus, switch, settings=settings),
            switch,
            bus=bus,
            settings=settings,
            clock=lambda: now,
        )
        oms.watch_symbols_for_fills(["BOQ.AX"])
        return bus, switch, oms, TradeLedger(bus, tmp_path, settings=settings)

    bus, switch, oms, ledger = stack()
    await ledger.start()
    assert ledger.restore_open_lot("BOQ.AX", 10, 6.00, 5.75, "swing", opened)

    async def interrupt_delivery(_event: OrderFilledEvent) -> None:
        raise OSError("fixture: a second durable consumer failed after the ledger write")

    bus.subscribe(OrderFilledEvent, interrupt_delivery, critical=True)
    now = scan_started
    assert await oms.absorb_broker_fills(record_only=True) == []
    assert switch.tripped

    journal = tmp_path / "absorbed_fills.json"
    pending = json.loads(journal.read_text(encoding="utf-8"))
    assert pending["watermark"] == initial_watermark.isoformat()
    assert pending["absorbed"] == {}
    [(fill_id, receipt)] = pending["pending_deliveries"].items()
    assert (receipt["order_id"], receipt["quantity"], receipt["filled_at"]) == (
        "7001",
        10,
        requested_utc,
    )
    [trade] = ledger.closed_trades()
    assert trade.opened_at == opened
    assert trade.closed_at.isoformat() == requested_utc
    assert trade.closed_at.astimezone(sydney).date().isoformat() == "2026-10-27"
    assert trade.gross_pnl == pytest.approx(5.0)
    await ledger.stop()

    # Recover the pending receipt with only the streamed cache available.
    # Then reintroduce the requested response to exercise deduplication.
    client.requested_available = False
    restarted_bus, restarted_switch, restarted_oms, restarted_ledger = stack()
    await restarted_ledger.start()
    delivered: list[OrderFilledEvent] = []

    async def record_delivery(event: OrderFilledEvent) -> None:
        delivered.append(event)

    restarted_bus.subscribe(OrderFilledEvent, record_delivery, critical=True)
    [replayed] = await restarted_oms.absorb_broker_fills(record_only=True)
    assert replayed.filled_at.isoformat() == requested_utc
    [event] = delivered
    assert event.fill_id == fill_id
    assert event.ts.isoformat() == requested_utc
    assert not restarted_switch.tripped
    settled = json.loads(journal.read_text(encoding="utf-8"))
    assert settled["pending_deliveries"] == {}
    assert settled["watermark"] == initial_watermark.isoformat()
    assert settled["absorbed"]["7001"]["filled_at"] == requested_utc

    client.requested_available = True
    assert await restarted_oms.absorb_broker_fills(record_only=True) == []
    assert delivered == [event]
    [reloaded_trade] = restarted_ledger.closed_trades()
    assert reloaded_trade.closed_at == trade.closed_at
    assert reloaded_trade.quantity == 10
    assert reloaded_trade.net_pnl == pytest.approx(trade.net_pnl)

    monkeypatch.setattr(inventory, "IB", lambda: client)
    export_dir = tmp_path / "inventory"
    assert await inventory._run(export_dir) == 0
    [export_file] = export_dir.glob("*.json")
    exported = json.loads(export_file.read_text(encoding="utf-8"))
    [row] = exported["executions"]
    assert client.calls[-2:] == [("executions", account), "disconnect"]
    assert row["exec_id"] == "paired-sell"
    assert row["execution_time"]["as_delivered"] == "2026-10-27T00:30:00+11:00"
    assert row["execution_time_utc"] == requested_utc
    assert row["normalized"]["filled_at"] == requested_utc
