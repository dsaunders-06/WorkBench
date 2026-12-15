"""Decision-only paper order evidence. Each request requires separate approval."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable
from copy import copy
from dataclasses import replace
from datetime import UTC, datetime, time
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from ib_async import (
    IB,
    Contract,
    LimitOrder,
    MarketOrder,
    Order,
    OrderState,
    Stock,
    StopOrder,
    Ticker,
    Trade,
)

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from qat.application_lock import ApplicationLock  # noqa: E402
from qat.config import Settings  # noqa: E402
from qat.data.broker.ib_adapter import IBAdapter  # noqa: E402
from qat.data.broker.ticks import round_to_tick  # noqa: E402
from qat.domain.bus import EventBus  # noqa: E402
from qat.domain.market_calendar import session_for  # noqa: E402
from qat.domain.oms.oms import OMS  # noqa: E402
from qat.domain.risk_engine.engine import RiskEngine  # noqa: E402
from qat.domain.risk_engine.kill_switch import KillSwitch  # noqa: E402
from scripts.a02_paper_gateway_evidence import (  # noqa: E402
    ACCOUNT,
    HOST,
    PORT,
    QUANTITY,
    SYMBOL,
    capture,
    position_outcome,
    validate_executions,
)

APPROVALS = {
    "explicit-zero": "A02 paper Gateway explicit-zero evidence",
    "linked": "A02 paper linked and owner-client cancellation",
    "close-only": "A02 paper close existing BHP holding",
}
CONTROLLER, ORIGIN = 100, 101
_CLOSE_CON_ID = 4036812
_CLOSE_KEEPER_ID = 1692346938
_CLOSE_KEEPER_PRICE = 54.02
# Fingerprint the archived fixture order without publishing its reference.
_CLOSE_KEEPER_REF = "f5cde9a0e9e013e6400c63104455cb63362468e56438bb55c1eb6f53923716bc"
_DELAYED_MARKET_DATA = 3
_QUOTE_TIMEOUT = 15.0
_STABLE = {"Submitted", "PreSubmitted"}
_TERMINAL = {"Filled", "Cancelled", "ApiCancelled"}
_CLOSE_CUTOFF = time(15, 45)
_SYDNEY = ZoneInfo("Australia/Sydney")


def _close_seconds_remaining() -> float:
    now = datetime.now(_SYDNEY)
    cutoff = datetime.combine(now.date(), _CLOSE_CUTOFF, tzinfo=_SYDNEY)
    return (cutoff - now).total_seconds()


def _require_close_window(minimum_seconds: float) -> None:
    if _close_seconds_remaining() <= minimum_seconds:
        raise ValueError("Insufficient time to verify the close before 15:45 Sydney.")
    session = session_for("ASX")
    if session.trading_state != "continuous" or (session.seconds_to_close or 0) < 120:
        raise ValueError("A continuous ASX session with two minutes remaining is required.")


async def run_explicit_zero(fixture: Any) -> None:
    await fixture.snapshot("before", 0)
    await fixture.market("BUY")
    await fixture.snapshot("bought", QUANTITY)
    await fixture.market("SELL")
    await fixture.snapshot("flat", 0)
    await fixture.reopen()
    await fixture.snapshot("flat_after_reconnect", 0)


async def run_linked(
    fixture: Any, keep_price: float, extra_price: float, target_price: float
) -> None:
    await fixture.snapshot("before", 0)
    await fixture.linked_preflight(keep_price, extra_price, target_price)
    await fixture.market("BUY")
    await fixture.snapshot("bought", QUANTITY)
    keeper = await fixture.keeper(keep_price)
    selected = await fixture.extra_group(extra_price, target_price)
    await fixture.resolve(selected, keeper)
    await fixture.snapshot_linked(keeper)


class PaperOrders:
    def __init__(self, write: Callable[[str, Any], None], state: Path) -> None:
        self.write = write
        self.state = state
        self.client = IB()
        self.contract = Stock(SYMBOL, "SMART", "AUD", primaryExchange="ASX")
        self.seen: set[str] = set()
        self.sale: set[str] = set()
        self.reference = 0.0
        self.keeper_id = 0
        self.keeper_price = 0.0
        self.keeper_order: Order | None = None
        self.issued: list[tuple[IB, int, Order]] = []
        self.connection_generation: dict[int, int] = {}
        self.issued_generation: dict[str, int] = {}
        self.last_quantity: float | None = None
        self.origin: IB | None = None

    @staticmethod
    def require_account(client: IB) -> None:
        if not client.isConnected() or client.managedAccounts() != [ACCOUNT]:
            raise ValueError("The approved single paper account could not be verified.")

    async def _connect(self, client: IB, client_id: int) -> None:
        await client.connectAsync(
            HOST,
            PORT,
            client_id,
            readonly=True,
            account=ACCOUNT,
            timeout=4,
            raiseSyncErrors=True,
        )
        self.require_account(client)
        self.connection_generation[client_id] = self.connection_generation.get(client_id, 0) + 1

    async def reopen(self) -> None:
        self.client.disconnect()
        await self._connect(self.client, CONTROLLER)

    async def start(self) -> None:
        await self._connect(self.client, CONTROLLER)
        rows = await asyncio.wait_for(self.client.qualifyContractsAsync(self.contract), 8)
        if len(rows) != 1 or self.contract.conId <= 0:
            raise ValueError("The approved ASX paper contract could not be qualified.")

    async def _read(self, label: str, *, account_wide: bool = False) -> dict[str, Any]:
        self.require_account(self.client)
        if {"openOrders", "positions"}.intersection(self.client.wrapper._futures):
            raise ValueError("An earlier fixture book request is still pending.")
        evidence = await (
            capture(self.client, self.contract.conId, account_wide=True)
            if account_wide
            else capture(self.client, self.contract.conId)
        )
        self.require_account(self.client)
        self.write(label, evidence)
        return evidence

    async def snapshot(self, label: str, quantity: int) -> None:
        row = await self._read(label)
        outcome = position_outcome(row, quantity)
        self.write(label + "-outcome", outcome)
        if label == "before":
            self.seen = {item["execution_id"] for item in row["executions"]}
        elif label == "bought":
            self.seen = validate_executions(row, self.seen, {"BOT", "BUY"})
        elif label == "flat":
            self.sale = validate_executions(row, self.seen, {"SLD", "SELL"}) - self.seen
        elif not self.sale.issubset({item["execution_id"] for item in row["executions"]}):
            raise ValueError("The fresh flat read did not confirm the approved sale.")
        self.last_quantity = quantity

    async def _wait(self, trade: Any, *, market: bool) -> int:
        async with asyncio.timeout(30):
            while True:
                row = trade.orderStatus
                if (
                    market
                    and row.status == "Filled"
                    and row.filled == trade.order.totalQuantity
                    and trade.order.permId
                ):
                    if trade.order.action == "BUY":
                        self.reference = float(row.avgFillPrice)
                    return int(trade.order.permId)
                if not market and row.status in _STABLE and row.filled == 0 and trade.order.permId:
                    return int(trade.order.permId)
                if row.status in {"Cancelled", "ApiCancelled", "Inactive", "Filled"} or (
                    not market and row.filled != 0
                ):
                    raise ValueError(
                        "A paper order reached an unexpected state. No retry was sent."
                    )
                await asyncio.sleep(0.1)

    def _place(self, client: IB, order: Order, *, close: bool = False) -> Trade:
        self.require_account(client)
        session = session_for("ASX")
        if session.trading_state != "continuous" or (session.seconds_to_close or 0) < 120:
            raise ValueError("A continuous ASX session with two minutes remaining is required.")
        if (
            order.account != ACCOUNT
            or (not close and order.totalQuantity != QUANTITY)
            or (
                close
                and not (
                    order.action == "SELL"
                    and order.orderType == "MKT"
                    and 0 < order.totalQuantity <= QUANTITY
                )
            )
            or order.action not in {"BUY", "SELL"}
            or order.orderType not in {"MKT", "STP", "LMT"}
        ):
            raise ValueError("The proposed order is outside the approved paper fixture.")
        owner_id = client.client.clientId
        order.clientId = owner_id
        order.orderId = client.client.getReqId()
        generation = self.connection_generation.get(owner_id, 0)
        self.write(
            "order-intent",
            {
                "client_id": owner_id,
                "order_id": order.orderId,
                "order_ref": order.orderRef,
                "con_id": self.contract.conId,
                "side": order.action,
                "type": order.orderType,
                "quantity": order.totalQuantity,
                "price": (
                    None
                    if order.orderType == "MKT"
                    else (order.auxPrice if order.orderType == "STP" else order.lmtPrice)
                ),
                "oca_group": order.ocaGroup,
                "transmit": order.transmit,
            },
        )
        if close and _close_seconds_remaining() <= 0:
            raise ValueError("The Sydney fixture cutoff passed before the sale.")
        self.issued_generation[order.orderRef] = generation
        self.issued.append((client, owner_id, order))
        trade = client.placeOrder(self.contract, order)
        self.write("order-issued", {"order_id": trade.order.orderId, "order_ref": order.orderRef})
        return trade

    async def market(self, side: str) -> None:
        expected = 0 if side == "BUY" else QUANTITY
        if self.last_quantity != expected:
            raise ValueError("The prior position capture does not authorize this market order.")
        # Read immediately before sending, so a separate paper order is not
        # silently included in the fixture.
        position_outcome(await self._read("before-market-" + side), expected)
        order = MarketOrder(side, QUANTITY, account=ACCOUNT, tif="DAY", orderRef=uuid4().hex)
        perm_id = await self._wait(self._place(self.client, order), market=True)
        self.write("market-confirmed", {"side": side, "perm_id": perm_id})

    async def _current_quote(self) -> tuple[float, float]:
        self.require_account(self.client)
        # The market-data type belongs to the connection and resets on connect.
        self.client.reqMarketDataType(_DELAYED_MARKET_DATA)
        # ib_async reuses tickers by qualified contract. Seed a fresh one for
        # this snapshot so an empty reply cannot reuse an earlier quote.
        # Tier zero stays unknown until a marketDataType callback updates it.
        cache = self.client.wrapper.tickers
        key = hash(self.contract)
        previous = cache.get(key)
        ticker = Ticker(
            contract=self.contract, defaults=self.client.wrapper.defaults, marketDataType=0
        )
        cache[key] = ticker
        try:
            # A snapshot can take about eleven seconds to complete.
            rows = await asyncio.wait_for(
                self.client.reqTickersAsync(self.contract), _QUOTE_TIMEOUT
            )
        finally:
            if previous is None:
                cache.pop(key, None)
            else:
                cache[key] = previous
        self.require_account(self.client)
        if len(rows) != 1 or rows[0] is not ticker or not (0 < ticker.bid <= ticker.ask < math.inf):
            raise ValueError("A finite bid and ask are required from the current paper snapshot.")
        received = ticker.time
        time_source = "ticker_update"
        if received is None or received.utcoffset() is None:
            received = datetime.now(UTC)
            time_source = "snapshot_completed"
        last_trade = (
            ticker.lastTimestamp
            if ticker.marketDataType in {1, 2}
            else ticker.delayedLastTimestamp or ticker.lastTimestamp
        )
        self.write(
            "paper-quote",
            {
                "bid": ticker.bid,
                "ask": ticker.ask,
                "market_data_type_requested": _DELAYED_MARKET_DATA,
                "market_data_type": ticker.marketDataType or None,
                "quote_received_at_utc": received.astimezone(UTC).isoformat(),
                "quote_timestamp_source": time_source,
                "last_trade_at_utc": (
                    last_trade.astimezone(UTC).isoformat()
                    if last_trade is not None and last_trade.utcoffset() is not None
                    else None
                ),
            },
        )
        return float(ticker.bid), float(ticker.ask)

    async def linked_preflight(
        self, keep_price: float, stop_price: float, target_price: float
    ) -> None:
        bid, ask = await self._current_quote()
        if not (0 < keep_price < bid and 0 < stop_price < bid <= ask < target_price):
            raise ValueError("The approved conditional order prices do not surround the quote.")

    async def keeper(self, price: float) -> int:
        position_outcome(await self._read("before-keeper"), QUANTITY)
        bid, _ = await self._current_quote()
        if not 0 < price < min(self.reference, bid):
            raise ValueError("The approved keeper price is not below the paper entry price.")
        order = StopOrder("SELL", QUANTITY, price, account=ACCOUNT, tif="DAY", orderRef=uuid4().hex)
        self.keeper_order = order
        self.keeper_price = price
        self.keeper_id = await self._wait(self._place(self.client, order), market=False)
        self.write("keeper-confirmed", self.keeper_id)
        return self.keeper_id

    async def _verify_stops(self, label: str, expected: set[int]) -> None:
        snapshot = await self._read(label)
        rows = snapshot["positions_callbacks"]
        if (
            len(rows) != 1
            or rows[0]["account"] != ACCOUNT
            or rows[0]["quantity"] != QUANTITY
            or len(snapshot["orders"]) != len(expected)
            or {row["perm_id"] for row in snapshot["orders"]} != expected
            or any(row["status"] not in _STABLE for row in snapshot["orders"])
        ):
            raise ValueError(
                "The observed paper holding or working orders differ from the fixture."
            )

    async def extra_group(self, stop_price: float, target_price: float) -> tuple[int, int]:
        await self._verify_stops("before-extra-group", {self.keeper_id})
        if not 0 < stop_price < self.reference < target_price:
            raise ValueError("The approved extra prices no longer surround the paper entry price.")
        self.origin = IB()
        try:
            await self._connect(self.origin, ORIGIN)
            await self._verify_stops("before-extra-send", {self.keeper_id})
            bid, ask = await self._current_quote()
            if not 0 < stop_price < bid <= ask < target_price:
                raise ValueError(
                    "The approved stop and target do not surround the current paper quote."
                )
            opts = dict(account=ACCOUNT, tif="DAY", ocaGroup=uuid4().hex, ocaType=1)
            stop = StopOrder("SELL", QUANTITY, stop_price, **opts, orderRef=uuid4().hex)
            target = LimitOrder("SELL", QUANTITY, target_price, **opts, orderRef=uuid4().hex)
            first = self._place(self.origin, stop)
            last = self._place(self.origin, target)
            ids = (await self._wait(first, market=False), await self._wait(last, market=False))
            self.write("linked-orders-confirmed", ids)
            return ids
        finally:
            self.origin.disconnect()

    async def resolve(self, selected: tuple[int, int], keeper: int) -> None:
        await self._verify_stops("before-linked-resolution", {keeper, *selected})
        bus = EventBus()
        settings = Settings(
            _env_file=None,
            data_dir=str(self.state),
            broker="ibkr",
            market="ASX",
            trading_mode="paper",
            execution_mode="recommend",
            operator_name="DS",
            ibkr_host=HOST,
            ibkr_port=PORT,
            ibkr_client_id=CONTROLLER,
            ibkr_account_id=ACCOUNT,
            resting_order_cancel_enabled=False,
        )
        broker = IBAdapter(self.client, bus, settings=settings)
        switch = KillSwitch(self.state)
        switch.trip("DS paper fixture is suspended")
        oms = OMS(broker, RiskEngine(bus, switch, settings=settings), switch, settings=settings)
        await oms.check_resting_orders(allow_orphan_cancel=False)
        alerts = oms.duplicate_stop_alerts()
        if len(alerts) != 1 or {order.perm_id for order in alerts[0].orders} != {keeper, *selected}:
            raise ValueError("QAT did not observe the approved protective-stop group.")
        preview = [
            (order.perm_id, order.quantity, order.stop_price, order.limit_price)
            for order in alerts[0].orders
        ]
        self.write("resolution-offered", {"orders": preview, "cancel": selected, "keep": keeper})
        decision = await asyncio.to_thread(
            input, f"Paper orders {preview}. Cancel {selected} and keep {keeper}? Type CONFIRM: "
        )
        self.write(
            "resolution-decision",
            {
                "operator": "DS",
                "confirmed": decision == "CONFIRM",
                "cancel": selected,
                "keep": keeper,
            },
        )
        if decision != "CONFIRM":
            raise ValueError("DS deferred the linked cancellation.")
        result = await oms.resolve_duplicate_stop(
            alerts[0],
            operator="DS",
            cancel_perm_ids=selected,
            keep_perm_id=keeper,
        )
        self.write("resolution-result", result)
        if oms.duplicate_stop_alerts():
            raise ValueError("QAT did not confirm the linked cancellation. No order was retried.")

    async def _ensure_connected(self, client: IB, owner: int) -> None:
        if not client.isConnected():
            await self._connect(client, owner)
        self.require_account(client)
        if client.client.clientId != owner:
            raise ValueError("The fixture owning client ID could not be verified.")

    def _is_issued_trade(
        self, trade: Trade, owner: int, order: Order, *, terminal: bool = False
    ) -> bool:
        observed = trade.order
        return (
            trade.contract.conId == self.contract.conId
            and observed.account == ACCOUNT
            # IBKR completedOrder can omit the API order and client IDs.
            # The account, contract, unique orderRef and permId survive.
            and (observed.permId > 0 if terminal else observed.clientId == owner)
            and bool(order.orderRef)
            and observed.orderRef == order.orderRef
            and (not order.permId or order.permId == observed.permId)
        )

    async def _fresh_open_orders(self, client: IB) -> list[Trade]:
        # ib_async merges only some fields into a cached Trade on openOrder.
        # In particular, cached parent, OCA and TIF can survive a broker change.
        wrapper = client.wrapper
        if "openOrders" in wrapper._futures:
            raise ValueError("An earlier fixture open-order request is still pending.")
        original = wrapper.openOrder
        observed: dict[tuple[int, int, int], tuple[Contract, Order, str]] = {}

        def capture_terms(
            order_id: int, contract: Contract, order: Order, state: OrderState
        ) -> None:
            if not order.whatIf:
                key = (order.clientId, order.orderId, order.permId)
                observed[key] = (copy(contract), copy(order), state.status)
            original(order_id, contract, order, state)

        setattr(wrapper, "openOrder", capture_terms)  # noqa: B010 - Scoped wire callback.
        try:
            trades = await asyncio.wait_for(asyncio.shield(client.reqAllOpenOrdersAsync()), 4)
        finally:
            setattr(wrapper, "openOrder", original)  # noqa: B010 - Restore wire callback.
        result = []
        for trade in trades:
            cached = trade.order
            key = (cached.clientId, cached.orderId, cached.permId)
            if key not in observed:
                raise ValueError("A fixture order lacks a fresh wire callback.")
            contract, order, raw_status = observed[key]
            status = trade.orderStatus
            if status.status in _STABLE and raw_status not in _STABLE:
                status = replace(status, status=raw_status)
            result.append(replace(trade, contract=contract, order=order, orderStatus=status))
        return result

    async def _fresh_completed_orders(self, client: IB) -> list[Trade]:
        if "completedOrders" in client.wrapper._futures:
            raise ValueError("An earlier fixture completed-order request is still pending.")
        return await asyncio.wait_for(asyncio.shield(client.reqCompletedOrdersAsync(False)), 4)

    async def _order_evidence(
        self, client: IB, owner: int, order: Order
    ) -> tuple[Trade | None, Trade | None]:
        await self._ensure_connected(client, owner)
        completed = await self._fresh_completed_orders(client)
        # Read current wire terms last. Do not await another request between
        # validating the current order and sending an authorized cancellation.
        working = await self._fresh_open_orders(client)
        self.require_account(client)
        matches = [row for row in working if self._is_issued_trade(row, owner, order)]
        terminals = [
            row
            for row in completed
            if self._is_issued_trade(row, owner, order, terminal=True)
            and row.orderStatus.status in _TERMINAL
        ]
        if len(matches) > 1 or len(terminals) > 1 or (matches and terminals):
            raise ValueError("Conflicting broker evidence for the fixture order.")
        return next(iter(matches), None), next(iter(terminals), None)

    async def _cancel_fixture_order(
        self,
        client: IB,
        owner: int,
        order: Order,
        *,
        permit: Callable[[Trade], bool] | None = None,
    ) -> bool:
        ident = {"client": owner, "order_id": order.orderId, "order_ref": order.orderRef}
        try:
            working, terminal = await self._order_evidence(client, owner, order)
            if terminal is None:
                if permit is not None and (working is None or not permit(working)):
                    raise ValueError(
                        "The working keeper no longer matches the cancellation evidence."
                    )
                if working is None:
                    # A send can lose its acknowledgement. The reserved ID
                    # belongs to this fixture only in the original connection.
                    if self.issued_generation[order.orderRef] != self.connection_generation.get(
                        owner, 0
                    ):
                        raise ValueError("No correlated working order was found after reconnect.")
                    self.write(
                        "cancel-intent", {**ident, "basis": "reserved same-session order ID"}
                    )
                    client.cancelOrder(order)
                elif working.order.orderId != order.orderId:
                    raise ValueError("The inventory cannot identify the exact working order.")
                elif working.orderStatus.status != "PendingCancel":
                    self.write("cancel-intent", {**ident, "perm_id": working.order.permId})
                    client.cancelOrder(working.order)
                for _ in range(4):
                    working, terminal = await self._order_evidence(client, owner, order)
                    if terminal is not None:
                        break
                    await asyncio.sleep(0.4)
            if terminal is None:
                raise ValueError("The broker did not confirm a terminal status.")
            self.write(
                "fixture-order-terminal",
                {**ident, "perm_id": terminal.order.permId, "status": terminal.orderStatus.status},
            )
            return True
        except Exception as exc:
            self.write("fixture-order-uncertain", {**ident, "reason": str(exc)})
            return False

    def _verified_holding(self, book: dict[str, Any]) -> float:
        rows = book["positions_callbacks"]
        cache = book.get("positions_cache", [])
        if len(rows) > 1 or any(row["account"] != ACCOUNT for row in [*rows, *cache]):
            raise ValueError("The completed book does not identify one paper holding.")
        quantity = float(rows[0]["quantity"]) if rows else 0.0
        if not math.isfinite(quantity) or any(row["quantity"] != quantity for row in cache):
            raise ValueError("The completed paper holding is inconsistent.")
        self.last_quantity = quantity
        return quantity

    def _keeper_remaining_size(self, working: Trade) -> float | None:
        order = working.order
        status = working.orderStatus
        original = self.keeper_order
        if (
            original is None
            or order.orderId != original.orderId
            or order.permId <= 0
            or self.keeper_id not in {0, order.permId}
            or order.orderType != "STP"
            or order.action != "SELL"
            or order.parentId != 0
            or order.parentPermId != 0
            or bool(order.ocaGroup)
            or order.tif != "DAY"
            or order.totalQuantity != QUANTITY
            or not math.isfinite(order.auxPrice)
            or not math.isfinite(self.keeper_price)
            or min(order.auxPrice, self.keeper_price) <= 0
            or not math.isfinite(status.filled)
            or not 0 <= status.filled < order.totalQuantity
            or status.status not in _STABLE
        ):
            return None
        # Remove float representation noise far below an ASX tick, then use
        # QAT's sell-side normalization for both the approval and broker price.
        if round_to_tick(round(order.auxPrice, 9), "ASX", "sell") != round_to_tick(
            round(self.keeper_price, 9), "ASX", "sell"
        ):
            return None
        remaining = order.totalQuantity - status.filled
        # An open-order-only callback can omit remaining. The SDK's default
        # zero is not a usable quantity for a working order.
        if status.remaining != remaining:
            return None
        return remaining

    async def _remaining_keeper(self, quantity: float) -> int:
        if self.keeper_order is None:
            return 0
        working, _ = await self._order_evidence(self.client, CONTROLLER, self.keeper_order)
        if (
            working is not None
            and self._keeper_remaining_size(working) == quantity
            and working.orderStatus.filled == 0
        ):
            self.keeper_id = int(working.order.permId)
            return self.keeper_id
        return 0

    async def _finish_keeper(self, quantity: float | None) -> tuple[int, bool, bool]:
        """Return covering perm ID, whether the keeper is absent, and cleanup success."""
        original = self.keeper_order
        if original is None:
            return 0, True, True
        if quantity is None or quantity < 0:
            return 0, False, True
        try:
            working, terminal = await self._order_evidence(self.client, CONTROLLER, original)
        except Exception as exc:
            self.write("keeper-unverified", str(exc))
            return 0, False, True
        if terminal is not None:
            return 0, True, True
        size = self._keeper_remaining_size(working) if working is not None else None
        if size is None:
            self.write("keeper-unverified", "No matching working keeper was verified.")
            return 0, False, True
        if quantity > 0 and size <= quantity:
            if size == quantity and working is not None and working.orderStatus.filled == 0:
                self.keeper_id = int(working.order.permId)
                return self.keeper_id, False, True
            self.write(
                "keeper-unverified", "The broker stop does not prove full unfilled coverage."
            )
            return 0, False, True

        # Only a verified flat holding or a verified oversized working order
        # authorizes automatic cleanup. Recheck both before the cancel.
        try:
            book = await self._read("before-keeper-cleanup")
            current = self._verified_holding(book) if book["positions_callbacks"] else None
        except Exception as exc:
            self.write("keeper-unverified", str(exc))
            return 0, False, True
        if current != quantity:
            self.write("keeper-unverified", "The holding changed before keeper cleanup.")
            return 0, False, True

        def still_oversized(row: Trade) -> bool:
            remaining = self._keeper_remaining_size(row)
            return remaining is not None and (quantity == 0 or remaining > quantity)

        cancelled = await self._cancel_fixture_order(
            self.client, CONTROLLER, original, permit=still_oversized
        )
        return 0, cancelled, cancelled

    async def offer_close(self, quantity: float, keeper: int) -> None:
        if datetime.now(_SYDNEY).time() >= _CLOSE_CUTOFF:
            self.write("close-unavailable", "The 15:45 Sydney fixture cutoff has passed.")
            return
        terms = f"cancel keeper {keeper}, then " if keeper else ""
        close_terms = f"{terms}sell {quantity:g} BHP paper shares at market"
        self.write("close-offered", {"quantity": quantity, "keeper": keeper, "terms": close_terms})
        expected = f"CLOSE {keeper}" if keeper else f"CLOSE {quantity:g}"
        answer = await asyncio.to_thread(input, f"DS decision to {close_terms}. Type {expected}: ")
        approved = answer == expected and datetime.now(_SYDNEY).time() < _CLOSE_CUTOFF
        self.write("close-decision", {"operator": "DS", "approved": approved, "keeper": keeper})
        if not approved:
            return
        book = await self._read("before-close")
        if self._verified_holding(book) != quantity or {
            row["perm_id"] for row in book["orders"]
        } != ({keeper} if keeper else set()):
            raise ValueError("The paper book changed after the close decision.")
        if keeper:
            if await self._remaining_keeper(quantity) != keeper or self.keeper_order is None:
                raise ValueError("The selected keeper changed after the close decision.")
            if datetime.now(_SYDNEY).time() >= _CLOSE_CUTOFF:
                raise ValueError("The Sydney fixture cutoff passed before releasing the keeper.")

            def still_covers(row: Trade) -> bool:
                return (
                    row.order.permId == keeper
                    and self._keeper_remaining_size(row) == quantity
                    and row.orderStatus.filled == 0
                )

            if not await self._cancel_fixture_order(
                self.client, CONTROLLER, self.keeper_order, permit=still_covers
            ):
                raise ValueError("The keeper cancellation could not be confirmed.")
        elif self.keeper_order is not None:
            _, terminal = await self._order_evidence(self.client, CONTROLLER, self.keeper_order)
            if terminal is None:
                raise ValueError("The keeper could not be verified terminal. No sale was sent.")
        book = await self._read("after-keeper-cancel")
        if self._verified_holding(book) != quantity or book["orders"]:
            raise ValueError("The verified holding or order book changed during the close handoff.")
        sale = MarketOrder("SELL", quantity, account=ACCOUNT, tif="DAY", orderRef=uuid4().hex)
        perm_id = await self._wait(self._place(self.client, sale, close=True), market=True)
        flat = await self._read("after-close-sale")
        if (
            self._verified_holding(flat) != 0
            or flat["orders"]
            or sum(
                row["quantity"]
                for row in flat["executions"]
                if row["perm_id"] == perm_id and row["side"] in {"SLD", "SELL"}
            )
            != quantity
        ):
            raise ValueError("The closing fill and flat paper book could not both be confirmed.")

    async def _close_book(self, label: str, quantity: int) -> dict[str, Any]:
        book = await self._read(label, account_wide=True)
        holding = self._close_holding(book)
        if (holding if holding is not None else 0) != quantity or any(
            row["con_id"] != self.contract.conId and row["quantity"] != 0
            for row in (*book["positions_callbacks"], *book["positions_cache"])
        ):
            raise ValueError("The completed account book does not match the approved holding.")
        return book

    def _close_holding(self, book: dict[str, Any]) -> float | None:
        scoped = {
            key: [row for row in book[key] if row["con_id"] == self.contract.conId]
            for key in ("positions_callbacks", "positions_cache")
        }
        if not scoped["positions_callbacks"]:
            if any(row["quantity"] != 0 for row in scoped["positions_cache"]):
                raise ValueError("The position cache contradicts the omitted BHP holding.")
            return None
        return self._verified_holding(scoped)

    async def _confirm_close_keeper_cancel(self, keeper: Order) -> None:
        for attempt in range(4):
            completed = await self._fresh_completed_orders(self.client)
            terminals = [row for row in completed if row.order.permId == _CLOSE_KEEPER_ID]
            if terminals:
                if (
                    len(terminals) != 1
                    or not self._is_issued_trade(terminals[0], CONTROLLER, keeper, terminal=True)
                    or terminals[0].orderStatus.status not in {"Cancelled", "ApiCancelled"}
                    or terminals[0].order.filledQuantity != 0
                ):
                    raise ValueError("The keeper is not confirmed cancelled with zero fills.")
                self.write(
                    "close-keeper-terminal",
                    {
                        "perm_id": _CLOSE_KEEPER_ID,
                        "status": terminals[0].orderStatus.status,
                        "filled": terminals[0].order.filledQuantity,
                    },
                )
                return
            if attempt < 3:
                await asyncio.sleep(0.4)
        raise ValueError("The broker did not confirm the keeper cancellation.")

    async def close_existing(self) -> None:
        if self.contract.conId != _CLOSE_CON_ID:
            raise ValueError("The qualified contract differs from the approved BHP contract.")
        before = await self._close_book("close-before", QUANTITY)
        if [row["perm_id"] for row in before["orders"]] != [_CLOSE_KEEPER_ID]:
            raise ValueError("The approved keeper is not the only order in the paper account.")
        orders = await self._fresh_open_orders(self.client)
        if len(orders) != 1:
            raise ValueError("The fresh wire book must contain only the approved keeper.")
        row = orders[0]
        keeper = row.order
        self.keeper_order = keeper
        self.keeper_id = _CLOSE_KEEPER_ID
        self.keeper_price = _CLOSE_KEEPER_PRICE
        if (
            not self._is_issued_trade(row, CONTROLLER, keeper)
            or keeper.permId != _CLOSE_KEEPER_ID
            or keeper.orderId <= 0
            or sha256(keeper.orderRef.encode()).hexdigest() != _CLOSE_KEEPER_REF
            or self._keeper_remaining_size(row) != QUANTITY
            or row.orderStatus.filled != 0
        ):
            raise ValueError("The keeper's fresh wire identity or terms differ from approval.")
        self.require_account(self.client)
        if self.client.client.clientId != CONTROLLER:
            raise ValueError("Only the original owning client may cancel the keeper.")
        _require_close_window(85)
        self.write(
            "close-keeper-cancel-intent",
            {
                "client_id": CONTROLLER,
                "perm_id": keeper.permId,
                "order_id": keeper.orderId,
                "con_id": row.contract.conId,
                "account": keeper.account,
                "type": keeper.orderType,
                "side": keeper.action,
                "quantity": keeper.totalQuantity,
                "remaining": row.orderStatus.remaining,
                "filled": row.orderStatus.filled,
                "status": row.orderStatus.status,
                "price": keeper.auxPrice,
                "tif": keeper.tif,
                "oca_group": keeper.ocaGroup,
                "oca_type": keeper.ocaType,
            },
        )
        _require_close_window(85)
        self.client.cancelOrder(keeper)
        await self._confirm_close_keeper_cancel(keeper)

        handoff = await self._close_book("close-after-keeper", QUANTITY)
        if handoff["orders"] or any(
            fill["perm_id"] == _CLOSE_KEEPER_ID for fill in handoff["executions"]
        ):
            raise ValueError("Orders or a keeper fill remain after the cancel. No sale was sent.")
        if await self._fresh_open_orders(self.client):
            raise ValueError("An order appeared before the close sale. No sale was sent.")
        _require_close_window(1)
        sale = MarketOrder("SELL", QUANTITY, account=ACCOUNT, tif="DAY", orderRef=uuid4().hex)
        perm_id = await self._wait(self._place(self.client, sale, close=True), market=True)
        flat = await self._close_book("final-book", 0)
        fills = [fill for fill in flat["executions"] if fill["perm_id"] == perm_id]
        if (
            flat["orders"]
            or any(
                not fill["execution_id"]
                or fill["side"] not in {"SLD", "SELL"}
                or not math.isfinite(fill["quantity"])
                or fill["quantity"] <= 0
                for fill in fills
            )
            or len({fill["execution_id"] for fill in fills}) != len(fills)
            or sum(fill["quantity"] for fill in fills) != QUANTITY
        ):
            raise ValueError("The closing fill and flat paper book could not both be confirmed.")
        remaining = await self._fresh_open_orders(self.client)
        self.require_account(self.client)
        self.write(
            "close-final-open-orders",
            [{"perm_id": row.order.permId, "status": row.orderStatus.status} for row in remaining],
        )
        if remaining:
            raise ValueError("A working order appeared during final close verification.")
        if _close_seconds_remaining() <= 0:
            raise ValueError("The flat result was not verified before 15:45 Sydney.")
        self.last_quantity = 0
        self.write("last-verified-holding", self.last_quantity)

    async def finish(self, *, linked: bool) -> None:
        if not self.issued:
            return
        preserved = self.keeper_order if linked else None
        complete = True
        try:
            for client, owner, order in self.issued:
                if order is not preserved:
                    complete = await self._cancel_fixture_order(client, owner, order) and complete
            await self._ensure_connected(self.client, CONTROLLER)
            book = await self._read("cleanup-book")
            quantity = (
                self._verified_holding(book) if not linked or book["positions_callbacks"] else None
            )
            if linked:
                earlier_orders_terminal = complete
                keeper, absent, keeper_clean = await self._finish_keeper(quantity)
                complete = complete and keeper_clean
                if quantity is not None:
                    quantity = self.last_quantity
                if absent and preserved is not None and quantity is not None:
                    book = await self._read("after-keeper-review")
                    quantity = self._verified_holding(book) if book["positions_callbacks"] else None
                possibly_unprotected = quantity is None or (
                    quantity > 0 and not keeper and not absent
                )
                self.write(
                    "protection-at-close",
                    {
                        "holding": quantity,
                        "last_verified_holding": self.last_quantity,
                        "keeper": keeper,
                        "unprotected": quantity is not None and quantity > 0 and absent,
                        "possibly_unprotected": possibly_unprotected,
                    },
                )
                if possibly_unprotected:
                    print(
                        "The paper holding may be unprotected. See the verified holding "
                        "and keeper evidence before deciding on a close.",
                        file=sys.stderr,
                    )
                if quantity is not None and quantity > 0 and not earlier_orders_terminal:
                    self.write("close-unavailable", "An earlier fixture order is unresolved.")
                if quantity is not None and quantity > 0 and earlier_orders_terminal:
                    before_close = len(self.issued)
                    try:
                        await self.offer_close(quantity, keeper)
                    finally:
                        for client, owner, order in self.issued[before_close:]:
                            complete = (
                                await self._cancel_fixture_order(client, owner, order) and complete
                            )
            if not complete:
                raise ValueError("The broker did not verify every fixture order.")
        finally:
            try:
                final = await self._read("final-book")
                if not linked or final["positions_callbacks"]:
                    self._verified_holding(final)
                self.write("last-verified-holding", self.last_quantity)
            except Exception as exc:
                self.write(
                    "final-book-unavailable",
                    {"reason": str(exc), "last_verified_holding": self.last_quantity},
                )
                raise

    async def snapshot_linked(self, keeper: int) -> None:
        await self._verify_stops("final-protected-holding", {keeper})


async def execute_fixture(
    fixture: PaperOrders, request: str, prices: tuple[float | None, ...]
) -> None:
    if request == "close-only":
        try:
            _require_close_window(85)
            async with asyncio.timeout(_close_seconds_remaining()):
                await fixture.start()
                await fixture.close_existing()
        except Exception as exc:
            fixture.write("fixture-failure", {"reason": str(exc), "holding": fixture.last_quantity})
            if fixture.client.isConnected() and fixture.contract.conId == _CLOSE_CON_ID:
                try:
                    final = await fixture._read("final-book", account_wide=True)
                    if fixture._close_holding(final) is None:
                        fixture.write("final-holding-omitted", True)
                    fixture.write("last-verified-holding", fixture.last_quantity)
                except Exception as read_error:
                    fixture.write(
                        "final-book-unavailable",
                        {"reason": str(read_error), "last_verified_holding": fixture.last_quantity},
                    )
            raise
        finally:
            fixture.client.disconnect()
        return

    try:
        await fixture.start()
        if request == "linked":
            await run_linked(fixture, *prices)
        else:
            await run_explicit_zero(fixture)
    except Exception as exc:
        fixture.write("fixture-failure", {"reason": str(exc), "holding": fixture.last_quantity})
        raise
    finally:
        try:
            await fixture.finish(linked=request == "linked")
        finally:
            if fixture.origin is not None:
                fixture.origin.disconnect()
            fixture.client.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", choices=APPROVALS)
    parser.add_argument("--approval", required=True)
    parser.add_argument("--approved-commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--keeper", type=float)
    parser.add_argument("--extra-stop", type=float)
    parser.add_argument("--target", type=float)
    args = parser.parse_args()
    if args.approval != APPROVALS[args.request]:
        parser.error("The named DS approval must match the scripted request.")
    commit = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        text=True,
        timeout=10,
    ).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", args.approved_commit) or commit != args.approved_commit:
        parser.error("The checkout does not match the approved full commit.")
    if subprocess.check_output(
        ["git", "-C", str(ROOT), "status", "--porcelain=v1", "--untracked-files=all"],
        text=True,
        timeout=10,
    ):
        parser.error("The evidence checkout is dirty.")
    output = args.output.resolve()
    if any((path / ".git").exists() for path in output.parents):
        parser.error("A fresh private evidence path outside Git is required.")
    prices = (args.keeper, args.extra_stop, args.target)
    if args.request == "linked" and any(
        value is None or not math.isfinite(value) or value <= 0 for value in prices
    ):
        parser.error("The three approved fixture prices are required.")
    extra = (
        f" then keeper stop {prices[0]}, extra stop {prices[1]} and linked target {prices[2]}. "
        "Each sells 20 paper shares. Before resolution, the extra orders increase sell exposure. "
        "The successful end state is still long 20 with the keeper."
        if args.request == "linked"
        else " then one 20-share market SELL. No stop is placed. The successful end state is flat."
    )
    if args.request == "close-only":
        if any(value is not None for value in prices):
            parser.error("The existing keeper price is pinned for this approval.")
        print(
            f"{args.approval}\nPaper account {ACCOUNT}, BHP.AX: cancel keeper {_CLOSE_KEEPER_ID} "
            f"(20 shares at AUD {_CLOSE_KEEPER_PRICE:.2f}) through client {CONTROLLER}, then "
            "sell 20 shares once at market and verify flat before 15:45 Sydney."
        )
    else:
        print(f"{args.approval}\nPaper account {ACCOUNT}, BHP.AX: one 20-share market BUY" + extra)
    if (
        input("Trading must remain suspended. Authorize this exact fixture? Type APPROVE: ")
        != "APPROVE"
    ):
        return 2
    state = output.with_suffix(".state")
    with output.open("x", encoding="utf-8") as handle:

        def write(step: str, evidence: Any) -> None:
            handle.write(
                json.dumps(
                    {
                        "step": step,
                        "utc": datetime.now(UTC).isoformat(),
                        "evidence": evidence,
                    },
                    default=str,
                )
                + "\n"
            )
            handle.flush()
            os.fsync(handle.fileno())

        write(
            "approval",
            {
                "name": args.approval,
                "commit": commit,
                "account": ACCOUNT,
                "decision": "APPROVE",
                "host": HOST,
                "port": PORT,
                "client_id": CONTROLLER,
            },
        )
        state.mkdir(exist_ok=False)
        fixture = PaperOrders(write, state)

        try:
            with ApplicationLock():
                if args.request == "close-only":
                    write("application-lock-acquired", {"ds_attested_trading_suspended": True})
                asyncio.run(execute_fixture(fixture, args.request, prices))
        except Exception as exc:
            write("stopped", {"reason": str(exc), "last_verified_holding": fixture.last_quantity})
            print(
                f"Fixture stopped. Last verified holding: {fixture.last_quantity!s}. {exc}",
                file=sys.stderr,
            )
            return 1
        write("complete", args.request)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
