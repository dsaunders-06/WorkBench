"""The corporate-action monitor: query, detect, assess, and sometimes place (M39).

The public face of this subsystem and the only part that touches the broker.
`pending_action` is the single source of truth every screen and the decision
path read, which is what makes the state impossible to lose on one screen while
another shows it (R1) and available to autonomous sizing (R2).

Shadow is the default mode. In shadow everything runs and the adjustment is
logged rather than placed, so the detector's judgement can be watched against
real announcements - including the CRWD false positive already in the book -
without spending a position slot or any risk budget.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta

from qat.config import Settings
from qat.data.broker.adapter import RestingStopOrder
from qat.domain import market_calendar as mc
from qat.domain.corporate_actions.adjuster import ACT, StopAdjuster
from qat.domain.corporate_actions.announcements import Announcement, AnnouncementStore
from qat.domain.corporate_actions.detector import PendingAction, SplitDetector
from qat.domain.oms.anomaly import PositionAnomalyStore

logger = logging.getLogger(__name__)

DECLARED_BY = "corporate-action-monitor"

# How far either side of today to ask about.
#
# **The lookback is a SAFETY parameter, not a performance one.** An ex-date more
# than this far in the past is never fetched, so its stale stop is never
# adjusted - which is the MNST failure with nothing to detect it. It was 5 days,
# and a probe against the live account on 12 August showed what that means in
# practice: CRWD's 2 July split was excluded by the WINDOW rather than by the
# ex-date gate, so an application down across a split for more than five days
# would come back blind to it.
#
# 90 days costs nothing to widen - the query is bounded per SYMBOL, and the retired broker
# returns a handful of records for one symbol over a quarter either way. What it
# does change is that the ex-date gate in `SplitDetector` is now the ONLY thing
# keeping a correctly-sized position like CRWD from being adjusted a second
# time, where before the window happened to exclude it too. That gate is tested
# at both unit and monitor level, deliberately, because it is now load-bearing
# rather than a second line of defence.
_LOOKBACK_DAYS = 90
_LOOKAHEAD_DAYS = 45

# Share counts are whole numbers at every broker this app talks to, so this is
# a float-comparison guard rather than a real tolerance - the same reasoning
# PositionAnomalyStore uses for the same comparison.
_QUANTITY_TOLERANCE = 1e-6


class CorporateActionMonitor:
    # Every engine the orchestrator starts is identified by this, and it is what
    # the startup log line names. Absent, registration raises on the first
    # caller that iterates the engine list.
    name = "corporate-action-monitor"

    def __init__(
        self,
        oms: object,
        settings: Settings,
        entries_source: Callable[[], dict[str, datetime]],
        anomalies: PositionAnomalyStore | None = None,
        store: AnnouncementStore | None = None,
        next_session: Callable[[], date | None] | None = None,
    ) -> None:
        self.oms = oms
        self.settings = settings
        # A callable rather than a reference to the bridge, so this subsystem
        # does not reach into another one's private state to learn open dates.
        self.entries_source = entries_source
        self.anomalies = anomalies or getattr(oms, "anomalies", None) or PositionAnomalyStore(None)
        self.store = store or AnnouncementStore(settings.data_dir)
        self.detector = SplitDetector(self.store)
        self.adjuster = StopAdjuster(settings.corporate_action_mode)
        # Injectable so a test pins the session rather than passing or failing
        # by the date the suite happens to run.
        self.next_session = next_session or self._next_session_date
        self._pending: dict[str, PendingAction] = {}
        # Symbols whose announcement query FAILED on the last pass. Tracked
        # because "nothing is pending" and "I could not find out" are
        # different facts, and a screen that reports the first when the second
        # is true is asserting something false - which is what happened when
        # a 135-day range broke every query and the Risk Console went on
        # saying "none pending on held positions".
        self._unreadable: set[str] = set()
        # Whether this broker can answer the question AT ALL, as distinct from
        # having failed to answer it this pass. Assumed true until a broker
        # without the capability is seen, so nothing changes for an adapter
        # that has always had it.
        self._supported: bool = True
        self._said_unsupported = False
        self._task: asyncio.Task[None] | None = None

    # --- the public face ------------------------------------------------------

    def pending_action(self, symbol: str) -> PendingAction | None:
        """The single source of truth. Every screen and the decision path read
        this rather than keeping their own copy."""
        return self._pending.get(symbol)

    def pending_actions(self) -> list[PendingAction]:
        return sorted(self._pending.values(), key=lambda a: (a.ex_date, a.symbol))

    def detection_supported(self) -> bool:
        """Whether this broker can answer the announcements question at all.

        FALSE is a permanent property of the adapter, not a failure to retry:
        IBKR publishes no structured corporate-action feed, so `IBAdapter` does
        not implement `announcements` and no split can be seen before its
        ex-date. Distinct from `unreadable_symbols`, which means the method
        EXISTS and this pass failed.

        The distinction is the whole of Task 5's option 1. Merged, a capability
        gap is announced through a transient-failure channel - a banner saying
        "check the log for why the query failed" where the answer is "there is
        no query", 2,880 times a day. An alarm you learn to ignore is worse
        than no alarm.

        **Neither state may be read as "nothing pending".** That invariant is
        why M39 made blindness a state in the first place, and it holds for
        both.
        """
        return self._supported

    def unreadable_symbols(self) -> list[str]:
        """Held symbols whose announcements could not be read on the last pass.

        Non-empty means the detector is partly or wholly BLIND, and no screen may
        report "none pending" while it is. The distinction matters because the
        failure mode is quiet by design: the query failure is swallowed so one
        bad sweep cannot end the session, and the fallback store is empty on a
        first run.
        """
        return sorted(self._unreadable)

    # --- the engine -----------------------------------------------------------

    async def start(self) -> None:
        await self.refresh()
        self._task = asyncio.create_task(self._sweep())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _sweep(self) -> None:
        """Same cadence as the protection sweep, for the same reason: a split
        landing at 14:00 is not less urgent than one found at launch."""
        while True:
            await asyncio.sleep(self.settings.protection_sweep_seconds)
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad sweep must not end the rail
                logger.exception("Corporate-action sweep failed; continuing")

    async def refresh(self) -> list[PendingAction]:
        """One full pass. Safe to call repeatedly."""
        broker = self.oms.broker  # type: ignore[attr-defined]
        try:
            positions = await broker.positions()
            stops = await broker.resting_stop_orders()
        except Exception:
            logger.exception("Could not read the book to check for corporate actions")
            return []

        held = [p for p in positions if abs(float(p.quantity)) > 0]
        await self._fetch(broker, [str(p.symbol) for p in held])

        session = self.next_session()
        if session is None:
            # `next_open` finds no trading day within its search window. Guessing
            # a session date would move a stop on the wrong day.
            logger.warning(
                "Cannot determine the next trading session, so no corporate action is acted "
                "on this pass. Any pending split stays pending."
            )
            self._pending = {}
            return []

        found = self.detector.pending(
            positions=held,
            stops={symbol: order.stop_price for symbol, order in stops.items()},
            opened_at=self.entries_source(),
            next_session=session,
        )

        assessed: dict[str, PendingAction] = {}
        for action in found:
            price = await self._price(broker, action.symbol)
            basis = next(
                (float(p.avg_price) for p in held if p.symbol == action.symbol),
                0.0,
            )
            judged = self.adjuster.assess(action, price=price, pre_action_price=basis)
            if judged.state == "refused":
                self._quarantine(judged, held)
            elif judged.state == "applied":
                await self._place(broker, judged, stops)
            else:
                logger.warning(
                    "SHADOW: %s would have its resting stop moved from %.2f to %.2f. Nothing "
                    "was placed - set QAT_CORPORATE_ACTION_MODE=act to let this happen.",
                    judged.describe(),
                    judged.current_stop or 0.0,
                    judged.adjusted_stop or 0.0,
                )
            assessed[judged.symbol] = judged

        self._pending = assessed
        return self.pending_actions()

    async def reconcile_observed(self, tracked: dict[str, float]) -> list[str]:
        """Phase 2: the shares have actually arrived (M39).

        **Deliberately incomplete, and the spec says why.** This path has ZERO
        observations - MNST's stop closed the position before the share side
        landed, so quantity went 8 to 0 and never 8 to 16. Everything here is
        derived from the announcement's arithmetic rather than from something
        watched, which is why the ledger correction is stated and not applied.

        It requests a stop quantity change to cover the whole holding. IBKR's
        adapter updates the app's own order object but sends no quantity-only
        amendment, so the broker's stop may still cover only the old count.
        Eight shares of protection against sixteen held leaves half the position
        unprotected.

        A quantity change the ratio does NOT explain is left alone, so
        reconciliation halts on it exactly as it should. Declaring it explained
        would grant a genuine divergence immunity, which is the failure M60's
        quantity binding exists to stop.
        """
        broker = self.oms.broker  # type: ignore[attr-defined]
        try:
            positions = await broker.positions()
            stops = await broker.resting_stop_orders()
        except Exception:
            logger.exception("Could not read the book to reconcile an observed quantity change")
            return []

        acted: list[str] = []
        for position in positions:
            symbol = str(position.symbol)
            before = tracked.get(symbol)
            if before is None or before <= 0:
                continue
            after = abs(float(position.quantity))
            if abs(after - before) <= _QUANTITY_TOLERANCE:
                continue  # the ordinary case, every sweep
            announcement = self._explains_change(symbol, before, after)
            if announcement is None:
                logger.warning(
                    "%s went from %g to %g and NO announced ratio explains it. Nothing is "
                    "declared, so reconciliation will halt on it - which is the correct "
                    "outcome for a change this application cannot account for.",
                    symbol,
                    before,
                    after,
                )
                continue
            self.anomalies.declare(
                symbol=symbol,
                reason=(
                    f"{announcement.ratio:g}-for-1 split delivered: {before:g} -> {after:g} "
                    f"shares, ex-date {announcement.ex_date}"
                ),
                declared_by=DECLARED_BY,
                tracked_quantity=before,
                broker_quantity=after,
            )
            await self._cover_whole_holding(broker, symbol, after, stops)
            self._state_basis_correction(symbol, position, announcement.ratio)
            acted.append(symbol)
        return acted

    def _explains_change(self, symbol: str, before: float, after: float) -> Announcement | None:
        """The announcement whose ratio accounts for this change, if any."""
        for announcement in self.store.for_symbol(symbol):
            expected = before * announcement.ratio
            if abs(after - expected) <= _QUANTITY_TOLERANCE:
                return announcement
        return None

    async def _cover_whole_holding(
        self, broker: object, symbol: str, quantity: float, stops: dict[str, RestingStopOrder]
    ) -> None:
        resting = stops.get(symbol)
        if resting is None:
            logger.error(
                "%s now holds %g shares with NO resting stop to extend - the position is "
                "unprotected and this needs a human.",
                symbol,
                quantity,
            )
            return
        if abs(resting.quantity - quantity) <= _QUANTITY_TOLERANCE:
            return
        if self.settings.corporate_action_mode != ACT:
            logger.warning(
                "SHADOW: %s protective stop covers %g of %g shares held - it WOULD be raised "
                "to %g. Nothing was placed.",
                symbol,
                resting.quantity,
                quantity,
                quantity,
            )
            return
        try:
            await broker.modify_order(resting.order_id, quantity=quantity)  # type: ignore[attr-defined]
        except Exception:
            logger.exception(
                "Could not extend %s protective stop from %g to %g shares - part of the "
                "position is unprotected and this needs a human.",
                symbol,
                resting.quantity,
                quantity,
            )
            return
        logger.warning(
            "QAT requested a quantity change for %s protective stop from %g to %g shares. "
            "The change is not confirmed at the broker because the IBKR adapter sends no "
            "quantity-only amendment. The broker's stop may still cover only the old count. "
            "A human must check TWS.",
            symbol,
            resting.quantity,
            quantity,
        )

    def _state_basis_correction(self, symbol: str, position: object, ratio: float) -> None:
        """Says what the ledger correction is, and that it has NOT been made.

        The boundary this milestone draws. Rewriting a cost basis on a path
        nobody has ever watched run is how a record gets quietly corrupted, and
        a corrupted record is worse than a stopped session because a stopped
        session is obvious. The CVS and MNST corrections were both made by hand
        against a script that verified every other field; this stays the same.
        """
        basis = float(getattr(position, "avg_price", 0.0) or 0.0)
        logger.warning(
            "%s LEDGER BASIS still needs correcting by hand: the entry basis divides by %g, "
            "and the broker now reports %.4f. This has NOT been applied - Phase 2 has never "
            "been observed running, so the record rewrite stays manual as the CVS and MNST "
            "corrections were.",
            symbol,
            ratio,
            basis,
        )

    # --- the pieces -----------------------------------------------------------

    async def _fetch(self, broker: object, symbols: list[str]) -> None:
        """Ask per symbol, and let the persisted store cover a failure.

        The morning the endpoint fails is the morning it matters, so an
        exception here is logged and swallowed rather than allowed to end the
        pass - whatever was remembered on an earlier pass still applies.
        """
        self._unreadable = set()

        # Knowing the answer without asking. Swallowing an AttributeError per
        # symbol per sweep turned a permanent capability gap into a recurring
        # alarm - and left every held symbol reading as "the query failed"
        # for ever.
        query = getattr(broker, "announcements", None)
        if not callable(query):
            self._supported = False
            if not self._said_unsupported:
                self._said_unsupported = True
                logger.warning(
                    "Corporate-action detection is UNAVAILABLE on this broker: %s does not "
                    "implement announcements, so no split can be seen before its ex-date. "
                    "The ex-date entry gate and M60's quarantine have no input. This is a "
                    "property of the broker, not a failure to retry, and is stated once.",
                    type(broker).__name__,
                )
            return
        self._supported = True

        # M120. The exchange's trading date, not a UTC one: the announcement
        # window this builds is what the ex-date entry gate reads, and under
        # AEDT a UTC date is a day behind for the first hour of the session.
        today = mc.trading_date(self.settings.market)
        since = today - timedelta(days=_LOOKBACK_DAYS)
        until = today + timedelta(days=_LOOKAHEAD_DAYS)
        for symbol in symbols:
            try:
                found = await broker.announcements(symbol, since, until)  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001 - the store is the fallback
                logger.warning(
                    "Could not read corporate announcements for %s (%s: %s) - falling back to "
                    "what was persisted, which may be nothing at all",
                    symbol,
                    type(exc).__name__,
                    exc,
                )
                self._unreadable.add(symbol)
                continue
            for announcement in self.store.remember(found):
                logger.warning(
                    "CORPORATE ACTION first seen: %s ratio %g. A held position's resting stop "
                    "is priced for the pre-action share count.",
                    f"{announcement.symbol} ex-date {announcement.ex_date}",
                    announcement.ratio,
                )

    async def _price(self, broker: object, symbol: str) -> float:
        try:
            quote = await broker.get_market_data(symbol)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - a missing price refuses, it does not crash
            logger.warning("No price for %s, so its adjustment cannot be judged", symbol)
            return 0.0
        for key in ("last", "close", "price", "bid"):
            value = quote.get(key) if isinstance(quote, dict) else None
            if value:
                return float(value)
        return 0.0

    def _quarantine(self, action: PendingAction, held: list[object]) -> None:
        """A refused adjustment leaves a stop that is itself dangerous, so the
        position stops being treated as ordinary."""
        if self.anomalies.is_quarantined(action.symbol):
            return
        quantity = next(
            (float(p.quantity) for p in held if p.symbol == action.symbol),  # type: ignore[attr-defined]
            0.0,
        )
        self.anomalies.declare(
            symbol=action.symbol,
            reason=f"{action.describe()} - adjustment refused: {action.refusal}",
            declared_by=DECLARED_BY,
            tracked_quantity=quantity,
            broker_quantity=quantity,
        )

    async def _place(
        self, broker: object, action: PendingAction, stops: dict[str, RestingStopOrder]
    ) -> None:
        resting = stops.get(action.symbol)
        if resting is None or action.adjusted_stop is None:
            return
        switch = getattr(self.oms, "kill_switch", None)
        if switch is not None and switch.tripped:
            logger.warning(
                "HALTED: %s would have its resting stop moved from %.2f to %.2f. "
                "The adjustment was not placed because trading is halted.",
                action.describe(),
                action.current_stop or 0.0,
                action.adjusted_stop,
            )
            return
        try:
            await broker.modify_order(  # type: ignore[attr-defined]
                resting.order_id, stop_price=action.adjusted_stop
            )
        except Exception:
            logger.exception(
                "Could not re-price the resting stop on %s. It is still at %.2f, which is the "
                "level that liquidated MNST - this needs a human.",
                action.symbol,
                action.current_stop or 0.0,
            )
            return
        logger.warning(
            "ADJUSTED: %s resting stop moved from %.2f to %.2f ahead of the action.",
            action.describe(),
            action.current_stop or 0.0,
            action.adjusted_stop,
        )

    def _next_session_date(self) -> date | None:
        opens = mc.next_open(self.settings.market)
        return opens.date() if opens is not None else None
