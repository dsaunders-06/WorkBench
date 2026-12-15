"""Operator-selected resolution for duplicate or oversized protective sell stops."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from collections import defaultdict
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from qat.data.broker.adapter import (
    BrokerAdapter,
    Position,
    RestingOrder,
    SelectedStopRefused,
    is_protective_leg,
)
from qat.domain.oms.resting_order_anomaly import RestingOrderAnomalyStore
from qat.domain.oms.resting_orders import (
    TERMINAL_STATUSES,
    WORKING_STATUSES,
    unjustified_resting_risk,
)
from qat.domain.risk_engine.kill_switch import KillSwitch

logger = logging.getLogger(__name__)
_STOP_TYPES = frozenset({"STP", "STP LMT", "TRAIL", "TRAIL LIMIT"})
_CONFIRMED_WORKING = frozenset({"Submitted", "PreSubmitted"})
_CANCELLED = frozenset({"Cancelled", "ApiCancelled"})
_TOLERANCE = 1e-6


def is_sell_stop(order: RestingOrder) -> bool:
    return order.side.lower() == "sell" and order.order_type.upper() in _STOP_TYPES


def _partly_filled(order: RestingOrder) -> bool:
    return order.filled_quantity != 0 or (
        order.quantity > 0
        and order.total_quantity > 0
        and not math.isclose(order.quantity, order.total_quantity, rel_tol=0, abs_tol=_TOLERANCE)
    )


def _covers(order: RestingOrder, held: float) -> bool:
    return (
        order.status in _CONFIRMED_WORKING
        and order.stop_price is not None
        and math.isfinite(order.stop_price)
        and order.stop_price > 0
        and not _partly_filled(order)
        and math.isclose(order.quantity, held, rel_tol=0, abs_tol=_TOLERANCE)
    )


def _find(orders: list[RestingOrder], perm_id: int) -> RestingOrder | None:
    matches = [order for order in orders if order.perm_id == perm_id]
    return matches[0] if len(matches) == 1 else None


def same_working_order(current: RestingOrder, expected: RestingOrder) -> bool:
    """Only Submitted and PreSubmitted may differ on an authorized selection."""
    return (
        current.status in _CONFIRMED_WORKING
        and expected.status in _CONFIRMED_WORKING
        and replace(current, status=expected.status) == expected
    )


def is_parent(parent: RestingOrder, child: RestingOrder) -> bool:
    if parent == child or parent.account != child.account:
        return False
    return bool(
        (child.parent_perm_id and child.parent_perm_id == parent.perm_id)
        or (
            child.parent_order_id
            and child.parent_order_id == parent.broker_order_id
            and child.owner_client_id == parent.owner_client_id
        )
    )


def related_orders(
    stops: tuple[RestingOrder, ...],
    orders: list[RestingOrder],
) -> tuple[RestingOrder, ...]:
    others = [
        order for order in orders if order not in stops and order.status not in TERMINAL_STATUSES
    ]
    found = []
    seeds = list(stops)
    while seeds:
        seed = seeds.pop()
        linked = [
            order
            for order in others
            if is_parent(seed, order)
            or is_parent(order, seed)
            or (
                seed.oca_group
                and seed.account == order.account
                and seed.oca_group == order.oca_group
            )
        ]
        found.extend(linked)
        seeds.extend(linked)
        others = [order for order in others if order not in linked]
    return tuple(sorted(found, key=lambda order: (order.perm_id, order.order_id)))


def _kept_terms(order: RestingOrder, expected: RestingOrder) -> bool:
    return (
        order.perm_id == expected.perm_id
        and order.account == expected.account
        and order.con_id == expected.con_id
        and order.owner_client_id == expected.owner_client_id
        and order.order_type == expected.order_type
        and order.stop_price == expected.stop_price
        and order.limit_price == expected.limit_price
        and order.oca_group == expected.oca_group
        and order.oca_type == expected.oca_type
        and order.tif == expected.tif
        and order.parent_perm_id == expected.parent_perm_id
        and order.parent_order_id == expected.parent_order_id
    )


def validate_cancel_effects(
    orders: list[RestingOrder],
    selected: tuple[RestingOrder, ...],
    retained: RestingOrder,
    holding: float,
) -> None:
    active = [order for order in orders if order.status not in TERMINAL_STATUSES]
    if any(is_parent(order, child) for order in selected for child in active):
        raise SelectedStopRefused("A working parent order cannot be cancelled.")
    if any(is_parent(order, retained) for order in active):
        raise SelectedStopRefused("The retained stop depends on a working parent.")
    remaining = [order for order in active if order not in selected]
    sells = [
        order
        for order in remaining
        if order.symbol == retained.symbol and order.side.lower() == "sell"
    ]
    if any(not math.isfinite(order.quantity) or order.quantity <= 0 for order in sells):
        raise SelectedStopRefused("The remaining sell quantity could not be proved.")
    if sum(order.quantity for order in sells) > holding + _TOLERANCE:
        raise SelectedStopRefused(
            "Remaining sell quantity would exceed the holding. Select each excess order."
        )
    stops = [order for order in sells if is_sell_stop(order)]
    if (
        len(stops) != 1
        or _find(orders, retained.perm_id) is None
        or not same_working_order(stops[0], retained)
    ):
        raise SelectedStopRefused("The action must leave exactly one covering stop.")
    if any(
        order.oca_group and peer.oca_group == order.oca_group and peer.account == order.account
        for order in selected
        for peer in remaining
    ):
        raise SelectedStopRefused(
            "The OCA group contains an unselected order that could be affected."
        )


@dataclass(frozen=True, slots=True)
class DuplicateStopAlert:
    symbol: str
    held_quantity: float | None
    stops: tuple[RestingOrder, ...]
    qat_perm_ids: tuple[int, ...]
    recommended_perm_id: int | None
    linked_orders: tuple[RestingOrder, ...] = ()

    @property
    def orders(self) -> tuple[RestingOrder, ...]:
        return tuple(sorted((*self.stops, *self.linked_orders), key=lambda order: order.perm_id))


class DuplicateStopResolution:
    def __init__(
        self,
        broker: BrokerAdapter,
        quarantines: RestingOrderAnomalyStore,
        kill_switch: KillSwitch,
        data_dir: str | Path,
        timeout: float,
    ) -> None:
        self.broker = broker
        self.quarantines = quarantines
        self.kill_switch = kill_switch
        self.path = Path(data_dir) / "duplicate_stop_resolutions.jsonl"
        self.timeout = timeout
        self.active: dict[str, DuplicateStopAlert] = {}
        self.pending: dict[str, tuple[tuple[int, ...], int]] = {}
        self.closed: dict[str, DuplicateStopAlert] = {}
        self.pending_kept: dict[str, RestingOrder] = {}
        self.notices: dict[str, str] = {}
        self.journal_error: str | None = None
        try:
            if self.path.exists():
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    self._replay(json.loads(line))
        except (ValueError, TypeError, AttributeError, KeyError, OSError):
            self.journal_error = "Protective-stop audit journal is unreadable. Get DS review."
            logger.exception(self.journal_error)

    def _replay(self, event: dict[str, Any]) -> None:
        symbol = event["symbol"]
        result = event["result"]
        if result == "detected":
            self.closed.pop(symbol, None)
            self.active[symbol] = DuplicateStopAlert(
                symbol,
                event["held_quantity"],
                tuple(RestingOrder(**row) for row in event["stops_shown"]),
                tuple(event["qat_perm_ids"]),
                event["recommendation"],
                tuple(RestingOrder(**row) for row in event.get("linked_orders", [])),
            )
        elif result in {"authorized", "uncertain"}:
            selection = event["selection"]
            ids = selection.get("cancel_perm_ids") or [selection["cancel_perm_id"]]
            self.pending[symbol] = (tuple(ids), selection["keep_perm_id"])
            row = event.get("keep_expected")
            if row is None and symbol not in self.pending_kept:
                row = next(
                    (
                        item
                        for item in event["stops_shown"]
                        if item["perm_id"] == selection["keep_perm_id"]
                    ),
                    None,
                )
            if row is not None:
                self.pending_kept[symbol] = RestingOrder(**row)
            self.notices[symbol] = (
                event["message"]
                if result == "uncertain"
                else "Cancellation outcome needs a recheck."
            )
        elif result in {"confirmed", "condition-cleared", "condition-cleared-no-working-sells"}:
            self.pending.pop(symbol, None)
            self.pending_kept.pop(symbol, None)
            alert = self.active.pop(symbol, None)
            if alert is not None:
                self.closed[symbol] = alert
            self.notices.pop(symbol, None)
        elif result == "quarantine-cleared":
            self.closed.pop(symbol, None)
        elif result == "more-stops":
            self.pending.pop(symbol, None)
            self.pending_kept.pop(symbol, None)
            self.notices[symbol] = event["message"]
        elif result == "binding-uncertain":
            self.notices[symbol] = event["message"]
        elif result == "refused":
            self.notices[symbol] = event["message"]
            if event.get("before") and event.get("clears_intent"):
                self.pending.pop(symbol, None)
                self.pending_kept.pop(symbol, None)

    def _append(self, event: dict[str, Any]) -> None:
        if self.journal_error:
            raise OSError(self.journal_error)
        row = json.dumps({"time_utc": datetime.now(UTC).isoformat(), **event})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(row + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._replay(event)

    def observe(
        self, orders: list[RestingOrder], positions: list[Position], expected_entries: set[str]
    ) -> None:
        stops_by_symbol: dict[str, list[RestingOrder]] = defaultdict(list)
        holdings_by_symbol: dict[str, list[Position]] = defaultdict(list)
        for pos in positions:
            holdings_by_symbol[pos.symbol].append(pos)
        for order in orders:
            if order.status in WORKING_STATUSES and is_sell_stop(order):
                stops_by_symbol[order.symbol].append(order)

        owner = getattr(self.broker, "owns_resting_order", None)
        for symbol, stops in stops_by_symbol.items():
            matches = holdings_by_symbol[symbol]
            held = (
                matches[0].quantity
                if len(matches) == 1
                and matches[0].qat_holding
                and math.isfinite(matches[0].quantity)
                else None
            )
            total = sum(
                stop.quantity if stop.quantity > 0 else stop.total_quantity for stop in stops
            )
            if len(stops) == 1 and (
                symbol in expected_entries or held is None or total <= max(held, 0) + _TOLERANCE
            ):
                continue
            ordered_stops = tuple(sorted(stops, key=lambda stop: (stop.perm_id, stop.order_id)))
            known = tuple(
                stop.perm_id
                for stop in ordered_stops
                if stop.perm_id and callable(owner) and owner(stop)
            )
            covering = [
                stop.perm_id
                for stop in ordered_stops
                if stop.perm_id in known and held is not None and held > 0 and _covers(stop, held)
            ]
            linked = related_orders(ordered_stops, orders)
            alert = DuplicateStopAlert(
                symbol,
                held,
                ordered_stops,
                known,
                covering[0] if len(covering) == 1 else None,
                linked,
            )
            if self.active.get(symbol) != alert:
                self.active[symbol] = alert
                try:
                    self._append(self._event(alert, "detected"))
                except OSError:
                    self.journal_error = (
                        "Could not record the protective-stop alert. Get DS review."
                    )
                    logger.exception(self.journal_error)
            if not self.quarantines.get(symbol):
                self.quarantines.declare(
                    symbol=symbol,
                    reason="Protective sell stops require operator resolution",
                    declared_by="order-reconciler",
                    excess=max(0, total - held) if held is not None else total,
                )

    @staticmethod
    def _event(alert: DuplicateStopAlert, result: str) -> dict[str, Any]:
        return {
            "symbol": alert.symbol,
            "held_quantity": alert.held_quantity,
            "stops_shown": [asdict(stop) for stop in alert.stops],
            "linked_orders": [asdict(order) for order in alert.linked_orders],
            "qat_perm_ids": alert.qat_perm_ids,
            "recommendation": alert.recommended_perm_id,
            "result": result,
        }

    async def recheck_conditions(
        self,
        orders: list[RestingOrder],
        session: int | None,
        diverged: set[str],
    ) -> set[str]:
        """Resolve a vanished condition only with broker evidence from this scan's session."""
        read_session = getattr(self.broker, "open_order_session", None)
        reader = getattr(self.broker, "execution_positions", None)
        if session is None or not callable(read_session) or not callable(reader):
            return set()
        active = {
            symbol: alert for symbol, alert in self.active.items() if symbol not in self.pending
        }
        closed = {symbol: alert for symbol, alert in self.closed.items() if symbol not in diverged}
        candidates = [
            (
                symbol,
                alert,
                [
                    order
                    for order in orders
                    if order.symbol == symbol
                    and is_sell_stop(order)
                    and order.status not in TERMINAL_STATUSES
                ],
            )
            for symbol, alert in {**active, **closed}.items()
        ]
        candidates = [
            (symbol, alert, stops) for symbol, alert, stops in candidates if len(stops) <= 1
        ]
        if not candidates:
            return set()
        try:
            async with asyncio.timeout(self.timeout):
                positions: list[Position] = await reader()
                self._require_session(read_session, session)
        except Exception:
            logger.warning("Duplicate-stop condition recheck is unavailable", exc_info=True)
            return set()
        releasable = set()
        for symbol, alert, stops in candidates:
            if closed.get(symbol) is alert and self.closed.get(symbol) is alert:
                result = "quarantine-cleared"
            elif self.active.get(symbol) is alert and symbol not in self.pending:
                result = "condition-cleared"
            else:
                continue

            rows = [pos for pos in positions if pos.symbol == symbol]
            symbol_orders = [order for order in orders if order.symbol == symbol]
            holding = None
            if not rows:
                if any(
                    order.side.lower() == "sell" and order.status not in TERMINAL_STATUSES
                    for order in symbol_orders
                ):
                    continue
                if result == "condition-cleared":
                    result = "condition-cleared-no-working-sells"
            elif len(rows) == 1:
                pos = rows[0]
                if (
                    not pos.qat_holding
                    or not pos.account
                    or pos.con_id <= 0
                    or not math.isfinite(pos.quantity)
                    or pos.quantity < 0
                    or not any(self._same_holding(order, pos) for order in alert.stops)
                    or any(
                        not self._same_holding(stop, pos)
                        or stop.status not in _CONFIRMED_WORKING
                        or not math.isfinite(stop.quantity)
                        or stop.quantity <= 0
                        or stop.quantity > pos.quantity + _TOLERANCE
                        for stop in stops
                    )
                ):
                    continue
                holding = asdict(pos)
            else:
                continue
            if result == "quarantine-cleared" and unjustified_resting_risk(symbol_orders, rows):
                continue
            try:
                self._append(
                    {
                        **self._event(alert, result),
                        "operator": "same-session order reconciler",
                        "after": {
                            "session": session,
                            "holding": holding,
                            "orders": [asdict(order) for order in symbol_orders],
                        },
                    }
                )
            except OSError:
                logger.exception("Could not journal broker evidence for %s", symbol)
                continue
            if result == "quarantine-cleared":
                releasable.add(symbol)
        return releasable

    async def _positions(
        self, broker: BrokerAdapter, symbol: str, evidence: dict[str, Any]
    ) -> Position:
        reader = getattr(broker, "execution_positions", None)
        if not callable(reader):
            raise SelectedStopRefused("Completed position requests are unavailable.")
        positions: list[Position] = await reader()
        rows = [pos for pos in positions if pos.symbol == symbol]
        evidence["positions"] = [asdict(pos) for pos in rows]
        if (
            len(rows) != 1
            or not rows[0].qat_holding
            or not math.isfinite(rows[0].quantity)
            or rows[0].quantity <= 0
            or not rows[0].account
            or rows[0].con_id <= 0
        ):
            raise SelectedStopRefused("The QAT holding could not be confirmed.")
        evidence["holding"] = asdict(rows[0])
        return rows[0]

    @staticmethod
    def _same_holding(order: RestingOrder, pos: Position) -> bool:
        return (
            order.symbol == pos.symbol
            and order.account == pos.account
            and order.con_id == pos.con_id
        )

    @staticmethod
    def _require_session(read_session: Callable[[], int], session: int) -> None:
        if read_session() != session:
            raise SelectedStopRefused("The open-order session changed.")

    async def _preflight(
        self,
        broker: BrokerAdapter,
        alert: DuplicateStopAlert,
        ids: tuple[int, ...],
        keep_id: int,
        read_session: Callable[[], int],
        session: int,
        evidence: dict[str, Any],
    ) -> tuple[tuple[RestingOrder, ...], RestingOrder]:
        orders = await broker.open_orders()
        evidence["orders"] = [asdict(order) for order in orders if order.symbol == alert.symbol]
        pos = await self._positions(broker, alert.symbol, evidence)
        self._require_session(read_session, session)
        selected = []
        shown = list(alert.orders)
        for perm_id in ids:
            order = _find(orders, perm_id)
            if order is None:
                raise SelectedStopRefused("A selected order is no longer uniquely present.")
            if _partly_filled(order):
                raise SelectedStopRefused("A selected order is partly filled.")
            if not math.isfinite(order.quantity) or order.quantity <= 0:
                raise SelectedStopRefused("A selected order has no verified remaining quantity.")
            expected = _find(shown, perm_id)
            if expected is None or not same_working_order(order, expected):
                raise SelectedStopRefused("A selected order changed. Review the latest order book.")
            if not is_protective_leg(order) or not self._same_holding(order, pos):
                raise SelectedStopRefused("A selected order does not match the QAT holding.")
            selected.append(order)
        retained = _find(orders, keep_id)
        expected = _find(shown, keep_id)
        if (
            retained is None
            or not is_sell_stop(retained)
            or retained.status not in _CONFIRMED_WORKING
        ):
            raise SelectedStopRefused("The stop selected to keep is not working.")
        if not self._same_holding(retained, pos) or not _covers(retained, pos.quantity):
            raise SelectedStopRefused("The retained stop does not safely cover the full holding.")
        if expected is None or not _kept_terms(retained, expected):
            raise SelectedStopRefused("The retained stop's terms changed.")
        acted = tuple(selected)
        validate_cancel_effects(orders, acted, retained, pos.quantity)
        return acted, retained

    async def _verify(
        self,
        broker: BrokerAdapter,
        expected: RestingOrder,
        ids: tuple[int, ...],
        read_session: Callable[[], int],
        session: int,
        evidence: dict[str, Any],
    ) -> None:
        symbol = expected.symbol
        for attempt in range(3):
            orders = await broker.open_orders()
            evidence["orders"] = [asdict(order) for order in orders if order.symbol == symbol]
            observed = {
                perm_id: [order for order in orders if order.perm_id == perm_id] for perm_id in ids
            }
            needs_completion = {
                perm_id
                for perm_id, matches in observed.items()
                if not matches
                or (
                    len(matches) == 1
                    and matches[0].status in _CANCELLED
                    and matches[0].filled_quantity is None
                )
            }
            reader = getattr(broker, "completed_orders", None)
            completed: list[RestingOrder] = (
                await reader() if needs_completion and callable(reader) else []
            )
            terminals = [
                _find(completed if perm_id in needs_completion else orders, perm_id)
                for perm_id in ids
            ]

            evidence["cancelled_orders"] = [
                asdict(order) if order is not None else None for order in terminals
            ]
            pos = await self._positions(broker, symbol, evidence)
            self._require_session(read_session, session)
            retained = _find(orders, expected.perm_id)
            if (
                all(
                    order is not None
                    and order.status in _CANCELLED
                    and order.filled_quantity == 0
                    and self._same_holding(order, pos)
                    for order in terminals
                )
                and retained is not None
                and self._same_holding(retained, pos)
                and _kept_terms(retained, expected)
                and _covers(retained, pos.quantity)
            ):
                validate_cancel_effects(orders, (), retained, pos.quantity)
                return
            if attempt < 2:
                await asyncio.sleep(0.5)
        raise SelectedStopRefused(
            "Broker evidence did not confirm every cancel and one covering stop."
        )

    async def preview_manual_binding(self, alert: DuplicateStopAlert) -> tuple[RestingOrder, ...]:
        read = getattr(self.broker, "preview_manual_binding", None)
        if self.active.get(alert.symbol) != alert or not callable(read):
            raise SelectedStopRefused(
                "A current alert and an IBKR manual binding inventory are required."
            )
        orders: tuple[RestingOrder, ...] = await read()
        shown = {order.perm_id for order in alert.orders if not order.broker_order_id}
        if not shown.intersection(order.perm_id for order in orders):
            raise SelectedStopRefused(
                "IBKR did not identify a bindable order. Mobile, Client Portal, and IBKR Desktop "
                "manual binding is not documented. "
                "https://www.interactivebrokers.com/docs/tws-api/doc/order-management/open-orders"
            )
        return orders

    async def confirm_manual_binding(
        self,
        alert: DuplicateStopAlert,
        approved: tuple[RestingOrder, ...],
        operator: str,
    ) -> str:
        event = {
            **self._event(alert, "binding-authorized"),
            "operator": operator.strip(),
            "resolution_id": uuid4().hex,
            "scope": [asdict(order) for order in approved],
        }
        started = False

        def authorize() -> None:
            nonlocal started
            self._append(event)
            started = True

        try:
            bind = getattr(self.broker, "bind_manual_orders", None)
            if not operator.strip() or not approved or not callable(bind):
                raise SelectedStopRefused(
                    "An attributed binding decision and a shown scope are required."
                )
            if self.active.get(alert.symbol) != alert or alert.symbol in self.pending:
                raise SelectedStopRefused("The alert changed or has an unresolved cancellation.")
            async with asyncio.timeout(self.timeout):
                bound = await bind(approved, authorize)
            self._append(
                {**event, "result": "binding-confirmed", "after": [asdict(row) for row in bound]}
            )
        except asyncio.CancelledError:
            if started:
                self._binding_uncertain(event, alert.symbol)
            raise
        except Exception as exc:
            if started:
                return self._binding_uncertain(event, alert.symbol)
            message = str(exc) or "The binding could not be started."
            self._append({**event, "result": "binding-refused", "message": message})
            return message
        return "Manual orders were bound. Review the updated alert before any cancellation."

    def _binding_uncertain(self, event: dict[str, Any], symbol: str) -> str:
        message = f"IBKR did not confirm the manual binding scope for {symbol}. No cancel was sent."
        self.notices[symbol] = message
        try:
            self.kill_switch.trip(message)
        finally:
            self._append({**event, "result": "binding-uncertain", "message": message})
        return message

    async def resolve(
        self,
        alert: DuplicateStopAlert,
        operator: str,
        ids: tuple[int, ...],
        keep_id: int | None,
        *,
        recheck: bool = False,
    ) -> str:
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}
        event: dict[str, Any] = {
            **self._event(alert, "refused"),
            "operator": operator.strip(),
            "resolution_id": uuid4().hex,
            "selection": {"cancel_perm_ids": ids, "keep_perm_id": keep_id},
            "before": before,
            "after": after,
        }
        result = "refused"
        started = False
        clears_intent = False
        try:
            if self.journal_error:
                raise SelectedStopRefused(self.journal_error)
            if not operator.strip():
                raise SelectedStopRefused(
                    "Configure an operator name before resolving protective stops."
                )
            if self.active.get(alert.symbol) != alert:
                raise SelectedStopRefused(
                    "The alert changed. Reopen the latest protective-stop list."
                )
            if not ids and keep_id is None and not recheck:
                result, message = "deferred", "The orders were left in place."
            else:
                if (
                    not ids
                    or not keep_id
                    or keep_id in ids
                    or len(set(ids)) != len(ids)
                    or 0 in ids
                ):
                    raise SelectedStopRefused("Choose different orders with broker permanent IDs.")
                shown = list(alert.orders)
                if recheck:
                    if self.pending.get(alert.symbol) != (ids, keep_id):
                        raise SelectedStopRefused("There is no matching cancellation to recheck.")
                    previous = self.pending_kept.get(alert.symbol)
                    if previous is None:
                        raise SelectedStopRefused(
                            "The previous retained stop cannot be identified."
                        )
                    expected = previous
                    route = nullcontext(self.broker)
                else:
                    if alert.symbol in self.pending:
                        raise SelectedStopRefused(
                            "Recheck the previous cancellation before sending another."
                        )
                    selected = tuple(order for order in shown if order.perm_id in ids)
                    if len(selected) != len(ids) or _find(shown, keep_id) is None:
                        raise SelectedStopRefused("Choose only orders shown to the operator.")
                    owner_route = getattr(self.broker, "protective_cancel_session", None)
                    route = (
                        owner_route(selected) if callable(owner_route) else nullcontext(self.broker)
                    )
                async with route as broker:
                    read_session = getattr(broker, "open_order_session", None)
                    cancel = getattr(broker, "cancel_selected_orders", None)
                    session = read_session() if callable(read_session) else None
                    if not callable(read_session) or not isinstance(session, int):
                        raise SelectedStopRefused(
                            "The broker does not identify the current session."
                        )
                    if not recheck:
                        if not callable(cancel):
                            raise SelectedStopRefused(
                                "This broker cannot cancel the selected orders."
                            )
                        async with asyncio.timeout(self.timeout):
                            acted, expected = await self._preflight(
                                broker, alert, ids, keep_id, read_session, session, before
                            )
                            if expected is None:
                                raise SelectedStopRefused(
                                    "The retained stop could not be verified."
                                )
                            before["session"] = session
                            event["keep_expected"] = asdict(expected)
                            self._append({**event, "result": "authorized"})
                            started = True
                            await cancel(acted, expected, session)
                    started = True
                    after["session"] = session
                    async with asyncio.timeout(self.timeout):
                        await self._verify(broker, expected, ids, read_session, session, after)
                result, message = (
                    "confirmed",
                    "The selected cancellations and covering stop were confirmed.",
                )
        except SelectedStopRefused as exc:
            message = str(exc)
            clears_intent = started and not after and not recheck
            if clears_intent:
                started = False
        except asyncio.CancelledError:
            if started:
                self._uncertain(alert.symbol, event, "Verification was interrupted.")
            raise
        except Exception as exc:
            message = str(exc) or type(exc).__name__
        if started and result != "confirmed":
            return self._uncertain(alert.symbol, event, message)
        try:
            self._append(
                {**event, "result": result, "message": message, "clears_intent": clears_intent}
            )
        except OSError:
            logger.exception("Could not record protective-stop decision")
            if started:
                return self._uncertain(alert.symbol, event, "The audit result could not be stored.")
            return "The decision could not be recorded. No cancellation was sent."
        return message

    def _uncertain(self, symbol: str, event: dict[str, Any], reason: str) -> str:
        message = f"Could not confirm {symbol} protective-stop cancellation: {reason}"
        self.notices[symbol] = message
        try:
            self.kill_switch.trip(message)
        except OSError:
            logger.exception("Could not persist the protective-stop halt")
        try:
            self._append({**event, "result": "uncertain", "message": message})
        except OSError:
            self.journal_error = "Could not record the protective-stop result. Get DS review."
            logger.exception(self.journal_error)
        return message
