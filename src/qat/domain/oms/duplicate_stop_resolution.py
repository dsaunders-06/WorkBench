"""Operator-selected resolution for duplicate or oversized protective sell stops."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from qat.data.broker.adapter import BrokerAdapter, Position, RestingOrder, SelectedStopRefused
from qat.domain.oms.resting_order_anomaly import RestingOrderAnomalyStore
from qat.domain.oms.resting_orders import TERMINAL_STATUSES, WORKING_STATUSES
from qat.domain.risk_engine.kill_switch import KillSwitch

logger = logging.getLogger(__name__)
_STOP_TYPES = frozenset({"STP", "STP LMT", "TRAIL", "TRAIL LIMIT"})
_CONFIRMED_WORKING = frozenset({"Submitted", "PreSubmitted"})
_CANCELLED = frozenset({"Cancelled", "ApiCancelled"})
_TOLERANCE = 1e-6


def is_sell_stop(order: RestingOrder) -> bool:
    return order.side.lower() == "sell" and order.order_type.upper() in _STOP_TYPES


def _partly_filled(order: RestingOrder) -> bool:
    return order.filled_quantity != 0 or (0 < order.quantity < order.total_quantity - _TOLERANCE)


def _covers(order: RestingOrder, held: float) -> bool:
    return (
        order.status in _CONFIRMED_WORKING
        and not _partly_filled(order)
        and math.isclose(order.quantity, held, rel_tol=0, abs_tol=_TOLERANCE)
    )


def _find(orders: list[RestingOrder], perm_id: int) -> RestingOrder | None:
    matches = [order for order in orders if order.perm_id == perm_id]
    return matches[0] if len(matches) == 1 else None


@dataclass(frozen=True, slots=True)
class DuplicateStopAlert:
    symbol: str
    held_quantity: float | None
    stops: tuple[RestingOrder, ...]
    qat_perm_ids: tuple[int, ...]
    recommended_perm_id: int | None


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
        self.pending: dict[str, tuple[int, int]] = {}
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
            self.active[symbol] = DuplicateStopAlert(
                symbol,
                event["held_quantity"],
                tuple(RestingOrder(**row) for row in event["stops_shown"]),
                tuple(event["qat_perm_ids"]),
                event["recommendation"],
            )
        elif result in {"authorized", "uncertain"}:
            selection = event["selection"]
            self.pending[symbol] = (selection["cancel_perm_id"], selection["keep_perm_id"])
            self.notices[symbol] = (
                event["message"]
                if result == "uncertain"
                else "Cancellation outcome needs a recheck."
            )
        elif result == "confirmed":
            self.pending.pop(symbol, None)
            self.active.pop(symbol, None)
            self.notices.pop(symbol, None)
        elif result == "more-stops":
            self.pending.pop(symbol, None)
            self.notices[symbol] = event["message"]
        elif result == "refused":
            self.notices[symbol] = event["message"]
            if event.get("before") and event.get("clears_intent"):
                self.pending.pop(symbol, None)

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
            alert = DuplicateStopAlert(
                symbol, held, ordered_stops, known, covering[0] if len(covering) == 1 else None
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
            "qat_perm_ids": alert.qat_perm_ids,
            "recommendation": alert.recommended_perm_id,
            "result": result,
        }

    async def _positions(self, symbol: str, evidence: dict[str, Any]) -> Position:
        reader = getattr(self.broker, "execution_positions", None)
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
        alert: DuplicateStopAlert,
        selection: tuple[int, int],
        read_session: Callable[[], int],
        session: int,
        evidence: dict[str, Any],
    ) -> tuple[RestingOrder, RestingOrder]:
        orders = await self.broker.open_orders()
        evidence["orders"] = [asdict(order) for order in orders if order.symbol == alert.symbol]
        pos = await self._positions(alert.symbol, evidence)
        self._require_session(read_session, session)
        cancel_id, keep_id = selection
        selected = _find(orders, cancel_id)
        retained = _find(orders, keep_id)
        if selected is None:
            raise SelectedStopRefused("The selected stop is no longer uniquely present.")
        if _partly_filled(selected):
            raise SelectedStopRefused("The selected stop is partly filled.")
        if not math.isfinite(selected.quantity) or selected.quantity <= 0:
            raise SelectedStopRefused("The selected stop has no verified remaining quantity.")
        shown = _find(list(alert.stops), cancel_id)
        if selected != shown or selected.status not in _CONFIRMED_WORKING:
            raise SelectedStopRefused("The selected stop changed. Review the latest order book.")
        if not self._same_holding(selected, pos):
            raise SelectedStopRefused("The selected stop does not match the QAT holding.")
        if (
            retained is None
            or not is_sell_stop(retained)
            or retained.status not in _CONFIRMED_WORKING
        ):
            raise SelectedStopRefused("The stop selected to keep is not working.")
        if not self._same_holding(retained, pos) or not _covers(retained, pos.quantity):
            raise SelectedStopRefused("The retained stop does not safely cover the full holding.")
        return selected, retained

    async def _verify(
        self,
        symbol: str,
        selection: tuple[int, int],
        read_session: Callable[[], int],
        session: int,
        evidence: dict[str, Any],
    ) -> bool:
        cancel_id, keep_id = selection
        for attempt in range(3):
            orders = await self.broker.open_orders()
            symbol_orders = [order for order in orders if order.symbol == symbol]
            evidence["orders"] = [asdict(order) for order in symbol_orders]
            terminal = _find(orders, cancel_id)
            if terminal is None:
                reader = getattr(self.broker, "completed_orders", None)
                terminal = _find(await reader(), cancel_id) if callable(reader) else None
            evidence["cancelled_order"] = asdict(terminal) if terminal is not None else None
            pos = await self._positions(symbol, evidence)
            self._require_session(read_session, session)
            remaining = [
                order
                for order in symbol_orders
                if is_sell_stop(order) and order.status not in TERMINAL_STATUSES
            ]
            retained = _find(remaining, keep_id)
            if (
                terminal is not None
                and terminal.status in _CANCELLED
                and terminal.filled_quantity == 0
                and self._same_holding(terminal, pos)
                and retained is not None
                and self._same_holding(retained, pos)
                and _covers(retained, pos.quantity)
            ):
                if len(remaining) == 1:
                    return True
                if all(order.status in WORKING_STATUSES for order in remaining):
                    self.observe(symbol_orders, [pos], set())
                    return False
            if attempt < 2:
                await asyncio.sleep(0.5)
        raise SelectedStopRefused(
            "Broker evidence did not show the cancel and one full covering stop."
        )

    async def resolve(
        self,
        alert: DuplicateStopAlert,
        operator: str,
        cancel_perm_id: int | None,
        keep_perm_id: int | None,
        *,
        recheck: bool = False,
    ) -> str:
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}
        event = {
            **self._event(alert, "refused"),
            "operator": operator.strip(),
            "resolution_id": uuid4().hex,
            "selection": {"cancel_perm_id": cancel_perm_id, "keep_perm_id": keep_perm_id},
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
            if cancel_perm_id is None and keep_perm_id is None and not recheck:
                result, message = "deferred", "Both stops left in place."
            else:
                if not cancel_perm_id or not keep_perm_id or cancel_perm_id == keep_perm_id:
                    raise SelectedStopRefused(
                        "Select two different stops with broker permanent IDs."
                    )
                selection = (cancel_perm_id, keep_perm_id)
                read_session = getattr(self.broker, "open_order_session", None)
                cancel = getattr(self.broker, "cancel_selected_stop", None)
                if not callable(read_session):
                    raise SelectedStopRefused("The broker does not identify the current session.")
                session = read_session()
                if not isinstance(session, int):
                    raise SelectedStopRefused("The broker did not identify the current session.")
                before["session"] = session
                if not recheck:
                    if not callable(cancel):
                        raise SelectedStopRefused(
                            "The broker cannot cancel a single selected stop."
                        )
                    if alert.symbol in self.pending:
                        raise SelectedStopRefused(
                            "Recheck the previous cancellation before sending another."
                        )
                    if any(_find(list(alert.stops), perm_id) is None for perm_id in selection):
                        raise SelectedStopRefused(
                            "Both selections must identify stops shown to the operator."
                        )
                    async with asyncio.timeout(self.timeout):
                        selected, retained = await self._preflight(
                            alert, selection, read_session, session, before
                        )
                        self._append({**event, "result": "authorized"})
                        started = True
                        await cancel(selected, retained, session)
                elif self.pending.get(alert.symbol) != selection:
                    raise SelectedStopRefused("There is no matching cancellation to recheck.")
                started = True
                after["session"] = session
                async with asyncio.timeout(self.timeout):
                    one_remains = await self._verify(
                        alert.symbol, selection, read_session, session, after
                    )
                if one_remains:
                    result, message = (
                        "confirmed",
                        "Cancellation confirmed. One covering stop remains.",
                    )
                else:
                    result = "more-stops"
                    message = f"{alert.symbol}: cancellation confirmed, but multiple stops remain."
                    self.kill_switch.trip(message)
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
        if started and result not in {"confirmed", "more-stops"}:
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
        self.kill_switch.trip(message)
        try:
            self._append({**event, "result": "uncertain", "message": message})
        except OSError:
            self.journal_error = "Could not record the protective-stop result. Get DS review."
            logger.exception(self.journal_error)
        return message
