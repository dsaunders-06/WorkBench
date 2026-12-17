"""Bridges SignalEvent (from StrategyEngine, M3) to OMS.submit_order (M6) -
the connector that makes strategy signals actually become pending-signoff
orders. Not itself a spec-named module; a necessary piece the M9 wiring
needs, since nothing else in the system turns a strategy signal into an
order candidate.

This is where signal->order *policy* lives, deliberately kept out of OMS
(which stays a pure mechanism: "submit this order"). Two rules matter most,
both added in M11 after a deployed strategy produced ~75k blotter rows:

* Idempotence. Strategies re-emit a signal on every tick for as long as the
  condition holds, so an unguarded bridge queues a duplicate order per tick.
  A symbol with an order already awaiting sign-off, or already holding the
  position the signal is asking for, produces nothing further.
* Long-only by default. A "sell" closes an existing holding (sized to what is
  actually held, via OMS.submit_exit_order) and is otherwise dropped, rather
  than opening a short in a symbol the account never owned. Set
  allow_short_selling to opt into the old behaviour.

Win-rate/win-loss-ratio inputs to sizing come from `EdgeEstimator` (M35),
which measures each strategy on its own closed trades. The documented
defaults - 0.55 and 1.5 - are still what a strategy sizes on until it has
`edge_min_trades` of its own history, because Kelly reacts violently to a
small sample.

`existing_returns` carries real per-symbol return series (M33), built from
the same warm-started aggregator as the candidate's own. It was an empty
dict behind a comment calling that a documented simplification, which left
the correlated-cluster cap with nothing to correlate against and
PortfolioRiskChecker computing VaR and ES for a book it believed was empty.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol, cast

import pandas as pd

from qat.config import RETIRED_STRATEGY_NAMES, Settings
from qat.data.bars import MultiSymbolAggregator, floor_to_interval
from qat.data.broker.adapter import BrokerFill, Position
from qat.data.earnings import EarningsCalendar, NullEarningsCalendar
from qat.data.features import compute_atr
from qat.data.sectors import SECTOR_BY_SYMBOL
from qat.domain.backtester.costs import CostModel
from qat.domain.bus import EventBus
from qat.domain.events import (
    BrokerOrderIdResolvedEvent,
    EntryPriceCorrectedEvent,
    MarketDataEvent,
    OrderFilledEvent,
    SignalEvent,
)
from qat.domain.oms import earnings_watch
from qat.domain.oms.oms import OMS, _FillReplaySnapshot
from qat.domain.performance.edge import ClosedTradeSource, EdgeEstimator
from qat.domain.performance.trades import LedgerSchemaMigration
from qat.domain.risk_engine.engine import OrderCandidate

logger = logging.getLogger(__name__)

_ENTRIES_FILENAME = "open_position_entries.json"
_LEGACY_QUANTITY_BACKUP_SUFFIX = ".bak-pre-quantity-migration"
_ENTRY_QUANTITY_EPSILON = 1e-6
# A recorded entry price within this of what the broker charged is the same
# price. Relative rather than absolute, for the reason M59 gives: a book holding
# WFC at 87 and GS at 1,040 cannot share an absolute epsilon.
_ENTRY_PRICE_TOLERANCE = 1e-4


class EntryStoreError(ValueError):
    """Position-entry evidence exists but cannot be read in full."""


class _CorporateActions(Protocol):
    """The slice of the corporate-action monitor this bridge needs (M39).

    One question: is an adjustment pending on this symbol. Narrow for the same
    reason `_LotStore` is - the bridge should not be able to reach for the
    monitor's store, detector or adjuster, and a Protocol says so in the types
    rather than in a comment.
    """

    def pending_action(self, symbol: str) -> object | None: ...


class _LotStore(Protocol):
    """The slice of the trade ledger this bridge needs to rebuild entry lots.

    Narrower than passing TradeLedger itself: the bridge already takes the
    ledger as a ClosedTradeSource for sizing, and that protocol is about closed
    trades. Restoring lots is a different question and gets its own shape.
    """

    def open_lots(self, symbol: str | None = None) -> list[Any]: ...

    def prepare_schema_migration(self) -> LedgerSchemaMigration | None: ...

    def apply_schema_migration(self, plan: LedgerSchemaMigration) -> bool: ...

    def restore_open_lot(
        self,
        symbol: str,
        quantity: float,
        price: float,
        stop_price: float | None,
        strategy: str | None,
        opened_at: datetime,
        reference_price: float | None = None,
        worst_price: float | None = None,
        best_price: float | None = None,
        order_id: str | None = None,
        fill_ids: tuple[str, ...] = (),
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class _Entry:
    opened_at: datetime
    price: float
    stop_price: float | None
    # The profit target the entry went in with (M33). Re-arming restored only
    # the stop, because this was the one level nothing recorded - so six
    # positions came back with downside protection and no way to bank a gain.
    target_price: float | None = None
    # Which strategy opened it (M49). The promotion gate counts closed trades
    # PER STRATEGY, so a lot restored without this would rebuild the trade and
    # still not count towards anything.
    strategy: str | None = None
    # The price the order was SIZED against (M44). `ClosedTrade.entry_slippage`
    # is `entry_price - reference_price` and returns None without it, so a lot
    # that survives a restart loses the only measurement of what the entry
    # actually cost against what the cost model assumed.
    #
    # ⚠️ THIS IS THE THIRD FIELD LOST ACROSS A RESTART, and the two above are
    # the other two. M44 records the blocker as trade COUNT; it is not. All six
    # closed trades on 28 August carry an empty `entry_slippage`, and they would
    # still be empty at twenty, because this app restarts most days.
    #
    # `None` on an older record means UNKNOWN, never the entry price - which
    # would report zero slippage on a trade nobody measured.
    reference_price: float | None = None
    # Where `price` came from (M175). "fill" is an OBSERVED fill - announced at
    # its fill price, or corrected mid-session by M70 - and M65 must never
    # overwrite it with a figure DERIVED from the broker's average cost.
    # "reference" is the sizing price published at transmit. `None` is a
    # record written before M175, which says neither.
    price_source: Literal["fill", "reference"] | None = None
    order_id: str | None = None
    # Execution-accounted shares; None identifies legacy records without a baseline.
    quantity: float | None = None
    # Stable cumulative-fill identities already folded into this entry. Kept
    # in the same atomic JSON record as the quantity so replay cannot observe
    # one without the other.
    fill_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PositionEntry:
    """A read-only, public view of `_Entry`, for callers outside this module
    (positions panel brief, piece 3).

    `_Entry` stays private - the bridge already exposes narrower reads of it
    (`entry_open_dates`, `opened_symbols`), and a caller that needs the whole
    record gets its own copy of the fields rather than the private dataclass
    itself, so nothing outside this module can come to depend on `_Entry`'s
    shape.
    """

    opened_at: datetime
    price: float
    stop_price: float | None
    target_price: float | None
    strategy: str | None
    # Kept in step with `_Entry` by a test that compares the two SHAPES rather
    # than a list of names - a field added to one and not the other is exactly
    # how M33 and M49 happened twice over.
    reference_price: float | None = None
    # M175, same reasoning: where `price` came from.
    price_source: Literal["fill", "reference"] | None = None
    order_id: str | None = None
    # Execution-accounted shares; None identifies legacy records without a baseline.
    quantity: float | None = None
    fill_ids: tuple[str, ...] = ()


def _returns_by_ts(bars: pd.DataFrame) -> pd.Series:
    """Close-to-close returns indexed by TIMESTAMP, not bar number.

    Correlating two symbols on a positional index compares AAPL's fifth bar to
    MSFT's fifth bar, which are the same day only if both have exactly the same
    history - true right after a warm start and not true after a symbol misses
    a tick. A risk rail cannot rest on "usually lines up", so the join key is
    the timestamp and pairs with too little overlap are dropped upstream.
    """
    if len(bars) < 2 or "ts" not in bars or "close" not in bars:
        return pd.Series(dtype=float)
    frame = bars[["ts", "close"]]
    # One row per timestamp, latest wins (M38). A duplicated timestamp reaching
    # PortfolioRiskChecker fails the entire portfolio check, because pandas
    # cannot reindex from a duplicated axis - which refused every order for a
    # full session on 3 August. Guarding at the source as well as at the
    # consumer, because this series is handed to several callers.
    frame = frame[~frame["ts"].duplicated(keep="last")]
    if len(frame) < 2:
        return pd.Series(dtype=float)
    closes = frame["close"].astype(float)
    closes.index = pd.DatetimeIndex(frame["ts"])
    return closes.pct_change().dropna()


def _earnings_distance(calendar: EarningsCalendar, symbol: str) -> int | None:
    """Sessions to the next print, or None if nothing can answer (M57).

    Wrapped rather than called directly so that a calendar which misbehaves
    cannot stop an order being evaluated. The rail this feeds only ever makes a
    position smaller, so losing the answer costs the protection and nothing
    else - whereas raising here would refuse a trade the rules permit.
    """
    try:
        return calendar.trading_days_until(symbol)
    except Exception:  # noqa: BLE001 - an optional rail must never block an order
        logger.debug("Earnings distance unavailable for %s", symbol, exc_info=True)
        return None


def _trading_days_between(start: datetime, end: datetime) -> int:
    """Weekdays elapsed. An approximation of trading days that ignores market
    holidays - which shortens a ten-day hold by at most a day or two a quarter,
    and is not worth a calendar dependency in a churn rail."""
    if end <= start:
        return 0
    days = 0
    cursor = start.date()
    last = end.date()
    while cursor < last:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            days += 1
    return days


class _HoldEntry(Protocol):
    """The three entry fields `minimum_hold_status` reads. Structural on
    purpose (positions panel brief review, I3): both `_Entry` (private, the
    bridge's own live record) and `PositionEntry` (public, the positions
    panel's copy of it) already carry these fields with these names, so
    either satisfies this without importing the other's type.

    Declared as read-only properties rather than plain attributes: both
    concrete types are frozen dataclasses, and a Protocol with plain
    attributes describes a settable one, which a frozen dataclass is not."""

    @property
    def opened_at(self) -> datetime: ...

    @property
    def price(self) -> float: ...

    @property
    def stop_price(self) -> float | None: ...


class MinimumHoldCheck(NamedTuple):
    """`minimum_hold_status`'s answer (positions panel brief review, I3).

    `blocked`: whether the minimum hold holds a signal-driven exit back
    right now.

    `escape_evaluated`: whether the loss escape could actually be checked.
    False only when there is a stop capable of an escape but no price was
    supplied to measure the loss against - `blocked` is conservatively True
    in that case, and a caller that must not overstate what it knows (I2)
    reports that distinction rather than asserting the gate is definitely
    on. The bridge itself never sees False here, because it always has a
    live tick price to pass; only a display reading a possibly-absent
    broker mark can.

    `loss_r`: how far down the position is, in R, but ONLY when the loss
    escape was actually reached and computed - None on every other path.
    That makes it the precise marker for "this exit escaped the hold", which
    is what the bridge logs. Restored after the I3 extraction dropped the
    escape's own log line: the blocked path kept its message and the escape
    path lost one, so a position exiting INSIDE its minimum hold - the rarer
    and more consequential direction - would have left no explanation in
    `qat.log` for why the rail let it through.
    """

    blocked: bool
    escape_evaluated: bool
    loss_r: float | None = None


def minimum_hold_status(
    entry: _HoldEntry, price: float | None, now: datetime, settings: Settings
) -> MinimumHoldCheck:
    """Whether the minimum hold blocks a signal-driven exit right now - the
    rule `_blocked_by_minimum_hold` enforces, extracted so a second caller
    (the positions panel's `position_view.py`) can report the identical
    decision instead of re-deriving it (positions panel brief review, I3:
    the two had drifted apart in nothing but the fact that nothing pinned
    them together).

    Pure: no `self`, no logging, no `_hold_blocked` mutation - those are
    `_blocked_by_minimum_hold`'s own bookkeeping around this decision, not
    the decision itself.

    `price` is what the loss escape measures the current loss against. The
    bridge always has a live tick price; a display reading the broker's own
    reported mark may have none at all - that is `escape_evaluated=False`,
    not a reason to guess.
    """
    if not settings.enforce_min_holding_period:
        return MinimumHoldCheck(blocked=False, escape_evaluated=True)

    held_days = _trading_days_between(entry.opened_at, now)
    if held_days >= settings.min_holding_trading_days:
        return MinimumHoldCheck(blocked=False, escape_evaluated=True)

    stop = entry.stop_price
    if stop is None or stop >= entry.price:
        # No possible escape route regardless of price - a known fact.
        return MinimumHoldCheck(blocked=True, escape_evaluated=True)
    if price is None:
        return MinimumHoldCheck(blocked=True, escape_evaluated=False)

    risk = entry.price - stop
    loss_r = (entry.price - price) / risk
    escaped = loss_r >= settings.min_holding_loss_escape_r
    return MinimumHoldCheck(blocked=not escaped, escape_evaluated=True, loss_r=loss_r)


_MIN_HISTORY_FOR_SIZING = 2


def _meta_price(meta: dict[str, object], key: str) -> float | None:
    """Reads a price out of SignalEvent.meta, which is an untyped dict any
    strategy can put anything into - so a missing or non-numeric value is
    treated as absent rather than allowed to raise inside the order path."""
    value = meta.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


class SignalToOrderBridge:
    name = "signal-to-order-bridge"

    def __init__(
        self,
        bus: EventBus,
        oms: OMS,
        default_win_rate: float = 0.55,
        default_win_loss_ratio: float = 1.5,
        max_history: int = 250,
        settings: Settings | None = None,
        bar_interval_seconds: float = 60.0,
        # The exchange whose local midnight ends a daily bar (M111). None keeps
        # the epoch anchor, which is what every intraday interval wants.
        bar_tz: tzinfo | None = None,
        trade_ledger: ClosedTradeSource | None = None,
        earnings_calendar: EarningsCalendar | None = None,
        warm_symbols: tuple[str, ...] = (),
        corporate_actions: _CorporateActions | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.bus = bus
        self.oms = oms
        # Injectable for the same reason AutonomyGate's is (W2): a rail that
        # compares against the wall clock cannot bind in a replay, and the two
        # that do - the minimum hold and the weekly churn cap - stop binding
        # SILENTLY, with no error and no log. Defaults to the wall clock, so
        # live behaviour is unchanged and no existing caller need know it
        # exists. The stamping side already uses `event.ts`, so this closes the
        # only half that was reading a different clock from the one it wrote.
        self._clock = clock
        self.settings = settings or Settings()
        # The corporate-action monitor, when one is running (M39). Optional
        # so every existing test and a mock run behave exactly as before:
        # absent, nothing is ever pending and the re-arm is unchanged.
        self.corporate_actions: _CorporateActions | None = corporate_actions
        # Optional by design (M57). Absent, every candidate reports an unknown
        # distance and the event-risk rail abstains - which is the behaviour
        # this bridge had before the rail existed.
        self.earnings_calendar: EarningsCalendar = earnings_calendar or NullEarningsCalendar()
        # Whether `_warm_earnings` has completed. Until it has, the earnings
        # report says NOTHING rather than calling every holding unreadable.
        self._earnings_calendar_warmed = False
        # What to pre-fetch dates for at startup (M57c). Empty means no warm
        # pass, which is what every test and the null calendar want.
        self._warm_symbols = warm_symbols
        self._warm_task: asyncio.Task[None] | None = None
        self.default_win_rate = default_win_rate
        self.default_win_loss_ratio = default_win_loss_ratio
        # Kept, not just handed to the estimator: startup also has to give the
        # ledger back the open lots it does not persist (M49).
        self.trade_ledger = trade_ledger
        # What the strategy has actually achieved, once it has achieved enough
        # to measure (M35). Without a ledger this returns the defaults for
        # everything, which is exactly the previous behaviour.
        self.edge = EdgeEstimator(
            trade_ledger,
            settings=self.settings,
            default_win_rate=default_win_rate,
            default_win_loss_ratio=default_win_loss_ratio,
        )
        self.max_history = max_history
        # Real OHLC bars, not one-point-per-tick (M14). This is the most
        # load-bearing of the three aggregators in the app: the ATR computed
        # from these bars sets the stop distance, and the stop distance sets
        # the position size.
        self.bars = MultiSymbolAggregator(
            interval_seconds=bar_interval_seconds, max_bars=max_history, tz=bar_tz
        )
        # Churn control state (M31), persisted since M31b. Rebuilt only from
        # live fill events, it was empty after every restart - and the minimum
        # hold and time stop both treat an unknown entry as "never applies", so
        # a restart silently disarmed both rails on everything already held.
        self._entries_path = Path(self.settings.data_dir) / _ENTRIES_FILENAME
        self._entry_store_error: EntryStoreError | None = None
        try:
            self._entries: dict[str, _Entry] = self._load_entries()
        except EntryStoreError as exc:
            self._entry_store_error = exc
            self._entries = {}
        # Symbols warned about for having no sector mapping (item 44),
        # so the warning is once a session rather than once a signal.
        self._unmapped_sectors_logged: set[str] = set()
        self._entry_times: list[datetime] = []
        self._time_stopped: set[str] = set()
        self._hold_blocked: set[str] = set()
        self._sweep_task: asyncio.Task[None] | None = None
        self._subscribed = False

    async def start(self) -> None:
        if self._entry_store_error is not None:
            logger.error(
                "Cannot start with unreadable position-entry evidence: %s", self._entry_store_error
            )
            self.oms.kill_switch.trip("position-entry evidence is unreadable")
            return
        self.bus.subscribe(MarketDataEvent, self._on_market_data)
        self.bus.subscribe(SignalEvent, self._on_signal)
        self.bus.subscribe(OrderFilledEvent, self._on_fill, critical=True)
        self.bus.subscribe(BrokerOrderIdResolvedEvent, self._on_order_id_resolved, critical=True)
        self.bus.subscribe(EntryPriceCorrectedEvent, self._on_entry_price_corrected)
        self._subscribed = True
        self.oms.watch_symbols_for_fills(self._entries)
        snapshot = await self.oms.prepare_missed_fill_replay()
        if snapshot is None:
            self.oms.kill_switch.trip("broker startup replay snapshot unavailable")
            return
        ledger = self._lot_store()
        if ledger is not None:
            try:
                migration = ledger.prepare_schema_migration()
                if migration is not None and not ledger.apply_schema_migration(migration):
                    self.oms.kill_switch.trip("closed-trade ledger schema migration failed")
                    return
            except Exception:
                logger.exception("Could not prepare closed-trade ledger schema migration")
                self.oms.kill_switch.trip("closed-trade ledger schema migration failed")
                return
        if not self._migrate_legacy_entry_quantities(snapshot):
            return
        # Before restore_open_lots, or the ledger is rebuilt from the price the
        # order was SIZED against rather than the one it filled at (M65).
        await self.reconcile_entry_prices()
        # Before restore_open_lots for the same reason, and while there is still
        # one deployed strategy to resolve: after a second is deployed the
        # attribution on a pre-M49 record is gone for good (M86).
        await self.reconcile_entry_strategies()
        await self.restore_open_lots(snapshot)
        await self.replay_missed_exits(snapshot)
        await self.rearm_protective_stops()
        self._sweep_task = asyncio.create_task(self._sweep_protection())
        self._warm_task = asyncio.create_task(self._warm_earnings())

    async def _warm_earnings(self) -> None:
        """Fill the earnings cache off the event loop, before the bell (M57c).

        The lookup itself is cache-only, so a cold cache silently abstains
        rather than blocking - which is safe but means the rail does nothing
        until something warms it. This is that something: one pass over the
        watchlist, in a thread, so a hundred vendor calls cannot hold up the
        loop that is meanwhile placing orders.

        Failure is logged and dropped. A cold cache costs the protection; a
        raising warm task would cost the session.
        """
        if not self._warm_symbols:
            return
        try:
            fetched = await asyncio.to_thread(self.earnings_calendar.refresh, self._warm_symbols)
        except Exception:  # noqa: BLE001 - diagnostics must not end a session
            logger.warning("Could not warm the earnings calendar", exc_info=True)
            return
        if fetched:
            self._earnings_calendar_warmed = True
            logger.info(
                "Earnings calendar warmed for %d symbol(s) - trades within %d trading days of a "
                "print are sized at %.0f%%",
                fetched,
                self.settings.earnings_blackout_days,
                self.settings.earnings_event_size_scalar * 100,
            )

    async def replay_missed_exits(self, snapshot: _FillReplaySnapshot | None = None) -> list[str]:
        """Records exits that executed while this application was not running.

        `restore_open_lots` rebuilds lots for what is HELD, which is exactly the
        set that excludes these: a stop that fired while the app was down closed
        its position, so the symbol is gone from the broker and nothing at
        startup would rebuild the lot its exit needs to close against. The
        replayed sell would then find no lot and record nothing - the M49 defect
        surviving inside the M50 fix.

        So the fills are looked at BEFORE they are absorbed, the entry lot is
        rebuilt from the recorded entry, and only then is the exit applied.

        The quantity is not touched for these - `adopt_broker_positions` already
        read the post-exit position list from the broker. That separation is the
        whole difficulty of M50 and it lives in `absorb_broker_fills`; this
        method exists only to make sure the record has something to attach to.
        """
        ledger = self._lot_store()
        # The symbols this app believed it held when it last ran. Without this
        # the query asks about nothing at all: the broker has dropped the closed
        # position and a fresh process adopted a book that never mentioned it,
        # so both of the sets the OMS can build on its own are empty for exactly
        # the symbol whose exit needs recording.
        self.oms.watch_symbols_for_fills(self._entries)
        if snapshot is None:
            try:
                snapshot = await self.oms.prepare_missed_fill_replay()
            except Exception:
                logger.exception("Could not check for exits missed while the app was not running")
                return []
        if snapshot is None:
            return []
        missed = list(snapshot.missed)
        if not missed:
            return []

        if ledger is not None:
            for fill in missed:
                entry = self._entries.get(fill.symbol)
                if fill.side != "sell" or entry is None or ledger.open_lots(fill.symbol):
                    continue
                ledger.restore_open_lot(
                    order_id=entry.order_id,
                    symbol=fill.symbol,
                    quantity=fill.quantity,
                    price=entry.price,
                    stop_price=entry.stop_price,
                    strategy=entry.strategy or self._sole_deployed_strategy(),
                    opened_at=entry.opened_at,
                    fill_ids=entry.fill_ids,
                )

        absorbed = await self.oms.absorb_broker_fills(record_only=True, replay_snapshot=snapshot)
        replayed = sorted({fill.symbol for fill in absorbed})
        if replayed:
            # Counted by side (M81). "These are recorded as closed trades now"
            # was true only of sells, and this method replays buys too - a
            # position opened at the broker while the app was down. Saying it
            # of a buy is checkable against closed_trades.csv and wrong.
            exits = sorted({f.symbol for f in absorbed if f.side == "sell"})
            entries = sorted({f.symbol for f in absorbed if f.side == "buy"})
            parts = []
            if exits:
                parts.append(f"{', '.join(exits)} closed a position and is now a closed trade")
            if entries:
                parts.append(
                    f"{', '.join(entries)} OPENED a position at the broker and now has a lot "
                    "with no stop and no strategy"
                )
            logger.warning(
                "Replayed %d execution(s) that happened while this application was not "
                "running: %s. The position counts were already correct, because startup reads "
                "them from the broker.",
                len(absorbed),
                "; ".join(parts),
            )
        return replayed

    async def reconcile_entry_prices(self) -> list[str]:
        """Corrects a recorded entry price to what the broker actually charged
        (M65).

        `OMS._announce_fill` publishes when an order reaches "filled" OR
        "transmitted", taking `order.filled_price or order.reference_price`. At
        transmit there is no fill price, so it publishes the REFERENCE - and
        `_on_fill` stores that with `setdefault`, so the genuine fill can never
        replace it. Nothing corrected it afterwards either: an entry this app
        transmitted is in `_broker_order_ids`, so `absorb_broker_fills` skips it
        by design.

        Measured on the live book, 8 of 10 positions held a price that differed
        from what was paid - AMD by 141 bps. `restore_open_lots` passes
        `entry.price` as the lot's cost basis, so realised P&L and the
        R-multiple DENOMINATOR were both wrong by that drift, and both feed the
        promotion gate.

        Asks the broker, because the broker is the authority on what was paid
        exactly as it is the authority on what is held. That heals records
        already written rather than only preventing new ones, which matters
        because the eight wrong ones are sitting on disk right now.

        Runs BEFORE `restore_open_lots`, or the ledger would be rebuilt from the
        very number this removes.

        Only the price moves. The stop is the level the risk budget was spent on
        and re-arming reads it; the open date drives the churn rails.
        """
        if not self._entries:
            return []
        try:
            positions = await self.oms.broker.positions()
        except Exception:
            # A wrong price is bad; a price overwritten from a failed read is
            # worse, so this degrades to leaving the record alone.
            logger.exception("Could not read positions to reconcile recorded entry prices")
            return []

        # M175. IBKR's `avgCost` is commission-INCLUSIVE (the retired broker's average was
        # not), so read raw it put every entry 8.8 bp high and charged the
        # commission twice - once in the price, once in `entry_cost`. An adapter
        # that says so has it converted back to the fill first.
        includes_commission = bool(getattr(self.oms.broker, "avg_price_includes_commission", False))
        costs = CostModel.from_settings(self.settings)
        corrected: list[str] = []
        for position in positions:
            entry = self._entries.get(position.symbol)
            if entry is None or not position.avg_price:
                continue
            if entry.price_source == "fill":
                # An OBSERVED fill beats anything derived from an average - the
                # JHX.AX and COH.AX regression, where this overwrote M70's price.
                continue
            # A corporate action changes avg_entry_price legitimately - a
            # 2-for-1 split halves it - so correcting to the post-event figure
            # would silently rewrite the basis of a position M60 exists to stop
            # anything touching.
            if self.oms.anomalies.is_quarantined(position.symbol):
                continue
            paid = float(position.avg_price)
            if includes_commission:
                quantity = float(position.quantity)
                if costs.average_cost_on_floor(paid, quantity):
                    # On the floor branch the conversion needs the ENTRY
                    # order's quantity, and IBKR's avgCost does not move on a
                    # sell - so after a partial sell the position's quantity is
                    # not it. Bought 5,000 at 2.00 and sold down to 1,000, the
                    # conversion gives 1.99516: 24 bp under the real fill.
                    # Nothing here can tell the two apart, so no guess.
                    logger.warning(
                        "Did not correct the recorded entry price for %s: at %g shares, "
                        "IBKR's average cost of %g puts the commission on the %.2f floor, and "
                        "converting it back to the fill needs the ENTRY order's quantity - "
                        "which the position's quantity stops being once any of it is sold. The "
                        "average cost cannot be converted without it, so the record keeps %g.",
                        position.symbol,
                        abs(quantity),
                        paid,
                        costs.min_commission,
                        entry.price,
                    )
                    continue
                paid = costs.fill_price_from_average_cost(paid, quantity)
            if abs(paid - entry.price) <= _ENTRY_PRICE_TOLERANCE * abs(entry.price):
                continue
            self._entries[position.symbol] = replace(entry, price=paid)
            corrected.append(position.symbol)

        if corrected:
            self._save_entries()
            logger.warning(
                "Corrected the recorded entry price for %s to what the broker charged. The "
                "record held the price the order was SIZED against, not the price it filled "
                "at, so P&L and every R-multiple on these was wrong by that difference.",
                ", ".join(
                    f"{symbol} -> {self._entries[symbol].price:g}" for symbol in sorted(corrected)
                ),
            )
        return corrected

    async def reconcile_entry_strategies(self) -> list[str]:
        """Writes down which strategy opened a position, while it is still
        knowable (M86).

        `restore_open_lots` has always resolved a missing strategy through
        `entry.strategy or self._sole_deployed_strategy()`, so nine of the ten
        live positions - every record written before M49 added the field on
        5 August - restore attributed to swing without the record ever saying
        so. Nothing is lost today. What is wrong is that the answer is INFERRED
        from a config value at every launch instead of being stored at the one
        moment it can be trusted.

        `_sole_deployed_strategy` returns None as soon as a second strategy is
        deployed, and it is right to: with two running, which opened a given
        position is genuinely unknown. But that means deploying M84 or M85
        retroactively unattributes every position still held on a pre-M49
        record - `closed_trades(strategy=...)` matches exactly, so a None counts
        towards no promotion gate. With a ten-day minimum hold, that is nine positions'
        worth of the evidence the trial exists to collect, removed by a
        configuration change that never mentions them.

        So the resolution is persisted while there is still exactly one
        candidate. This records what was already decided rather than deciding
        anything - the strategy credited is the one the fallback would have
        credited a moment later, and `decision_journal.csv` names swing on all
        nine with transmit timestamps matching `opened_at` to the second.

        Runs BEFORE `restore_open_lots`, for the reason M65's price
        reconciliation does: the lot is built from the record, so a record
        healed afterwards heals nothing until the next launch.

        Never overwrites a strategy already recorded. A position opened after
        M49 carries its own attribution, and replacing that with an inference
        would be rewriting history rather than recovering it.
        """
        if not self._entries:
            return []
        unattributed = sorted(symbol for symbol, e in self._entries.items() if not e.strategy)
        if not unattributed:
            return []

        resolved = self._sole_deployed_strategy()
        if resolved is None:
            # The state where attribution silently disappears, so it is stated
            # rather than discovered. Named symbols, because "some positions"
            # is not something an operator can act on.
            logger.warning(
                "No strategy is recorded for %s, and with %d strategies deployed there is no "
                "way to resolve one - so these restore UNATTRIBUTED and count towards no "
                "promotion gate. The record predates M49. Deploying a second strategy while "
                "these are held is what costs the attribution; it cannot be recovered "
                "afterwards.",
                ", ".join(unattributed),
                len(self.settings.deployed_strategies_tuple),
            )
            return []

        for symbol in unattributed:
            self._entries[symbol] = replace(self._entries[symbol], strategy=resolved)
        self._save_entries()
        logger.info(
            "Recorded '%s' as the strategy that opened %s. The record predates M49 and named "
            "none, and until now the attribution was re-derived at every launch from there "
            "being exactly one deployed strategy - which a second one would have silently "
            "taken away.",
            resolved,
            ", ".join(unattributed),
        )
        return unattributed

    def _excursion_since(
        self, symbol: str, opened_at: datetime
    ) -> tuple[float | None, float | None, int]:
        """How far a held position travelled, from the bars rather than a file.

        M44's other half. `worst_price` and `best_price` EVOLVE, so persisting
        them at open would restore a stale excursion - which is why this half
        stayed open. Nothing is persisted: the daily OHLC bars warm start
        already seeded into this aggregator contain the answer, and they cannot
        go stale.

        It is also the better instrument. The feed is polled every 60 seconds,
        so a six-hour session is sampled around 360 times and cannot see an
        extreme that fell between two samples. A bar's high and low are the
        extremes of every trade.

        ⚠️ THE ENTRY DAY'S OWN BAR IS EXCLUDED. It holds prices from before the
        position existed, and attributing those to the trade is the fabrication
        `restore_open_lot`'s docstring forbids. The cost is genuine same-day
        excursion, which on a ten-to-thirty-day hold at daily granularity is
        small and always in the safe direction. Bars from the restore day
        onward need no such care - every price in them was while held.

        `frame_if_present`, not `frame`: a read-only caller must not be able to
        start tracking a symbol merely by asking about it.

        ✅ Why the boundary comparison is exact: `BarAggregator.seed` stamps
        every bar as `floor_to_interval(as_utc(vendor_ts), interval, tz)` - the
        same function, interval and timezone used here. Both sides are already
        on one grid, so it does not matter whether the vendor timestamps a daily
        row at local or at UTC midnight. That is why the interval and tz are
        read off `self.bars` rather than assumed.
        """
        frame = self.bars.frame_if_present(symbol)
        if frame is None or frame.empty:
            return None, None, 0
        entry_day = floor_to_interval(opened_at, self.bars.interval_seconds, self.bars.tz)
        after = frame[pd.to_datetime(frame["ts"], utc=True) > entry_day.astimezone(UTC)]
        if after.empty:
            return None, None, 0
        return float(after["low"].min()), float(after["high"].max()), len(after)

    def _migrate_legacy_entry_quantities(self, snapshot: _FillReplaySnapshot) -> bool:
        """Settle pre-quantity entries from one stable broker observation.

        The current broker position is the post-replay quantity. Reversing the
        unabsorbed execution deltas reconstructs what the entry held at the
        saved watermark. Flat records with no earlier quantity are retired from
        the active book; the byte-for-byte backup retains their evidence.
        """
        legacy = {
            symbol: entry for symbol, entry in self._entries.items() if entry.quantity is None
        }
        if not legacy:
            return True

        positions = dict(snapshot.positions)
        fills_by_symbol: dict[str, list[BrokerFill]] = {}
        for fill in snapshot.missed:
            fills_by_symbol.setdefault(fill.symbol, []).append(fill)

        migrated: dict[str, _Entry] = dict(self._entries)
        migrated_symbols: list[str] = []
        retired_symbols: list[str] = []
        for symbol, entry in legacy.items():
            current = positions.get(symbol, 0.0)
            fills = fills_by_symbol.get(symbol, [])
            signed_delta = sum(
                fill.quantity if fill.side == "buy" else -fill.quantity for fill in fills
            )
            baseline = current - signed_delta
            if (
                not math.isfinite(current)
                or not math.isfinite(baseline)
                or current < -_ENTRY_QUANTITY_EPSILON
                or baseline < -_ENTRY_QUANTITY_EPSILON
                or any(fill.filled_at < entry.opened_at for fill in fills)
            ):
                self.oms.kill_switch.trip(
                    "legacy entry quantities contradict stable broker evidence"
                )
                return False
            if baseline <= _ENTRY_QUANTITY_EPSILON:
                migrated.pop(symbol, None)
                retired_symbols.append(symbol)
            else:
                migrated[symbol] = replace(entry, quantity=baseline)
                migrated_symbols.append(symbol)

        try:
            source = self._entries_path.read_bytes()
            backup = self._entries_path.with_name(
                f"{self._entries_path.name}{_LEGACY_QUANTITY_BACKUP_SUFFIX}"
            )
            try:
                with backup.open("xb") as handle:
                    handle.write(source)
                    handle.flush()
                    os.fsync(handle.fileno())
            except FileExistsError:
                if not backup.is_file() or backup.read_bytes() != source:
                    raise OSError(
                        "legacy quantity backup does not match the source entry file"
                    ) from None
        except OSError:
            logger.exception("Could not secure the legacy entry quantity backup")
            self.oms.kill_switch.trip("legacy entry quantity backup could not be secured")
            return False

        original = self._entries
        self._entries = migrated
        try:
            self._save_entries(required=True)
        except OSError:
            self._entries = original
            self.oms.kill_switch.trip("legacy entry quantity migration could not be persisted")
            return False

        logger.warning(
            "Migrated %d legacy entry quantity record(s): %s. Retired %d flat legacy "
            "record(s) from the active book: %s. The original file is preserved at %s.",
            len(migrated_symbols),
            ", ".join(sorted(migrated_symbols)) or "none",
            len(retired_symbols),
            ", ".join(sorted(retired_symbols)) or "none",
            backup,
        )
        return True

    async def restore_open_lots(self, snapshot: _FillReplaySnapshot | None = None) -> list[str]:
        """Gives the trade ledger back the entry lots it forgot (M49).

        Here for the same reason `rearm_protective_stops` is: this is the only
        component holding both halves. The broker knows what is held and in
        what size; `_entries` knows what each position was opened at and
        against which stop - and the stop is not decoration, it is the
        denominator of every R-multiple the promotion gate reads.

        Runs before the sweep, so a position whose protection is repaired in
        the same startup already has a lot waiting for the eventual exit.

        A position with NO entry record is skipped and named. The broker knows
        its average price but not when it was opened, and a fabricated open
        date would put invented holding periods into the evidence the trial
        exists to produce. Better a visibly missing trade than a quietly wrong
        one - the same rule `rearm_protective_stops` applies to an unknown
        stop.
        """
        ledger = self._lot_store()
        if ledger is None:
            return []
        # Persist UUID receipt identities before restoring deduplication and
        # commission accumulation in the ledger. Repeating after a crash is safe.
        self._canonicalize_entry_identities()
        if snapshot is not None:
            positions = [Position(symbol, quantity, 0.0) for symbol, quantity in snapshot.positions]
        else:
            try:
                positions = await self.oms.broker.positions()
            except Exception:
                logger.exception("Could not read positions to restore the trade ledger's open lots")
                return []

        # Include accounted positions which closed while offline: their entry
        # lots must exist before replay can apply the missing sell executions.
        by_symbol = {position.symbol: position for position in positions}
        for symbol, saved_entry in self._entries.items():
            if saved_entry.quantity is not None:
                by_symbol[symbol] = Position(symbol, saved_entry.quantity, saved_entry.price)
        positions = list(by_symbol.values())

        restored: list[str] = []
        unknown: list[str] = []
        quarantined: list[str] = []
        backfilled: list[str] = []
        no_bars: list[str] = []
        for position in positions:
            quantity = abs(position.quantity)
            if quantity <= 0:
                continue
            if self.oms.anomalies.is_quarantined(position.symbol):
                quarantined.append(position.symbol)
                continue
            entry = self._entries.get(position.symbol)
            if entry is None:
                unknown.append(position.symbol)
                continue
            worst, best, bar_count = self._excursion_since(position.symbol, entry.opened_at)
            if ledger.restore_open_lot(
                order_id=entry.order_id,
                symbol=position.symbol,
                quantity=quantity,
                price=entry.price,
                stop_price=entry.stop_price,
                strategy=entry.strategy or self._sole_deployed_strategy(),
                opened_at=entry.opened_at,
                reference_price=entry.reference_price,
                worst_price=worst,
                best_price=best,
                fill_ids=entry.fill_ids,
            ):
                restored.append(position.symbol)
                (backfilled if bar_count else no_bars).append(position.symbol)

        if restored:
            logger.info(
                "Restored %d open lot(s) to the trade ledger: %s. Without this a stop firing "
                "on a position opened in an earlier session records no closed trade at all.",
                len(restored),
                ", ".join(sorted(restored)),
            )
            # A COUNT, not an adjective (M154). M151 asserted a suppression that
            # never reached the log - 678 claimed against 774 still present - and
            # a line with no number cannot be checked against anything.
            #
            # ⚠️ Warm start catches its own exceptions and continues ("a cold
            # start beats no application"), so an empty buffer is a live
            # possibility. When that happens every lot lands in `no_bars` and
            # this line says so, rather than the excursion quietly reverting to
            # the entry price the way it did until M157.
            logger.info(
                "Excursion backfilled from daily bars on %d of %d restored lot(s); %d had no "
                "bars after their entry day and start at the entry price, which understates "
                "both MAE and MFE.",
                len(backfilled),
                len(restored),
                len(no_bars),
            )
        if unknown:
            logger.warning(
                # Says what it knows, not what it predicts (M81). This used to
                # end "produces no closed trade and no P&L", which was a
                # forecast, and `replay_missed_exits` falsified it seconds later
                # in the same startup: a buy absorbed from the broker publishes
                # OrderFilledEvent and the ledger opens a lot for it. The
                # operator was told the exit would vanish; it will not.
                "No entry record for %s, so no lot could be restored HERE. If the position was "
                "opened at the broker rather than by this app, the replay below opens a thin "
                "lot for it - carrying the price paid, but no stop and no strategy, so a trade "
                "closed from it has no R-multiple and no attribution. Otherwise its exit is "
                "absorbed and records no closed trade at all.",
                ", ".join(sorted(unknown)),
            )
        if quarantined:
            # A visibly missing lot rather than a quietly wrong one - the rule
            # this module already applies to an unknown stop. Quantity comes
            # from the broker and basis from `_entries`, so after an external
            # quantity change the lot would be built at the post-event size on
            # the pre-event basis, and nothing would say so.
            logger.warning(
                "No lot restored for quarantined position(s) %s - the entry basis on record "
                "does not match what the broker holds, so a lot built from it would be wrong "
                "by the same factor. These produce no closed trade until corrected.",
                ", ".join(sorted(quarantined)),
            )
        return restored

    async def _is_flat(self, symbol: str) -> bool:
        """Whether the position is actually gone, asked of the broker (M53).

        The broker is the authority on what is held - the lesson M50 paid for
        twice. A sell event says shares left; only the account says whether any
        remain.

        A failed query answers "not flat", which KEEPS the entry record. The
        conservative direction here is to retain: a stale record for a closed
        position is cleaned up by the time stop within a sweep, where a deleted
        record for an open one cannot be recovered at all.
        """
        try:
            positions = await self.oms.broker.positions()
        except Exception:
            logger.exception(
                "Could not confirm whether %s is flat - keeping its entry record", symbol
            )
            return False
        held = next((p.quantity for p in positions if p.symbol == symbol), 0.0)
        return abs(held) < 1e-6

    def _lot_store(self) -> _LotStore | None:
        """The ledger, if it can hold entry lots. A ClosedTradeSource that
        cannot is still perfectly usable for sizing, so its absence is not an
        error - it simply means there is nothing to restore into."""
        ledger = self.trade_ledger
        if ledger is None or not hasattr(ledger, "restore_open_lot"):
            return None
        return cast("_LotStore", ledger)

    def _sole_deployed_strategy(self) -> str | None:
        """The strategy to credit an entry that predates M49's record of one.

        Resolved from what is actually deployed rather than hard-coded, and
        only when there is exactly one candidate - with two running, which
        opened a given position is genuinely unknown and guessing would put a
        fabricated attribution into a per-strategy promotion decision.
        """
        deployed = self.settings.deployed_strategies_tuple
        return (
            deployed[0]
            if len(deployed) == 1 and deployed[0] not in RETIRED_STRATEGY_NAMES
            else None
        )

    def return_series(self, symbols: Iterable[str]) -> dict[str, pd.Series]:
        """The daily return series this bridge feeds the risk engine.

        Public so a screen can be shown the correlation the RAIL measures. The
        Risk Console was correlating its own ~60 intraday tick samples - about
        the last hour - while the cluster cap correlates 60 daily bars, about
        three months. Handing over the same series is what stops the screen and
        the rail describing different quantities.

        Same construction as `_submit_sized` uses, indexed by timestamp rather
        than bar number: correlating two symbols positionally compares AAPL's
        fifth bar to MSFT's fifth, which are the same day only until one misses
        a tick.
        """
        series: dict[str, pd.Series] = {}
        for symbol in symbols:
            returns = _returns_by_ts(self.bars.frame(symbol))
            if not returns.empty:
                series[symbol] = returns
        return series

    def entry_open_dates(self) -> dict[str, datetime]:
        """When each held position was opened, for the corporate-action monitor.

        Handed over as a plain mapping rather than by letting another subsystem
        reach into `_entries`. The monitor needs it for one thing: the gate that
        stops CRWD - whose 2 July split predates its 31 July purchase - being
        adjusted as though the split were still coming (M39).
        """
        return {symbol: entry.opened_at for symbol, entry in self._entries.items()}

    def _corporate_action_pending(self, symbol: str) -> bool:
        monitor = self.corporate_actions
        if monitor is None:
            return False
        return monitor.pending_action(symbol) is not None

    def opened_symbols(self) -> set[str]:
        """Positions this app opened, from the persisted entry record.

        Survives a restart, which is the entire point - the in-memory view is
        empty at launch, and launch is exactly when the adoption banner runs.
        """
        return set(self._entries)

    def position_entries(self) -> dict[str, PositionEntry]:
        """The full entry record for every held position, publicly (positions
        panel brief, piece 3).

        `entry_open_dates` and `opened_symbols` already read `_entries` for
        one field each; this is the same shape for a caller - the positions
        panel - that needs the app's entry price, stop, target and strategy
        together, since that price is a different fact from the broker's own
        `avg_price` and the two have disagreed (MNST's broker basis stayed at
        $91.18 through a 2-for-1 split).

        A fresh copy, not the live dict: a display must not be able to
        mutate the bridge's own state, and `_Entry` is never handed out - the
        caller gets `PositionEntry` instead.
        """
        return {
            symbol: PositionEntry(
                order_id=entry.order_id,
                quantity=entry.quantity,
                opened_at=entry.opened_at,
                price=entry.price,
                stop_price=entry.stop_price,
                target_price=entry.target_price,
                strategy=entry.strategy,
                reference_price=entry.reference_price,
                price_source=entry.price_source,
                fill_ids=entry.fill_ids,
            )
            for symbol, entry in self._entries.items()
        }

    async def _report_earnings_exposure(self) -> None:
        """Name the held positions whose scheduled print lands inside the
        window (M41's hold-through half). Reports; changes nothing."""
        positions = await self.oms.broker.positions()
        held = {
            position.symbol: float(position.quantity)
            for position in positions
            if abs(float(position.quantity)) > 1e-9
        }
        if held:
            # ⚠️ `calendar_ready` gates the "unreadable" line. The protection
            # sweep runs BEFORE `_warm_earnings` completes - about four minutes,
            # measured on the first M174 launch - and without this every startup
            # reported every holding unreadable while the cache held a real date
            # for each. "I have not looked yet" is not "I could not find out".
            earnings_watch.report(
                held, self._days_to_earnings, calendar_ready=self._earnings_calendar_warmed
            )

    async def rearm_protective_stops(self) -> list[str]:
        """Proposes a stop for every held position that has none (M31d).

        Runs here because this is the only component that holds both halves:
        the OMS knows what the broker is protecting, and `_entries` knows the
        stop each position was SIZED against - which is the level the risk
        budget was spent on, so re-arming anywhere else would protect the
        position at a distance nobody approved.

        A position with no recorded entry stop is left alone and logged. The
        honest options there are a level invented now from an ATR that has
        moved since entry, or nothing; nothing is visible, and an invented
        stop would look identical to a real one on every screen in the app.

        Orders are pending sign-off, not transmitted. The gate holds even for
        an order that only reduces risk.
        """
        # ⚠️ EARNINGS EXPOSURE IS REPORTED HERE, and this is the only component
        # that can: it holds the earnings calendar AND sees held positions -
        # the same reason this method lives here at all.
        #
        # ⚠️ BEFORE the early return below. `naked` is EMPTY on a healthy book,
        # which is the normal case, so anything placed after it would report
        # only on days something was already wrong.
        #
        # Detection only - it places, cancels and resizes nothing. Wrapped so a
        # diagnostic can never stop stops being re-armed: a rail that prevents
        # de-risking is the 9 September deadlock's shape.
        try:
            await self._report_earnings_exposure()
        except Exception:  # noqa: BLE001
            logger.debug("Earnings exposure report failed", exc_info=True)

        try:
            naked = await self.oms.naked_positions()
        except Exception:
            logger.exception("Could not determine which positions are unprotected")
            return []
        if not naked:
            return []

        proposed: list[str] = []
        unknown: list[str] = []
        quarantined: list[str] = []
        deferred: list[str] = []
        for symbol, quantity in naked:
            if self.oms.anomalies.is_quarantined(symbol):
                quarantined.append(symbol)
                continue
            if self._corporate_action_pending(symbol):
                # The recorded entry stop is the PRE-action level, and re-arming
                # from it after a 2-for-1 rests a sell-stop at roughly twice the
                # new price - which is the order that liquidated MNST (M39).
                deferred.append(symbol)
                continue
            entry = self._entries.get(symbol)
            if entry is None or entry.stop_price is None:
                unknown.append(symbol)
                continue
            await self.oms.submit_protective_stop(
                symbol, abs(quantity), entry.stop_price, entry.target_price
            )
            proposed.append(symbol)

        if proposed:
            logger.warning(
                "Proposed protective stops for %d unprotected position(s): %s. "
                "They are pending sign-off and rest at the broker once approved.",
                len(proposed),
                ", ".join(sorted(proposed)),
            )
        if deferred:
            logger.warning(
                "Protection NOT re-armed on %s: a split is pending, and the recorded entry "
                "stop is the pre-split level. Re-arming from it would rest a sell-stop at "
                "roughly the pre-split price, which is the order that liquidated MNST. The "
                "corporate-action monitor adjusts the resting stop instead.",
                ", ".join(sorted(deferred)),
            )
        if unknown:
            logger.error(
                "POSITION UNPROTECTED with no recorded entry stop: %s. No stop can be proposed "
                "for these without inventing a level - close them or stop them manually.",
                ", ".join(sorted(unknown)),
            )
        if quarantined:
            # The liquidation guard. The recorded entry stop predates whatever
            # quarantined the position, so re-arming from it after a 4-for-1
            # split rests a sell-stop at roughly four times the new price -
            # which triggers immediately and liquidates at the next open.
            logger.error(
                "POSITION UNPROTECTED and quarantined: %s. The recorded entry stop is from "
                "before the change that quarantined it, so re-arming from it would rest "
                "protection at a level that liquidates. No stop is proposed - protect or "
                "close these manually.",
                ", ".join(sorted(quarantined)),
            )
        return proposed

    async def stop(self) -> None:
        if self._subscribed:
            self.bus.unsubscribe(MarketDataEvent, self._on_market_data)
            self.bus.unsubscribe(SignalEvent, self._on_signal)
            self.bus.unsubscribe(OrderFilledEvent, self._on_fill)
            self.bus.unsubscribe(BrokerOrderIdResolvedEvent, self._on_order_id_resolved)
            self.bus.unsubscribe(EntryPriceCorrectedEvent, self._on_entry_price_corrected)
            self._subscribed = False
        if self._sweep_task is not None:
            self._sweep_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._sweep_task
            self._sweep_task = None
        if self._warm_task is not None:
            self._warm_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._warm_task
            self._warm_task = None

    async def _sweep_protection(self) -> None:
        """Re-arms lost protection on an interval, not only at startup (M33e).

        A stop that vanishes at 14:00 is not less urgent than one found at
        launch - it is more so, because nobody is about to restart the app.
        Running the same repair on a timer is what makes the rail work
        unattended.

        The M33d duplicate guard is what makes this safe to run repeatedly: a
        symbol with a protective order already pending gets that one back
        rather than another.
        """
        while True:
            await asyncio.sleep(self.settings.protection_sweep_seconds)
            try:
                await self.rearm_protective_stops()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad sweep must not end the rail
                logger.exception("Protection sweep failed; continuing")

    async def _on_fill(self, event: OrderFilledEvent) -> None:
        """Remembers when each position was opened, for the churn rails (M31).

        Tracked here rather than read from the broker because a Position
        carries no entry time, and the risk that matters - how long this has
        been held, and how far it has moved against the stop it was sized on -
        cannot be answered without one.
        """
        prior_entries = dict(self._entries)
        prior_entry_times = list(self._entry_times)
        prior_time_stopped = set(self._time_stopped)
        existing = self._entries.get(event.symbol)
        if (
            event.fill_id is not None
            and existing is not None
            and event.fill_id in existing.fill_ids
        ):
            return
        receipt = (event.fill_id,) if event.fill_id is not None else ()
        if event.side == "buy":
            new_entry = event.symbol not in self._entries
            self._entries.setdefault(
                event.symbol,
                _Entry(
                    opened_at=event.ts,
                    price=event.price,
                    stop_price=event.stop_price,
                    target_price=event.take_profit_price,
                    strategy=event.strategy,
                    # M44. The event has carried this since M37; the bridge
                    # simply dropped it, so it never survived to the ledger.
                    reference_price=event.reference_price,
                    price_source="fill" if event.price_is_fill else "reference",
                    order_id=event.order_id,
                    fill_ids=receipt,
                ),
            )
            entry = self._entries[event.symbol]
            if new_entry:
                self._entries[event.symbol] = replace(entry, quantity=event.quantity)
                self._entry_times.append(event.ts)
            elif entry.quantity is not None:
                quantity = entry.quantity + event.quantity
                self._entries[event.symbol] = replace(
                    entry,
                    quantity=quantity,
                    price=(entry.quantity * entry.price + event.quantity * event.price) / quantity,
                    fill_ids=entry.fill_ids + receipt,
                )
            elif entry.order_id == event.order_id and event.order_average_price is not None:
                self._entries[event.symbol] = replace(
                    entry, price=event.order_average_price, fill_ids=entry.fill_ids + receipt
                )
        elif (
            sell_entry := self._entries.get(event.symbol)
        ) is not None and sell_entry.quantity is not None:
            remaining = sell_entry.quantity - event.quantity
            if remaining < -1e-9:
                self.oms.kill_switch.trip("sell execution exceeds the recorded entry quantity")
                return
            if remaining <= 1e-9:
                self._entries.pop(event.symbol, None)
                self._time_stopped.discard(event.symbol)
            else:
                self._entries[event.symbol] = replace(
                    sell_entry, quantity=remaining, fill_ids=sell_entry.fill_ids + receipt
                )
        elif await self._is_flat(event.symbol):
            self._entries.pop(event.symbol, None)
            self._time_stopped.discard(event.symbol)
        else:
            # A PARTIAL exit leaves a position behind, and its entry record is
            # the only thing that can protect it (M53). Dropping the record on
            # the first piece of a multi-piece sell left the remainder with no
            # stop to re-arm to, no minimum hold, no time stop, and no way for a
            # later exit to ever become a closed trade - because the entry it
            # would be measured from was gone.
            #
            # On 5 August a CVS stop filled 30 of 47 and the record went with
            # the first 30. It happened to be harmless only because the rest
            # filled seconds later and the position went flat anyway.
            logger.info(
                "%s partially exited - keeping its entry record for the %s that remain",
                event.symbol,
                "shares",
            )
        try:
            self._save_entries(required=True)
        except OSError:
            self._entries = prior_entries
            self._entry_times = prior_entry_times
            self._time_stopped = prior_time_stopped
            raise

    async def _on_order_id_resolved(self, event: BrokerOrderIdResolvedEvent) -> None:
        """Keep entry identity stable when a broker alias becomes available."""
        if event.app_order_id is None:
            return
        self._canonicalize_entry_identities({event.order_id: event.app_order_id})

    def _canonicalize_entry_identities(self, aliases: dict[str, str] | None = None) -> None:
        aliases = aliases or {}

        def resolve(order_id: str) -> str:
            return aliases.get(order_id, self.oms.canonical_order_id(order_id))

        prior_entries = self._entries
        migrated = {}
        for symbol, entry in prior_entries.items():
            receipts = []
            for receipt in entry.fill_ids:
                order_id, separator, suffix = receipt.partition("|")
                receipts.append(resolve(order_id) + separator + suffix)
            migrated[symbol] = replace(
                entry,
                order_id=resolve(entry.order_id) if entry.order_id is not None else None,
                fill_ids=tuple(dict.fromkeys(receipts)),
            )
        if migrated == prior_entries:
            return
        self._entries = migrated
        try:
            self._save_entries(required=True)
        except OSError:
            self._entries = prior_entries
            self.oms.kill_switch.trip("entry identity migration could not be persisted")
            raise

    async def _on_entry_price_corrected(self, event: EntryPriceCorrectedEvent) -> None:
        """Puts the price actually paid into the entry record, mid-session (M70).

        `_on_fill` stores the announced price with `setdefault`, so the genuine
        one could never replace it and the record stayed wrong until the next
        launch healed it. What `reconcile_entry_prices` does at startup, this
        does the moment the broker says what it charged.

        Only the price moves - the same rule, for the same reasons: the stop is
        the level the risk budget was spent on and re-arming reads it, and the
        open date drives the churn rails.
        """
        entry = self._entries.get(event.symbol)
        if entry is None:
            return
        self._entries[event.symbol] = replace(entry, price=event.price, price_source="fill")
        self._save_entries()

    def _load_entries(self) -> dict[str, _Entry]:
        """Read every entry, allowing only a missing file as a clean first run."""
        try:
            source = self._entries_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError) as exc:
            raise EntryStoreError(f"cannot read {self._entries_path}: {exc}") from exc

        def number(value: object, field: str) -> float:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{field} must be a number")
            result = float(value)
            if not math.isfinite(result) or result <= 0:
                raise ValueError(f"{field} must be finite and positive")
            return result

        def optional_number(value: object, field: str) -> float | None:
            return None if value is None else number(value, field)

        def optional_text(value: object, field: str) -> str | None:
            if value is None:
                return None
            if not isinstance(value, str):
                raise ValueError(f"{field} must be a string or null")
            return value or None

        def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
            values: dict[str, object] = {}
            for key, value in pairs:
                if key in values:
                    raise ValueError(f"duplicate entry evidence key: {key}")
                values[key] = value
            return values

        def reject_constant(value: str) -> None:
            raise ValueError(f"nonstandard JSON constant: {value}")

        entries: dict[str, _Entry] = {}
        try:
            raw = json.loads(
                source, object_pairs_hook=unique_object, parse_constant=reject_constant
            )
            if not isinstance(raw, dict):
                raise ValueError("entry root must be an object")
            for symbol, row in raw.items():
                if not isinstance(symbol, str) or not symbol:
                    raise ValueError("entry symbol must be a nonempty string")
                if not isinstance(row, dict):
                    raise ValueError(f"{symbol} entry must be an object")
                opened_at = row["opened_at"]
                if not isinstance(opened_at, str):
                    raise ValueError(f"{symbol}.opened_at must be an ISO timestamp")
                opened = datetime.fromisoformat(opened_at)
                if opened.tzinfo is None or opened.utcoffset() is None:
                    raise ValueError(f"{symbol}.opened_at must include a timezone")
                fill_ids = row.get("fill_ids", [])
                if not isinstance(fill_ids, list) or any(
                    not isinstance(value, str) or not value for value in fill_ids
                ):
                    raise ValueError(f"{symbol}.fill_ids must be a list of nonempty strings")
                price_source = row.get("price_source")
                if price_source not in (None, "fill", "reference"):
                    raise ValueError(f"{symbol}.price_source is invalid")
                entries[symbol] = _Entry(
                    order_id=optional_text(row.get("order_id"), f"{symbol}.order_id"),
                    quantity=optional_number(row.get("quantity"), f"{symbol}.quantity"),
                    fill_ids=tuple(fill_ids),
                    opened_at=opened,
                    price=number(row["price"], f"{symbol}.price"),
                    stop_price=optional_number(row.get("stop_price"), f"{symbol}.stop_price"),
                    # .get, not [...]: every file written before M33 lacks this
                    # key, and a restart that discarded its entry dates over a
                    # missing target would disarm the churn rails to add one.
                    target_price=optional_number(row.get("target_price"), f"{symbol}.target_price"),
                    # Same reasoning for M49's addition. A file written before
                    # it names no strategy, and the fallback is resolved at
                    # restore time from what is actually deployed rather than
                    # guessed here.
                    strategy=optional_text(row.get("strategy"), f"{symbol}.strategy"),
                    # Same `.get` reasoning a third time (M44). A file written
                    # before this field existed names no reference price, and
                    # `None` there means UNKNOWN - never the entry price, which
                    # would report zero slippage on a trade nobody measured.
                    reference_price=optional_number(
                        row.get("reference_price"), f"{symbol}.reference_price"
                    ),
                    # M175, `.get` for the fourth time: a pre-M175 record says
                    # nothing about where its price came from, and None is that.
                    price_source=price_source,
                )
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise EntryStoreError(f"invalid entry evidence in {self._entries_path}: {exc}") from exc
        if entries:
            # M110. This said "for %d held position(s)", which asserts a fact
            # this method has no way to establish: it has read a JSON file and
            # nothing else. On 20 August the same startup produced
            #   16:41:12  Restored entry dates for 10 held position(s): AMAT, ...
            #   16:41:26  No pre-existing broker positions to adopt
            # fourteen seconds apart. Both were emitted by a healthy app; the
            # first was simply describing a file, and those ten named a retired broker
            # account this build no longer trades. Say what is known.
            logger.info(
                "Restored %d entry record(s) from open_position_entries.json: %s. These are "
                "records read from disk, not holdings - what is actually held is settled by "
                "broker reconciliation moments later, which reports separately.",
                len(entries),
                ", ".join(sorted(entries)),
            )
        return entries

    def _save_entries(self, *, required: bool = False) -> None:
        """Written on every change rather than at shutdown: a process that is
        killed never gets to run a shutdown hook, and this file exists
        precisely for the restart that was not planned."""
        payload = {
            symbol: {
                "order_id": entry.order_id,
                "quantity": entry.quantity,
                "opened_at": entry.opened_at.isoformat(),
                "price": entry.price,
                "stop_price": entry.stop_price,
                "target_price": entry.target_price,
                "strategy": entry.strategy,
                "reference_price": entry.reference_price,
                "price_source": entry.price_source,
                "fill_ids": list(entry.fill_ids),
            }
            for symbol, entry in self._entries.items()
        }
        try:
            self._entries_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._entries_path.with_name(f"{self._entries_path.name}.tmp-{os.getpid()}")
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._entries_path)
        except OSError:
            logger.exception("Could not persist position entry dates")
            if required:
                raise

    async def _on_market_data(self, event: MarketDataEvent) -> None:
        self.bars.add_tick(event.symbol, event.ts, event.price, event.volume)
        await self._check_time_stop(event.symbol, event.price, event.ts)

    async def _check_time_stop(self, symbol: str, price: float, now: datetime) -> None:
        """Forces an exit on a thesis that never resolved (M31).

        Checked on the tick rather than from a timer: the bridge already sees
        every tick, and the broker is only asked for positions on the rare
        occasion the stop actually fires.
        """
        if not self.settings.enforce_time_stop:
            return
        entry = self._entries.get(symbol)
        if entry is None or symbol in self._time_stopped:
            return
        if entry.strategy == "authoritative_swing":
            return
        if _trading_days_between(entry.opened_at, now) < self.settings.time_stop_trading_days:
            return

        positions = await self.oms.broker.positions()
        held = next((p.quantity for p in positions if p.symbol == symbol), 0.0)
        if held <= 0:
            self._entries.pop(symbol, None)
            return
        self._time_stopped.add(symbol)
        logger.info(
            "TIME STOP BACKSTOP on %s after %d trading days - exiting a thesis that never resolved",
            symbol,
            self.settings.time_stop_trading_days,
        )
        await self.oms.submit_exit_order(symbol, quantity=held, price=price, reason="time_stop")

    async def _on_signal(self, event: SignalEvent) -> None:
        # A strategy re-emits its signal on EVERY tick for as long as its
        # condition holds - a signal is a state, not a one-off instruction. So
        # this must be idempotent: the same signal arriving repeatedly has to
        # produce at most one order, or the blotter fills with duplicates.
        #
        # The pending check is local and free, so it goes first: once a symbol
        # has something awaiting sign-off, subsequent ticks cost nothing and
        # never hit the broker.
        if event.symbol in self.oms.pending_signoff_symbols():
            return

        bars = self.bars.frame(event.symbol)
        if len(bars) < _MIN_HISTORY_FOR_SIZING:
            return  # not enough history to size a stop yet

        price = float(bars["close"].iloc[-1])

        positions = await self.oms.broker.positions()
        held = next(
            (pos.quantity for pos in positions if pos.symbol == event.symbol),
            0.0,
        )

        if event.side == "sell":
            await self._handle_sell(event.symbol, held, price)
            return

        if held > 0:
            return  # already long - re-signalling must not pyramid the position

        # A committed order counts even before it fills (M46). Positions alone
        # miss the window between transmitting an order and the broker
        # reporting the holding, which is where the duplicate MS entry came
        # from.
        if self.oms.has_live_buy(event.symbol):
            return

        await self._submit_entry(event, bars, price, positions)

    def _blocked_by_minimum_hold(self, symbol: str, price: float) -> bool:
        """Whether a SIGNAL-driven exit is too early to act on (M31).

        Only signal-driven exits reach here. The resting broker stop, the
        delever sweep and the kill-switch take other paths, so no protective
        exit can be delayed by this.

        The rule itself - the minimum hold and the loss escape that makes it
        defensible - is `minimum_hold_status` (positions panel brief review,
        I3): a sitting-through-a-broken-thesis-to-save-$12-of-commission
        decision that a second caller (the positions panel) also needs to
        report, so it lives in one place, pure. This method is only the
        bookkeeping around that decision: which entry is in play, the
        once-only log, and `_hold_blocked` for anything that wants to read
        which symbols are currently held back.
        """
        entry = self._entries.get(symbol)
        if entry is None:
            return False  # unknown entry: never trap a position we cannot date

        status = minimum_hold_status(entry, price, self._now(), self.settings)
        if not status.blocked and status.loss_r is not None:
            # The escape fired: this lot is inside its minimum hold and being
            # let out anyway. `loss_r` is set on no other path, so it is the
            # exact marker for that case. Logged because an exit inside the
            # hold window is the surprising one to find in the record, and
            # without this line nothing says why the rail stood aside.
            logger.info(
                "%s is %.2fR down after %d trading days - the minimum hold does not "
                "apply to a thesis this far wrong",
                symbol,
                status.loss_r,
                _trading_days_between(entry.opened_at, self._now()),
            )
        if status.blocked and symbol not in self._hold_blocked:
            self._hold_blocked.add(symbol)
            logger.info(
                "Signal exit on %s held back: %d of %d trading days, and not far enough "
                "down to escape the minimum hold",
                symbol,
                _trading_days_between(entry.opened_at, self._now()),
                self.settings.min_holding_trading_days,
            )
        return status.blocked

    async def _handle_sell(self, symbol: str, held: float, price: float) -> None:
        if held > 0 and self._blocked_by_minimum_hold(symbol, price):
            return
        if held > 0:
            # Close exactly what is held rather than letting the entry sizer
            # invent an unrelated quantity.
            await self.oms.submit_exit_order(symbol, quantity=held, price=price, reason="signal")
            return
        if not self.settings.allow_short_selling:
            return  # long-only: nothing to sell, and opening a short is not wanted
        # Shorting is explicitly enabled, so treat this as a new position.
        bars = self.bars.frame(symbol)
        if not bars.empty:
            positions = await self.oms.broker.positions()
            await self._submit_short(symbol, bars, price, positions)

    def _now(self) -> datetime:
        """The clock the time-based rails read. See `__init__`."""
        return self._clock() if self._clock is not None else datetime.now(UTC)

    def _entries_this_week(self, now: datetime) -> int:
        cutoff = now - timedelta(days=7)
        self._entry_times = [ts for ts in self._entry_times if ts >= cutoff]
        return len(self._entry_times)

    async def _submit_entry(
        self, event: SignalEvent, bars: pd.DataFrame, price: float, positions: list[Position]
    ) -> None:
        # Turnover budget (M31). Ten concurrent positions turned over weekly
        # costs 6.2% of a $100k account in commission before a single losing
        # trade; this bounds the rate at which that can happen. Entries only -
        # a budget that blocked exits would be a rail against de-risking.
        taken = self._entries_this_week(self._now())
        if taken >= self.settings.max_entries_per_week:
            logger.info(
                "Turnover budget reached: %d entries in the last seven days, limit %d - "
                "%s not opened",
                taken,
                self.settings.max_entries_per_week,
                event.symbol,
            )
            return
        # A strategy that has done the work of proposing a stop and target
        # (Swing, Breakout) gets those honoured, both for sizing and for the
        # bracket attached at the broker. A strategy that has not falls back to
        # the risk engine's own ATR stop.
        await self._submit_sized(
            event.symbol,
            event.side,
            bars,
            price,
            positions,
            strategy=event.strategy,
            stop_price=_meta_price(event.meta, "stop_price"),
            take_profit_price=_meta_price(event.meta, "target_price"),
        )

    def _days_to_earnings(self, symbol: str) -> int | None:
        return _earnings_distance(self.earnings_calendar, symbol)

    def _earnings_date(self, symbol: str) -> date | None:
        """The announcement date, for the record rather than for the rail (M41).

        Same guarding as the distance: cache-only underneath, and a calendar
        that misbehaves yields None rather than stopping an order.
        """
        try:
            return self.earnings_calendar.next_earnings(symbol)
        except Exception:  # noqa: BLE001 - a diagnostic must never block an order
            logger.debug("Earnings date unavailable for %s", symbol, exc_info=True)
            return None

    async def _submit_short(
        self,
        symbol: str,
        bars: pd.DataFrame,
        price: float,
        positions: list[Position],
        strategy: str | None = None,
    ) -> None:
        await self._submit_sized(symbol, "sell", bars, price, positions, strategy=strategy)

    async def _submit_sized(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        bars: pd.DataFrame,
        price: float,
        positions: list[Position],
        strategy: str | None = None,
        stop_price: float | None = None,
        take_profit_price: float | None = None,
    ) -> None:
        atr_series = compute_atr(bars["high"], bars["low"], bars["close"])
        last_atr = atr_series.iloc[-1]
        atr = 0.0 if pd.isna(last_atr) else float(last_atr)
        if atr <= 0:
            return  # can't size a stop without a valid ATR yet

        edge = self.edge.estimate(strategy)
        candidate = OrderCandidate(
            symbol=symbol,
            side=side,
            price=price,
            atr=atr,
            win_rate=edge.win_rate,
            win_loss_ratio=edge.win_loss_ratio,
            candidate_returns=_returns_by_ts(bars),
            strategy=strategy,
            stop_price=stop_price,
            take_profit_price=take_profit_price,
            days_to_earnings=self._days_to_earnings(symbol),
            earnings_date=self._earnings_date(symbol),
            # Item 44. The governor's sector cap needs BOTH this and the map
            # below - `if candidate_sector and sector_by_symbol:` - so either
            # one alone leaves the rail dark while looking wired. It was dark
            # for every order this system placed before 25 August.
            #
            # `.get`, deliberately, NOT `sectors.sector_for`: that returns
            # "Unknown" for an unmapped symbol, which would put every unmapped
            # name in one bucket and have them constrain each other as though
            # they were a sector. None means the cap does not apply, which is
            # honest; a shared "Unknown" would be an invented relationship.
            sector=SECTOR_BY_SYMBOL.get(symbol),
        )
        if symbol not in SECTOR_BY_SYMBOL and symbol not in self._unmapped_sectors_logged:
            self._unmapped_sectors_logged.add(symbol)
            logger.warning(
                "%s has no sector mapping, so the %.0f%% sector concentration cap cannot "
                "apply to it (item 44). Add it to qat.data.sectors.SECTOR_BY_SYMBOL.",
                symbol,
                self.settings.max_sector_concentration_pct * 100,
            )

        # A broker blip must REFUSE the signal, not throw it (M54).
        #
        # This call sat outside every guard. On 6 August the retired broker returned HTTP
        # 500 for ninety seconds, the exception escaped through the event bus,
        # and the signal vanished - no order, no refusal, no journal entry,
        # nothing on any screen. Only the stack trace said it had ever existed.
        #
        # M38 made exactly this argument about the risk evaluation inside
        # OMS.submit_order and wrapped it there; this fetch is upstream of that
        # guard and was missed. The neighbouring paths already got it right -
        # `_current_positions` falls back to its cache, the equity poll logs and
        # continues - so the rail that threw was the odd one out.
        #
        # A rail that refuses is visible and auditable. A rail that throws is
        # neither, and the trial is built on the record rather than on the fill.
        try:
            account = await self.oms.broker.account()
        except Exception as exc:  # noqa: BLE001 - surfaced as a refusal, never swallowed
            logger.warning(
                "Could not read the account to size %s (%s: %s) - the signal is refused and "
                "recorded rather than lost. It will be reconsidered on the next tick.",
                symbol,
                type(exc).__name__,
                exc,
            )
            self.oms.record_unsized_signal(
                symbol, side, strategy, f"account unavailable: {type(exc).__name__}"
            )
            return
        existing_weights = {pos.symbol: pos.quantity * pos.avg_price for pos in positions}
        # Real return series for what is already held (M33). This was an empty
        # dict with a comment calling it a documented simplification, and it
        # made two rails inert rather than lenient: the correlated-cluster cap
        # has nothing to correlate against, and PortfolioRiskChecker computes
        # portfolio VaR and ES from a book it believes is empty.
        #
        # The warm start already seeds this aggregator with 300 daily bars per
        # watchlist symbol, so the history exists - it was simply never handed
        # over. Same source as the candidate's own series, so the two are
        # measured the same way.
        existing_returns: dict[str, pd.Series] = {}
        for position in positions:
            if position.symbol == symbol or abs(position.quantity) <= 0:
                continue
            series = _returns_by_ts(self.bars.frame(position.symbol))
            if not series.empty:
                existing_returns[position.symbol] = series

        # `sector_by_symbol` is item 44: this call passed four positional
        # arguments and the fifth defaulted to None, so the sector cap received
        # nothing on every order ever placed. Note the comment above about
        # `existing_returns` - the SAME call site, the same failure, already
        # fixed once. A parameter with a None default is invisible when missing.
        await self.oms.submit_order(
            candidate,
            account.net_liquidation,
            existing_weights,
            existing_returns,
            SECTOR_BY_SYMBOL,
        )
