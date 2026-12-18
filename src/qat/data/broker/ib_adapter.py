"""IBAdapter (spec §I, paper §15): the BrokerAdapter implementation over
ib_async, connecting to a local IB Gateway/TWS instance.

Connection health is checked via an active heartbeat loop (isConnected() +
reqCurrentTimeAsync()) rather than subscribing to ib_async's Event objects -
simpler to reason about and test, and it satisfies the same spec
requirement ("auto-reconnect with back-off; heartbeat").

Two structural safety gates, not just documentation:
- live_trading_confirmed must be explicitly True before this adapter will
  even construct when settings.trading_mode == "live" - only the in-app
  confirmation dialog (not yet wired - presentation layer) should ever set
  this to True.
- read_only, when True, is passed through to ib_async's own connectAsync
  (a real IBKR API-level read-only connection) AND is enforced again in
  software on every order-placing call - defense in depth, not reliance on
  a single layer.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TypeVar, cast
from zoneinfo import ZoneInfo

from ib_async import IB, ExecutionFilter, StartupFetch, StartupFetchALL
from ib_async import Position as IBPosition

from qat.config import Settings
from qat.data.broker.adapter import (
    AccountBalances,
    AccountSummary,
    BrokerCommission,
    BrokerFill,
    Order,
    Position,
    PriceObservation,
    RestingOrder,
    RestingStopOrder,
    SelectedStopRefused,
    balances_from_summary,
    is_protective_leg,
)
from qat.data.broker.foreign_orders import ForeignOrderQuarantine
from qat.data.broker.gtc_expiry import GtcExpiryStore, GtcRenewalJournal, GtcRenewalPlan
from qat.data.broker.ib_client_protocol import IBClientProtocol
from qat.data.broker.ib_errors import ErrorAction, classify
from qat.data.broker.ib_translate import (
    from_ib_account_values,
    from_ib_fill,
    from_ib_open_order,
    from_ib_position,
    from_ib_resting_stop,
    from_ib_trade,
    tighter_stop,
    to_ib_contract,
    to_ib_oca_pair,
    to_ib_order,
    to_ib_parent,
    to_ib_protective_legs,
)
from qat.data.broker.pending_legs import PendingLegStore, leg_order_ref
from qat.data.broker.ticks import round_to_tick
from qat.data.symbols import from_ibkr
from qat.domain.bus import EventBus
from qat.domain.events import BrokerOrderIdResolvedEvent, KillSwitchEvent, OrderRejectedEvent
from qat.domain.oms.closed_recovery import ClosingExecution
from qat.domain.oms.duplicate_stop_resolution import (
    is_sell_stop,
    same_working_order,
    validate_cancel_effects,
)
from qat.domain.oms.exit_recovery import ExitRecovery
from qat.domain.oms.resting_orders import TERMINAL_STATUSES, WORKING_STATUSES

logger = logging.getLogger(__name__)

# IBKR's market-data tiers: 1 real-time, 2 frozen, 3 delayed, 4 delayed-frozen.
# 3 is free for ASX and about twenty minutes behind.
# Measured against IB Gateway on 4 September: the first delayed price for BHP,
# ANZ, IAG, TAH and TWE arrived between 0.11s and 0.77s. Two seconds is that
# slowest case with margin, and it is a CEILING - a quote that arrives in a
# tenth of a second returns in a tenth of a second.
_QUOTE_WAIT_SECONDS = 2.0
_QUOTE_POLL_SECONDS = 0.05


def _finite_quote(ticker: object) -> dict[str, float]:
    """bid/ask/last, keeping only the fields that carry a real number.

    An empty dict means "no quote", which is what the caller checks. Returning
    `{"last": nan}` instead would read as a quote and defeat every `if quote:`
    downstream - the shape of the original defect.
    """
    quote: dict[str, float] = {}
    for attr in ("bid", "ask", "last"):
        try:
            value = float(getattr(ticker, attr, float("nan")))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            quote[attr] = value
    return quote


_DELAYED_MARKET_DATA = 3

_T = TypeVar("_T")

_LIVE_PORTS = {4001, 7496}
_PAPER_PORTS = {4002: "Gateway", 7497: "TWS"}

# The statuses `_order_for_req_id` treats as CLOSED - i.e. IBKR cannot still
# be talking about this order, so a later error naming it is not
# order-scoped.
#
# ⚠️ "filled" ONLY (Task 5 review, round 2). This USED to be the same three
# statuses oms.py's own `cancel_order` guard uses (`if order.status in
# ("filled", "cancelled", "rejected"):`) - not imported from there, the
# adapter must not import the OMS, but the same three values - and that
# equivalence was the bug. "filled" is the one status this adapter only
# ever learns FROM THE BROKER (`from_ib_trade` reading
# `trade.orderStatus`). "cancelled" and "rejected" can each be written
# LOCALLY, by this adapter itself, on an assumption that has already been
# wrong once: `cancel_order` (below) sets "cancelled" the instant
# `cancelOrder` is issued, before any confirmation - its own docstring
# records 19 August, when a cancel reported `PendingCancel` while being
# rejected outright with error 10147, i.e. nothing was actually cancelled.
# `_on_ib_error` itself sets "rejected" for `ErrorAction.REJECT`/`HALT`,
# and a HALT is precisely a code this app does not understand yet - not a
# broker confirmation either.
#
# Treating either optimistic write as CLOSED would let it suppress the very
# next error about the same order: a "cancelled" write followed by a
# genuine broker refusal (10147, or anything unrecognised) resolved to
# `None` -> IGNORE -> logged at DEBUG instead of HALTing - the orphaned
# protective stop stays live at the broker and nothing is told. "new",
# "pending_signoff", "transmitted", "cancelled" and "rejected" are ALL
# still order-scoped as far as this gate is concerned; only a
# broker-reported fill is beyond argument.
_TERMINAL_ORDER_STATUSES = frozenset({"filled"})

# How many times to re-read `openTrades()` before calling a leg a survivor, and
# how long to wait between reads. ~3 polls over ~2s, the shape the handoff
# prescribed for this defect before it fired. See `_legs_still_working`.
_CANCEL_CONFIRM_POLLS = 3
_CANCEL_CONFIRM_INTERVAL_SECONDS = 0.7

# IBKR's execution sides - the same strict mapping `from_ib_fill` applies.
_COMMISSION_SIDES: dict[str, Literal["buy", "sell"]] = {"BOT": "buy", "SLD": "sell"}

# IBKR reports a commission it does not have as UNSET_DOUBLE (~1.8e308).
# Anything at or above this is "no figure", never a charge.
_UNUSABLE_COMMISSION = 1e9


@dataclass
class _CommissionTally:
    """One order's commission reports so far (M175)."""

    symbol: str
    side: Literal["buy", "sell"]
    total_quantity: float
    shares: float = 0.0
    notional: float = 0.0
    commission: float = 0.0
    currency: str = ""
    usable: bool = True
    exec_ids: set[str] = field(default_factory=set)


def _order_total_quantity(trade: object) -> float | None:
    """The order's full size, or None when the report cannot say.

    `order.totalQuantity` first; `filled + remaining` from the status second.
    None means the check cannot tell when the order is complete - which is
    reported, never guessed.
    """
    order = getattr(trade, "order", None)
    total = float(getattr(order, "totalQuantity", 0.0) or 0.0)
    if total > 0:
        return total
    status = getattr(trade, "orderStatus", None)
    filled = float(getattr(status, "filled", 0.0) or 0.0)
    remaining = float(getattr(status, "remaining", 0.0) or 0.0)
    return filled + remaining if filled + remaining > 0 else None


class ReadOnlyModeError(Exception):
    """Raised when an order-placing call is attempted while read_only=True."""


class LiveTradingNotConfirmedError(Exception):
    """Raised when trading_mode='live' but live_trading_confirmed was not
    explicitly passed True."""


class LivePortInPaperModeError(Exception):
    """Raised when trading_mode='paper' but ibkr_port reaches a LIVE session.

    W1.4. This was a warning until 12 August, and a warning is not enough,
    because `Settings.is_live` is `trading_mode == "live"` and nothing else -
    it is a claim about configuration, never a check against what the socket
    actually reached. Thirteen call sites trust that claim, including the
    autonomy gate, promotion-evidence enforcement, the cost model and the
    mode banner. A paper claim against a live Gateway leaves every one of them
    reading 'paper' while real orders are reachable.

    Deliberately one-directional. The reverse - trading_mode='live' against a
    paper port - is the SAFE mismatch and is allowed: costs are applied,
    autonomy is gated, the banner says DANGER, and the account underneath is
    a simulator.
    """


class CancelNotResolvedError(Exception):
    """A cancel could not be resolved to a live broker order.

    ⚠️ RAISED RATHER THAN REPORTED AS SUCCESS. This method used to set
    `order.status = "cancelled"` and return when `_ib_groups` had no entry -
    which is EVERY order placed in a previous session, because order identity
    does not survive a restart. A caller that then sold would leave both OCA
    protective legs resting against a position no longer held, and be put
    short. A cancel that reached no broker is a failure, not a cancel.
    """


class CancelRefusedWhileHaltedError(Exception):
    """A generic broker cancellation was stopped at the halt boundary."""

    def __init__(self, order_id: str, sent_leg_ids: tuple[str, ...]) -> None:
        self.order_id = order_id
        self.sent_leg_ids = sent_leg_ids
        super().__init__(
            f"Cancel refused for order {order_id}: trading is halted; "
            f"legs already sent: {sent_leg_ids}"
        )


class IBAdapter:
    name = "ib-adapter"
    requires_execution_history = True

    # IBKR's position `avgCost` INCLUDES the commission (M175): avgCost x qty =
    # fill x qty + commission. Measured 11 September on 17 orders. M65 reads
    # this to convert back to the fill; every other broker is read raw.
    avg_price_includes_commission = True

    def __init__(
        self,
        ib_client: IBClientProtocol,
        bus: EventBus,
        settings: Settings | None = None,
        live_trading_confirmed: bool = False,
        read_only: bool = False,
        heartbeat_interval_seconds: float = 10.0,
        initial_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        max_reconnect_attempts: int = 5,
        # Six attempts over ~1 minute at the default backoff (M125). Enough for
        # a human to finish a Gateway login; short enough that a genuinely
        # closed port still fails before the open rather than hanging.
        max_connect_attempts: int = 6,
    ) -> None:
        settings = settings or Settings()
        if settings.is_live and not live_trading_confirmed:
            raise LiveTradingNotConfirmedError(
                "trading_mode is 'live' but live_trading_confirmed was not explicitly set - "
                "the in-app confirmation dialog must accept live trading before this adapter "
                "will connect."
            )
        if not settings.is_live and settings.ibkr_port in _LIVE_PORTS:
            paper = ", ".join(f"{port} (paper {name})" for port, name in _PAPER_PORTS.items())
            raise LivePortInPaperModeError(
                f"trading_mode is 'paper' but ibkr_port={settings.ibkr_port} reaches a LIVE "
                "IBKR session. Connecting would put real orders within reach while every "
                "is_live consumer in this application - the autonomy gate, promotion-evidence "
                f"enforcement, the cost model and the mode banner - reads 'paper'. Use {paper}, "
                "or set trading_mode=live deliberately and confirm it."
            )

        self.ib_client = ib_client
        self.bus = bus
        self.settings = settings
        self.read_only = read_only
        self._cancel_halt_guard: Callable[[], bool] | None = None
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.initial_backoff_seconds = initial_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.max_reconnect_attempts = max_reconnect_attempts
        self.max_connect_attempts = max_connect_attempts

        self._heartbeat_task: asyncio.Task[None] | None = None
        self._execution_position_request: asyncio.Future[list[IBPosition]] | None = None
        self._open_orders_request: asyncio.Future[list[Any]] | None = None
        self._completed_orders_request: asyncio.Future[list[Any]] | None = None
        self._protective_scoped_owner_check = False
        if isinstance(ib_client, IB):
            self._track_wire_orders(ib_client)
        self._open_orders_sync_blocked = False
        self._open_order_session_id = 0
        self._orders: dict[str, Order] = {}
        # symbol -> contract carrying IBKR's conId. See `_qualified_contract`.
        self._qualified_contracts: dict[str, object] = {}
        self._ib_orders: dict[str, object] = {}
        # One app Order can map to several IBKR orders (M95 Stage B): a
        # bracketed entry is a parent plus two legs, a standalone protective
        # pair is two OCA legs. `_ib_orders` keeps the PRIMARY one so every
        # existing single-order path is untouched; group operations - cancel,
        # and repricing the right leg - use this.
        self._ib_groups: dict[str, list[object]] = {}
        self._mark_cache: dict[tuple[str, int, str], tuple[float, datetime]] = {}
        # A configured account activates durable per-leg identity. Without an
        # account no broker identity can be proved; the OMS holding gate will
        # refuse exposure additions when it sees unclassified positions.
        self._pending_legs = (
            PendingLegStore(Path(settings.data_dir) / "ib_pending_legs.json")
            if settings.ibkr_account_id
            else None
        )
        self._gtc_expiry = (
            GtcExpiryStore(Path(settings.data_dir) / "gtc_expiry.json")
            if settings.ibkr_account_id and not read_only
            else None
        )
        self._gtc_renewal_journal = (
            GtcRenewalJournal(Path(settings.data_dir) / "gtc_renewal_history.json")
            if settings.ibkr_account_id and not read_only
            else None
        )
        self._foreign_orders = (
            ForeignOrderQuarantine(Path(settings.data_dir) / "foreign_order_quarantine.json")
            if settings.ibkr_account_id and not read_only
            else None
        )
        self._deferred_leg_intents: dict[str, tuple[Order, str, object]] = {}
        # M175. Where a completed order's commission goes; None until wired.
        self._commission_listener: Callable[[BrokerCommission], None] | None = None
        self._commission_tallies: dict[str, _CommissionTally] = {}
        self._commission_unknown_total: set[str] = set()
        # A settled commission must never be re-tallied on reqExecutions.
        self._commission_settled: set[str] = set()

    def _begin_leg(self, order: Order, leg: object, role: str, contract: object) -> str:
        ref = leg_order_ref(order.order_id, role)
        leg.orderRef = ref  # type: ignore[attr-defined]
        if self.settings.ibkr_account_id:
            leg.account = self.settings.ibkr_account_id  # type: ignore[attr-defined]
        if self._pending_legs is not None:
            if order.side == "sell":
                # No disk operation ahead of a protective/exit order. The
                # existing OMS durable sign-off is the pre-send record.
                if ref in self._pending_legs.legs:
                    raise ValueError(f"leg {ref} already handed to broker")
                self._deferred_leg_intents[ref] = (order, role, contract)
                return ref
            self._pending_legs.begin(
                order.order_id,
                order.symbol,
                role,
                self.settings.ibkr_account_id,
                int(getattr(contract, "conId", 0) or 0),
                ref,
                self.settings.ibkr_client_id,
            )
        return ref

    def _observe_leg(self, ref: str, leg: object, trade: object) -> None:
        if self._pending_legs is None:
            return
        status = getattr(trade, "orderStatus", None)
        try:
            deferred = self._deferred_leg_intents.pop(ref, None)
            if deferred is not None:
                order, role, contract = deferred
                self._pending_legs.begin(
                    order.order_id,
                    order.symbol,
                    role,
                    self.settings.ibkr_account_id,
                    int(getattr(contract, "conId", 0) or 0),
                    ref,
                    self.settings.ibkr_client_id,
                )
            self._pending_legs.observe(
                ref,
                broker_order_id=int(getattr(leg, "orderId", 0) or 0),
                perm_id=int(getattr(leg, "permId", 0) or getattr(status, "permId", 0) or 0),
            )
            expiry_store = getattr(self, "_gtc_expiry", None)
            if (
                expiry_store is not None
                and str(getattr(leg, "orderType", "")).upper() in {"STP", "STP LMT"}
                and str(getattr(leg, "tif", "")).upper() == "GTC"
            ):
                expiry_store.mark_placed(ref, datetime.now(ZoneInfo("Australia/Sydney")))
        except (KeyError, OSError):
            logger.exception(
                "Could not persist or update broker leg %s identity after transmission; "
                "the OMS application order remains durable",
                ref,
            )

    async def pending_identity_reason(self, symbol: str) -> str | None:
        """Bounded broker reconciliation for a pending leg before a new buy.

        Stops and exits never call this method. An unreadable broker leaves the
        pending state in place and never turns it into permission to resubmit.
        """
        store = self._pending_legs
        if store is None or not store.unresolved(symbol):
            return None
        try:
            trades = await self._all_open_orders()
            if trades is not None:
                for trade in trades:
                    leg = trade.order
                    store.resolve_match(
                        str(getattr(leg, "orderRef", "") or ""),
                        str(getattr(leg, "account", "") or ""),
                        int(getattr(trade.contract, "conId", 0) or 0),
                        int(getattr(leg, "clientId", 0) or 0),
                        perm_id=int(getattr(leg, "permId", 0) or 0),
                        broker_order_id=int(getattr(leg, "orderId", 0) or 0),
                    )
            request = getattr(self.ib_client, "reqExecutionsAsync", None)
            if callable(request) and store.unresolved(symbol):
                for fill in await self._call(request(ExecutionFilter()), "reqExecutions"):
                    execution = fill.execution
                    store.resolve_match(
                        str(getattr(execution, "orderRef", "") or ""),
                        str(getattr(execution, "acctNumber", "") or ""),
                        int(getattr(fill.contract, "conId", 0) or 0),
                        int(getattr(execution, "clientId", 0) or 0),
                        perm_id=int(getattr(execution, "permId", 0) or 0),
                        broker_order_id=int(getattr(execution, "orderId", 0) or 0),
                    )
        except Exception:
            logger.exception("Could not reconcile pending IBKR leg identity for %s", symbol)
        refs = store.unresolved(symbol)
        return f"pending broker identity for {symbol}: {', '.join(refs)}" if refs else None

    def _require_managed_account(self) -> None:
        """Refuse a trading connection unless Gateway exposes only our account."""
        expected = self.settings.ibkr_account_id
        if self.read_only and not expected:
            return
        source = getattr(self.ib_client, "managedAccounts", None)
        if not callable(source):
            raise ValueError("IBKR managed account source is unavailable")
        try:
            accounts = list(source())
        except Exception as exc:
            raise ValueError("IBKR managed account source failed") from exc
        if accounts != [expected]:
            raise ValueError(
                f"IBKR managed account set does not match the configured account: {accounts!r}"
            )

    async def connect(self) -> None:
        """Connect, retrying a refused port for a bounded time (M125).

        A single attempt used to be the whole of this method, and on 21 August
        at 08:53 that cost a full restart four minutes before the ASX open: the
        Gateway process was running but nobody had logged in, so port 4002 was
        closed, `connectAsync` raised ConnectionRefusedError, and the
        application shut down. A Gateway thirty seconds late should not end the
        session before it starts.

        The asymmetry this fixes is the odd part: `_reconnect_with_backoff`
        already existed for the HEARTBEAT, so a connection lost at 14:17
        mid-session recovered by itself - as one did - while a connection not
        yet established at startup did not retry once.

        Bounded, not infinite. Six attempts over roughly a minute covers a
        human finishing a Gateway login; past that, something is wrong that
        waiting will not fix, and the original exception is raised so the
        operator sees the real reason rather than a timeout.
        """
        self._invalidate_open_order_sync()
        if (
            self.settings.market == "ASX"
            and not self.read_only
            and not self.settings.ibkr_account_id
        ):
            raise ValueError("ASX trading requires a configured IBKR account identity")
        last: Exception | None = None
        for attempt in range(1, self.max_connect_attempts + 1):
            try:
                await self._connect_session()
            except Exception as exc:  # noqa: BLE001 - any connect failure is a retry
                last = exc
                if attempt == self.max_connect_attempts:
                    break
                delay = min(
                    self.max_backoff_seconds, self.initial_backoff_seconds * (2 ** (attempt - 1))
                )
                logger.warning(
                    "IBKR connect attempt %d/%d failed (%s: %s) - retrying in %.0fs. "
                    "A Gateway that is running but not logged in refuses the port.",
                    attempt,
                    self.max_connect_attempts,
                    type(exc).__name__,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
                continue

            if attempt > 1:
                logger.info(
                    "IBKR connected on attempt %d of %d", attempt, self.max_connect_attempts
                )
            try:
                self._require_managed_account()
            except ValueError:
                self.ib_client.disconnect()
                raise
            self._open_orders_sync_blocked = False
            # ⚠️ ASK FOR THE FREE DELAYED TIER, OR IBKR ANSWERS NOTHING.
            #
            # `reqMarketDataType` defaults to 1 (real-time) on every new API
            # connection. This account has no real-time ASX subscription, so at
            # that tier every quote field comes back `nan` - and IBKR's
            # blind-trading precaution then REFUSES the order outright:
            #
            #   Error 354: You are trying to submit an order without having
            #   market data for this instrument.
            #
            # On 4 September that refused an A2M.AX exit four times in four
            # minutes while the position sat 0.61R down past its minimum hold.
            #
            # ⚠️ THE COST WAS THREE WEEKS, NOT ONE MORNING. `get_market_data`'s
            # docstring records that no `has drifted` line exists in any log
            # back to 12 August, diagnoses it as a `reqMktData`/`sleep(0)` bug
            # and fixes it with `reqTickersAsync`. That fix could not work while
            # the tier was wrong, and nobody re-checked, because a check that
            # never runs and a check that runs and passes look identical: the
            # log line is absent either way. The residual symptom was later
            # blamed on a yfinance outage that was real but not the cause.
            #
            # The evidence was already in this repo, filed under the wrong
            # question. `probe_halts.py:55` sets marketDataType=3 and gets a
            # full quote - `BHP.AX last=66.515 bid=66.51 ask=66.52` on
            # 31 August - but that measurement was made to answer M43 (trading
            # halts), so "the app must request this too" was never written down
            # as a finding of its own.
            #
            # 3 = delayed. Free for ASX, ~20 minutes behind, which is well
            # inside what a daily-cadence system needs. `getattr` for the same
            # reason as `errorEvent` below: it is not on IBClientProtocol, so a
            # minimal test double need not model it.
            set_data_type = getattr(self.ib_client, "reqMarketDataType", None)
            if callable(set_data_type):
                set_data_type(_DELAYED_MARKET_DATA)
            else:
                logger.warning(
                    "This IBKR client cannot set the market-data type, so quotes will be "
                    "requested at the real-time tier. Without a real-time subscription every "
                    "field returns nan, the price-drift check is skipped, and IBKR refuses "
                    "orders with error 354."
                )
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
            # ⚠️ The module docstring's "no ib_async Events" decision is about
            # CONNECTION HEALTH, where an active heartbeat answers the same
            # question - that stays right and is unaffected here. It does not
            # extend to order rejections: there is no polling equivalent for
            # one, Error 383 arrives on this event or nowhere (3 September).
            # Read via getattr, like reqAllOpenOrdersAsync and the other
            # optional capabilities below - errorEvent is not on
            # IBClientProtocol, so a minimal test double need not model it,
            # and only loses rejection delivery it never exercises.
            #
            # Reached only from THIS success path, never from
            # `_reconnect_with_backoff`'s own connectAsync call, so a
            # reconnect does not subscribe a second copy - eventkit invokes a
            # listener once per time it was connected, and a duplicate would
            # process every real error twice.
            error_event = getattr(self.ib_client, "errorEvent", None)
            if error_event is not None:
                error_event += self._on_ib_error
            else:
                logger.warning(
                    "IBKR client has no errorEvent attribute - order rejections will not "
                    "reach this adapter at all. Harmless against a minimal test double that "
                    "never modelled it; against the real ib_async client this is the exact "
                    "silent-non-delivery shape that let Error 383 vanish on 3 September, and "
                    "is a live-order-path regression, not routine degradation."
                )

            # M175. The ONLY place IBKR's own commission arrives - a second
            # client's reqExecutions returned BHP's stop with commission 0.0 on
            # 11 September. Same getattr rule as errorEvent, and subscribed on
            # this success path only, so a reconnect adds no duplicate.
            commission_event = getattr(self.ib_client, "commissionReportEvent", None)
            if commission_event is not None:
                commission_event += self._on_ib_commission
            return

        logger.error(
            "IBKR refused the connection %d times - giving up. Check that the Gateway "
            "is logged in and that its API port (%s) is open.",
            self.max_connect_attempts,
            self.settings.ibkr_port,
        )
        raise last if last is not None else RuntimeError("IBKR connect failed")

    async def _connect_session(self) -> None:
        async with self._open_orders_gate():
            self._invalidate_open_order_sync()
            if self.ib_client.isConnected():
                self.ib_client.disconnect()
            self._discard_snapshot_requests()
            try:
                # Both ib_async open-order calls use the same untagged End.
                # Only the adapter's account-wide request may own that stream.
                await self.ib_client.connectAsync(
                    self.settings.ibkr_host,
                    self.settings.ibkr_port,
                    self.settings.ibkr_client_id,
                    readonly=self.read_only,
                    raiseSyncErrors=True,
                    fetchFields=StartupFetchALL & ~StartupFetch.ORDERS_OPEN,
                )
            except BaseException:
                self.ib_client.disconnect()
                raise

    async def disconnect(self) -> None:
        self._invalidate_open_order_sync()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None
        self.ib_client.disconnect()
        self._discard_snapshot_requests()

    def _discard_snapshot_requests(self) -> None:
        if (terms := getattr(self, "_wire_order_terms", None)) is not None:
            terms.clear()
        for pending in (
            self._execution_position_request,
            self._open_orders_request,
            getattr(self, "_completed_orders_request", None),
        ):
            if pending is not None:
                if not pending.done():
                    pending.cancel()
                elif not pending.cancelled():
                    pending.exception()
        self._execution_position_request = None
        self._open_orders_request = None
        self._completed_orders_request = None

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_interval_seconds)
            if not await self._is_healthy():
                await self._reconnect_with_backoff()

    async def _is_healthy(self) -> bool:
        if not self.ib_client.isConnected():
            return False
        try:
            await self._call(self.ib_client.reqCurrentTimeAsync(), "reqCurrentTime")
        except Exception:  # noqa: BLE001 - any failure here means "unhealthy"
            return False
        return True

    async def _reconnect_with_backoff(self) -> None:
        self._invalidate_open_order_sync()
        for attempt in range(self.max_reconnect_attempts):
            delay = min(self.max_backoff_seconds, self.initial_backoff_seconds * (2**attempt))
            await asyncio.sleep(delay)
            try:
                await self._connect_session()
            except Exception as exc:  # noqa: BLE001 - any connect failure just means "retry"
                logger.warning("IBKR reconnect attempt %d failed: %s", attempt + 1, exc)
                continue
            if self.ib_client.isConnected():
                try:
                    self._require_managed_account()
                except ValueError:
                    self.ib_client.disconnect()
                    self._discard_snapshot_requests()
                    logger.critical("IBKR reconnect exposed a different managed account set")
                    await self.bus.publish(
                        KillSwitchEvent(
                            reason="IBKR managed account mismatch after reconnect",
                            triggered_by="ib-adapter",
                        )
                    )
                    return
                self._open_orders_sync_blocked = False
                logger.info("IBKR reconnected after %d attempt(s)", attempt + 1)
                return

        logger.error("IBKR reconnect attempts exhausted - halting new orders")
        await self.bus.publish(
            KillSwitchEvent(
                reason="IBKR connection lost and reconnect attempts exhausted",
                triggered_by="ib-adapter",
            )
        )

    def open_order_session(self) -> int:
        session: int = getattr(self, "_open_order_session_id", 0)
        return session

    def _invalidate_open_order_sync(self) -> None:
        self._open_orders_sync_blocked = True
        self._open_order_session_id += 1

    def _require_open_order_sync(self, *, session: int | None = None) -> None:
        if getattr(self, "_open_orders_sync_blocked", False):
            raise ConnectionError("IBKR open orders unavailable until synchronization completes")
        if session is not None and self.open_order_session() != session:
            raise ConnectionError("IBKR open-order session changed")

    def _check_not_read_only(self) -> None:
        if self.read_only:
            raise ReadOnlyModeError(
                "IBAdapter is in read-only mode - cannot place/modify/cancel orders"
            )
        self._require_open_order_sync()

    _SIZE_LIMIT_PATTERN = re.compile(r"Size Limit of (\d+)")

    def _audit_size_limit(self, message: str) -> None:
        """Compare the broker's stated size limit with what we were configured.

        ⚠️ AUDITS, NEVER DECIDES. The parsed number is not applied: a rail that
        depended on IBKR's error wording staying stable would be one string
        change away from silently doing nothing. The configured value is the
        belief; this is what catches it drifting.

        ⚠️ And the TWS dialog is not that source either. On 4 September the
        preset read 20,000 while the broker accepted a 64,229-share order, so
        the number an operator reads off the screen can disagree with what is
        actually enforced. This line - the broker's own words at the moment it
        refused - is the only figure worth trusting.
        """
        match = self._SIZE_LIMIT_PATTERN.search(message)
        if match is None:
            return
        broker_limit = int(match.group(1))
        configured = self.settings.broker_max_order_shares
        if configured is None:
            logger.warning(
                "The broker enforces an order-size limit of %d shares and "
                "broker_max_order_shares is UNSET, so the sizer will keep proposing "
                "above it. Set it to %d.",
                broker_limit,
                broker_limit,
            )
        elif configured != broker_limit:
            logger.warning(
                "broker_max_order_shares is %d but the broker says its limit is %d. "
                "One of them is wrong and the sizer is trusting the configured value.",
                configured,
                broker_limit,
            )

    async def _qualified_contract(self, symbol: str) -> object | None:
        """The contract with IBKR's own conId on it, or None.

        ⚠️ THIS IS WHY `get_market_data` RETURNED NOTHING, and the reason was
        misdiagnosed three times. `to_ib_contract` builds a Stock with
        `conId=0`, and **`reqMktData` RAISES `ValueError` on a conId-less
        contract** - measured against Gateway on 4 September, where the
        unqualified call raised for both BHP.AX and ANZ.AX while the qualified
        one returned 62.25 and 37.95 in the same run.

        `probe_halts.py` has carried the warning since it was written: "reqTickers
        hashes the contract and a conId-less one raises. The app's own adapter
        does this" - which was not true of this method.

        ⚠️ It is NOT that snapshots have no delayed tier. An earlier version of
        this file said so, and a direct comparison the same evening returned
        IDENTICAL prices from `reqTickersAsync` and a streaming request. That
        claim is retracted. Streaming is kept because it is measured to work,
        not because the snapshot was proved broken.

        Cached: qualification is a network round trip and the conId for a
        symbol does not change within a session. A failure is not cached, so a
        transient one does not disable quotes for the rest of the run.
        """
        cached = self._qualified_contracts.get(symbol)
        if cached is not None:
            return cached
        qualify = getattr(self.ib_client, "qualifyContractsAsync", None)
        raw = to_ib_contract(symbol, self.settings.market)
        if not callable(qualify):
            # A test double that never modelled qualification. Returning the
            # raw contract keeps those doubles working and loses nothing they
            # exercise; the real client always has this method.
            return raw
        try:
            qualified = await self._call(qualify(raw), f"qualifyContracts({symbol})")
        except Exception:  # noqa: BLE001 - an unknown symbol is not an error here
            logger.debug("IBKR could not qualify a contract for %s", symbol)
            return None
        if not qualified:
            return None
        contract: object = qualified[0]
        self._qualified_contracts[symbol] = contract
        return contract

    async def get_market_data(self, symbol: str) -> dict[str, float]:
        """A quote, from a QUALIFIED contract - which is what was missing.

        The history matters, because this line has now been wrong twice. It
        first called `reqMktData` and `await asyncio.sleep(0)` - one event-loop
        yield - then read a `Ticker` whose fields default to `nan`. That was
        diagnosed as "not waiting long enough" and replaced with
        `reqTickersAsync`, which does wait. It still returned `nan`.

        ⚠️ A THIRD DIAGNOSIS - "snapshots have no delayed tier" - was written
        here and RETRACTED the same evening: a direct comparison returned
        IDENTICAL prices from `reqTickersAsync` and a streaming request. The
        real cause is in `_qualified_contract` below: an unqualified contract
        makes `reqMktData` raise. Streaming is kept because it is measured to
        work, and the 0.11s-0.77s first-tick measurement stands, which is what
        the bound below is set from.

        Why it is worth fixing at all: `AutonomousExecutor._current_price` is
        the consumer, and its `None` return SKIPS the price-drift check - the
        one guard between an order parked for eighty minutes and being signed
        at a price nobody chose.

        ⚠️ The subscription is cancelled in a `finally`. IBKR caps concurrent
        market data lines, and leaking one per sign-off would eventually take
        the feed down by the same slow path it is meant to protect.
        """
        stream = getattr(self.ib_client, "reqMktData", None)
        if not callable(stream):
            return {}
        contract = await self._qualified_contract(symbol)
        if contract is None:
            return {}

        try:
            ticker = stream(contract, "", False, False)
        except Exception:  # noqa: BLE001 - unresolvable contract, no quote
            logger.debug("IBKR would not accept a market data request for %s", symbol)
            return {}
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _QUOTE_WAIT_SECONDS
            while True:
                quote = _finite_quote(ticker)
                if quote or loop.time() >= deadline:
                    return quote
                await asyncio.sleep(_QUOTE_POLL_SECONDS)
        finally:
            cancel = getattr(self.ib_client, "cancelMktData", None)
            if callable(cancel):
                try:
                    cancel(contract)
                except Exception:  # noqa: BLE001 - a failed cancel must not
                    # cost the caller its quote; the line is reclaimed on
                    # disconnect either way.
                    logger.debug("Could not cancel the quote subscription for %s", symbol)

    async def price_observation(self, symbol: str) -> PriceObservation:
        """Capture a source-dated last print; never infer source time from receipt."""
        observed = datetime.now(UTC)
        unavailable = PriceObservation(None, None, None, None, observed)
        stream = getattr(self.ib_client, "reqMktData", None)
        if not callable(stream):
            return unavailable
        contract = await self._qualified_contract(symbol)
        if contract is None:
            return unavailable
        try:
            ticker = stream(contract, "", False, False)
        except Exception:
            logger.exception("IBKR quote request failed for %s", symbol)
            return unavailable
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _QUOTE_WAIT_SECONDS
            while True:
                raw = getattr(ticker, "last", None)
                try:
                    value = None if raw is None else float(raw)
                except (TypeError, ValueError):
                    value = None
                source = getattr(ticker, "delayedLastTimestamp", None)
                tier = getattr(ticker, "marketDataType", None)
                observation = PriceObservation(
                    value,
                    "last" if raw is not None else None,
                    int(tier) if isinstance(tier, int) else None,
                    source if isinstance(source, datetime) else None,
                    datetime.now(UTC),
                )
                if (
                    observation.refusal(
                        max_age=timedelta(seconds=self.settings.current_quote_max_age_seconds)
                    )
                    is None
                    or loop.time() >= deadline
                ):
                    return observation
                await asyncio.sleep(_QUOTE_POLL_SECONDS)
        finally:
            cancel = getattr(self.ib_client, "cancelMktData", None)
            if callable(cancel):
                try:
                    cancel(contract)
                except Exception:
                    logger.exception("Could not cancel quote subscription for %s", symbol)

    async def get_historical(self, symbol: str, bars: int) -> list[dict[str, float]]:
        contract = to_ib_contract(symbol, self.settings.market)
        bar_data = await self._call(
            self.ib_client.reqHistoricalDataAsync(
                contract,
                endDateTime=None,
                durationStr=f"{bars} D",
                barSizeSetting="1 day",
                whatToShow="TRADES",
                useRTH=True,
            ),
            "reqHistoricalData",
        )
        return [{"close": float(bar.close)} for bar in bar_data]  # type: ignore[attr-defined]

    def _register(self, order: Order, ib_order: object, group: list[object]) -> None:
        self._orders[order.order_id] = order
        self._ib_orders[order.order_id] = ib_order
        self._ib_groups[order.order_id] = group

    async def _place_bracket(self, order: Order, contract: object) -> Order:
        """An entry plus its protective legs, in IBKR's required order (M95 B).

        The parent goes first and UNTRANSMITTED so it cannot reach the market
        ahead of its protection; `placeOrder` assigns its `orderId` (real
        ib_async does this when the field is unset), which the legs then
        reference as `parentId`; the final leg carries `transmit=True` and
        releases the group.
        """
        parent = to_ib_parent(order)
        parent_ref = self._begin_leg(order, parent, "primary", contract)
        parent_trade = self.ib_client.placeOrder(contract, parent)  # type: ignore[arg-type]
        self._observe_leg(parent_ref, parent, parent_trade)
        group: list[object] = [parent]
        for leg in to_ib_protective_legs(order, parent.orderId):
            role = "stop" if leg.orderType == "STP" else "target"
            ref = self._begin_leg(order, leg, role, contract)
            trade = self.ib_client.placeOrder(contract, leg)  # type: ignore[arg-type]
            self._observe_leg(ref, leg, trade)
            group.append(leg)

        app_order_id = order.order_id
        self._register(order, parent, group)
        # The 26 August incident was TWO BRACKETS (item 56) - the parent here
        # carries exactly the same permId=0-at-return shape as the plain path,
        # so it gets exactly the same wait.
        if order.side == "buy":
            await self._await_perm_id(parent_trade, app_order_id)
            self._observe_leg(parent_ref, parent, parent_trade)
        result = from_ib_trade(parent_trade, order)
        if result.order_id != app_order_id:
            self._register(result, parent, group)
        return result

    async def _place_oca(self, order: Order, contract: object) -> Order:
        """A standalone protective stop and target, mutually exclusive at the
        broker rather than merely both present (M33)."""
        pair = to_ib_oca_pair(order, oca_group=f"qat-{order.order_id}")
        trades = []
        refs: dict[int, str] = {}
        for leg in pair:
            role = "primary" if leg.orderType == "STP" else "target"
            ref = self._begin_leg(order, leg, role, contract)
            trade = self.ib_client.placeOrder(contract, leg)  # type: ignore[arg-type]
            self._observe_leg(ref, leg, trade)
            refs[id(leg)] = ref
            trades.append(trade)

        app_order_id = order.order_id
        stop_leg = next(leg for leg in pair if leg.orderType == "STP")
        self._register(order, stop_leg, list(pair))
        # The STOP leg's identity is the one worth carrying: it is the
        # protection, and it is what `resting_stops` will later have to match.
        stop_trade = trades[pair.index(stop_leg)]
        # Same permId=0-at-return shape as the other two paths (item 56): the
        # wait belongs on the leg whose identity is actually carried forward.
        self._observe_leg(refs[id(stop_leg)], stop_leg, stop_trade)
        result = from_ib_trade(stop_trade, order)
        if result.order_id != app_order_id:
            self._register(result, stop_leg, list(pair))
        return result

    async def recent_fills(
        self, since: datetime, symbols: list[str] | None = None, *, require_valid: bool = False
    ) -> list[BrokerFill]:
        """Executions IBKR performed that this app did not transmit (M34/M48).

        A protective stop or target filling closes a position with no order
        leaving this process, so nothing publishes `OrderFilledEvent`. Without
        this, `absorb_broker_fills` returns immediately: the ledger never
        records the closed trade, reconciliation reads the changed quantity as
        a discrepancy and trips the kill-switch on a stop doing its job, and
        `_correct_announced_price` (M70/M71) never runs at all.

        **`reqExecutions`, not `IB.fills()`.** `IB.fills()` is documented "all
        fills from this session", so it cannot see a fill that happened while
        the app was DOWN - which is precisely the case this method exists for.
        The wrong choice would pass every test and fail only on the restart
        that mattered.

        **The window is applied HERE, on fill time.** `ExecutionFilter` carries
        a `time`, and it is deliberately not used to bound the answer: the retired broker's
        `after=` read like "activity since then" and turned out to mean
        `submitted_at`, so the one execution the method existed to catch was
        the one it could not see (M48). A broker-side filter whose semantics
        have not been MEASURED is not trusted to decide what this returns.

        **Two things still unmeasured, recorded rather than assumed.** Whether
        executions are `clientId`-scoped the way open orders turned out to be
        (a cancel from the wrong clientId fails with error 10147 while
        `reqAllOpenOrders` still shows the order) - `ExecutionFilter` is left
        with its default clientId, expected to mean "all", and that expectation
        is untested. And how far back IBKR's executions actually go, which is
        Task 1's question 4 and needs a real fill. If retention proves large
        enough that asking for everything is wasteful, bound the request
        broker-side ONLY after measuring what `time` does.
        """
        if symbols is not None and not symbols:
            # Nothing tracked, so nothing can have closed behind our back - and
            # no reason to spend a request establishing that.
            return []

        request = getattr(self.ib_client, "reqExecutionsAsync", None)
        if not callable(request):
            if require_valid:
                raise RuntimeError("IBKR execution requests are unavailable")
            return []
        # IB.fills() is a session-scoped local cache of streamed callbacks.
        # It is NEVER the authoritative fill list or timestamp; it exists here
        # only to diagnose the 11-hour streamed/requested discrepancy observed
        # on the DU paper account in October 2026.
        streamed: dict[str, datetime] = {}
        cache = getattr(self.ib_client, "fills", None)
        if callable(cache):
            try:
                for row in cache():
                    execution = getattr(row, "execution", None)
                    stamp = getattr(execution, "time", None)
                    exec_id = str(getattr(execution, "execId", "") or "")
                    if exec_id and isinstance(stamp, datetime) and stamp.tzinfo is not None:
                        streamed[exec_id] = stamp
            except Exception:
                logger.exception("Could not inspect local streamed execution times")
        executions = await self._call(request(ExecutionFilter()), "reqExecutions")

        wanted = set(symbols) if symbols else None
        fills: list[BrokerFill] = []
        for execution in executions:
            raw_execution = getattr(execution, "execution", None)
            if wanted is not None and (
                from_ibkr(execution.contract.symbol, self.settings.market) not in wanted
            ):
                continue
            execution_account = str(getattr(raw_execution, "acctNumber", "") or "")
            if self.settings.ibkr_account_id and execution_account != self.settings.ibkr_account_id:
                if require_valid and not execution_account:
                    raise ValueError("IBKR execution has no account for a held symbol")
                logger.warning(
                    "Ignoring IBKR execution for another or unidentified account: execId=%s "
                    "account=%s",
                    getattr(raw_execution, "execId", ""),
                    execution_account,
                )
                continue
            exec_id = str(getattr(raw_execution, "execId", "") or "")
            streamed_time = streamed.get(exec_id)
            requested_time = getattr(raw_execution, "time", None)
            if (
                streamed_time is not None
                and isinstance(requested_time, datetime)
                and requested_time.tzinfo is not None
            ):
                difference = abs(
                    (requested_time.astimezone(UTC) - streamed_time.astimezone(UTC)).total_seconds()
                )
                if difference > 1:
                    logger.warning(
                        "IBKR execution time discrepancy execId=%s streamed=%r "
                        "requested=%r difference_seconds=%g host_timezone=%s TimezoneTWS=%r",
                        exec_id,
                        streamed_time,
                        requested_time,
                        difference,
                        datetime.now().astimezone().tzinfo,
                        getattr(self.ib_client, "TimezoneTWS", None),
                    )
            store = self._pending_legs
            app_id = None
            if store is not None:
                reference = str(getattr(raw_execution, "orderRef", "") or "")
                app_id = store.application_id_for(reference)
                if app_id is not None:
                    matched = store.resolve_match(
                        reference,
                        execution_account,
                        int(getattr(execution.contract, "conId", 0) or 0),
                        int(getattr(raw_execution, "clientId", 0) or 0),
                        perm_id=int(getattr(raw_execution, "permId", 0) or 0),
                        broker_order_id=int(getattr(raw_execution, "orderId", 0) or 0),
                    )
                    if not matched:
                        if require_valid:
                            raise ValueError(f"IBKR execution {exec_id} has conflicting identity")
                        logger.error(
                            "Ignoring IBKR execution whose orderRef matches a pending leg but "
                            "account, conId, clientId or permId does not: execId=%s orderRef=%s",
                            exec_id,
                            reference,
                        )
                        continue
            fill = from_ib_fill(execution, self.settings.market)
            if fill is None:
                if require_valid:
                    raise ValueError(f"IBKR execution {exec_id} is invalid for reconciliation")
                continue
            if app_id is not None:
                fill = replace(fill, app_order_id=app_id)
            if fill.filled_at <= since:
                continue
            # The app reference survives a late permId without relying on a
            # client/session-scoped order number that may be reused.
            if fill.app_order_id is not None and fill.order_id != fill.app_order_id:
                await self.bus.publish(
                    BrokerOrderIdResolvedEvent(
                        order_id=fill.order_id,
                        app_order_id=fill.app_order_id,
                    )
                )
            fills.append(fill)
        return fills

    async def execution_reconciliation_fills(
        self, since: datetime, symbols: list[str]
    ) -> list[BrokerFill]:
        """Read requested history for a halt without dropping invalid rows in scope."""
        return await self.recent_fills(since, symbols, require_valid=True)

    async def open_orders(self) -> list[RestingOrder]:
        """Every order working at the broker, unfiltered (M141, item 23).

        **`reqAllOpenOrders`, not `openTrades`.** `openTrades()` is CLIENT
        SCOPED: on 24 August it reported no protective stops while sixteen were
        resting, because they belonged to clientId 1 and the probe was 99. The
        sync form is a `util.run` wrapper that raises "event loop is already
        running" inside the app (the M102 trap, hit three times in one
        afternoon), so this uses the async form and nothing else.

        An empty list means a successful query found no orders. An unavailable
        query raises: treating a connection failure as an empty book can cause
        recovery to place a duplicate sell over an order it could not observe.
        """
        trades = await self._all_open_orders()
        if trades is None:
            raise RuntimeError("IBKR could not verify the open-order book")
        return [self._order_row(trade) for trade in trades]

    def _track_wire_orders(self, client: IB) -> None:
        """Keep account and linkage fields that ib_async omits when merging callbacks."""
        wrapper = client.wrapper
        original = wrapper.openOrder
        terms: dict[tuple[int, int, int], tuple[Any, Any, str]] = {}
        self._wire_order_terms = terms

        def observe(order_id: int, contract: Any, order: Any, state: Any) -> None:
            if not order.whatIf:
                key = (order.clientId, order.orderId, order.permId)
                terms[key] = (copy(order), copy(contract), state.status)
            original(order_id, contract, order, state)

        setattr(wrapper, "openOrder", observe)  # noqa: B010 - Replace the instance callback.

    def _order_row(self, trade: Any) -> RestingOrder:
        terms = getattr(self, "_wire_order_terms", None)
        if terms is None:
            return from_ib_open_order(trade, self.settings.market)
        cached = trade.order
        raw = terms.get((cached.clientId, cached.orderId, cached.permId))
        if raw is None:
            raise SelectedStopRefused(
                "A live order lacks fresh broker identity and linkage evidence."
            )
        order, contract, raw_status = raw
        status = trade.orderStatus
        # A newer PendingCancel/terminal update or a non-working raw state
        # must not be promoted to stable protection by either source.
        working = {"Submitted", "PreSubmitted"}
        if status.status in working and raw_status not in working:
            status = replace(status, status=raw_status)
        row = replace(trade, order=order, contract=contract, orderStatus=status)
        translated = from_ib_open_order(row, self.settings.market)
        if translated.status in TERMINAL_STATUSES and translated.filled_quantity == 0:
            # openOrder alone does not prove zero fills on a terminal order.
            return replace(translated, filled_quantity=None)
        return translated

    def _owns_open_order(self, trade: object) -> bool:
        """A visible order is ours only with a matching durable leg identity."""
        store = self._pending_legs
        if store is None:
            return False
        order = trade.order  # type: ignore[attr-defined]
        contract = trade.contract  # type: ignore[attr-defined]
        order_id = int(getattr(order, "orderId", 0) or 0)
        perm_id = int(getattr(order, "permId", 0) or 0)
        if not order_id or not perm_id:
            return False
        ref = str(getattr(order, "orderRef", "") or "")
        leg = store.legs.get(ref)
        return bool(
            leg is not None
            and leg.resolved
            and leg.symbol == from_ibkr(str(getattr(contract, "symbol", "")), self.settings.market)
            and leg.account == str(getattr(order, "account", "") or "")
            and leg.account == self.settings.ibkr_account_id
            and leg.client_id == int(getattr(order, "clientId", 0) or 0)
            and leg.client_id == self.settings.ibkr_client_id
            and leg.con_id == int(getattr(contract, "conId", 0) or 0)
            and leg.broker_order_id == order_id
            and leg.perm_id == perm_id
        )

    def owns_resting_order(self, order: RestingOrder) -> bool:
        """Proof that a translated order matches a durable QAT leg identity."""
        store = self._pending_legs
        if store is None or not order.order_ref or not order.perm_id or not order.broker_order_id:
            return False
        leg = store.legs.get(order.order_ref)
        return bool(
            leg is not None
            and leg.resolved
            and leg.symbol == order.symbol
            and leg.account == order.account == self.settings.ibkr_account_id
            and leg.client_id == order.owner_client_id == self.settings.ibkr_client_id
            and leg.con_id == order.con_id
            and leg.broker_order_id == order.broker_order_id
            and leg.perm_id == order.perm_id
        )

    async def foreign_order_reason(self, symbol: str) -> str | None:
        """Block exposure until DS clears any observed foreign-order quarantine."""
        trades = await self._all_open_orders()
        if trades is None:
            raise RuntimeError("IBKR open-order book is unavailable")
        quarantine = getattr(self, "_foreign_orders", None)
        for trade in trades:
            resting = from_ib_open_order(trade, self.settings.market)
            if resting.symbol != symbol or resting.status in TERMINAL_STATUSES:
                continue
            if not self._owns_open_order(trade):
                if quarantine is not None:
                    quarantine.record(symbol, self._foreign_identity(trade))
                logger.critical(
                    "OPERATOR ACTION REQUIRED: unowned broker order on %s; "
                    "exposure addition is blocked until DS clears its quarantine",
                    symbol,
                )
                return f"unowned broker order on {symbol}; DS clearance required"
        return quarantine.reason(symbol) if quarantine is not None else None

    @staticmethod
    def _foreign_identity(trade: object) -> dict[str, int]:
        order = trade.order  # type: ignore[attr-defined]
        contract = trade.contract  # type: ignore[attr-defined]
        return {
            "order_id": int(getattr(order, "orderId", 0) or 0),
            "perm_id": int(getattr(order, "permId", 0) or 0),
            "client_id": int(getattr(order, "clientId", 0) or 0),
            "con_id": int(getattr(contract, "conId", 0) or 0),
        }

    async def clear_foreign_order_quarantine(
        self, symbol: str, *, operator: str, ds_approval_ref: str
    ) -> bool:
        """Clear only after an independent broker read proves the symbol clean."""
        self._check_not_read_only()
        configured = self.settings.operator_name.strip()
        if not configured or operator.strip() != configured or not ds_approval_ref.strip():
            raise ValueError("configured operator and DS approval reference are required")
        quarantine = self._foreign_orders
        if quarantine is None:
            raise RuntimeError("foreign-order quarantine is unavailable")
        trades = await self._all_open_orders()
        if trades is None:
            raise RuntimeError("IBKR open-order book is unavailable")
        if any(
            from_ib_open_order(trade, self.settings.market).symbol == symbol
            and from_ib_open_order(trade, self.settings.market).status not in TERMINAL_STATUSES
            and not self._owns_open_order(trade)
            for trade in trades
        ):
            raise ValueError(f"unowned broker order still working on {symbol}")
        return quarantine.clear(
            symbol, operator=configured, ds_approval_ref=ds_approval_ref.strip()
        )

    async def recovery_identity(self, symbol: str) -> tuple[str, int]:
        account = self.settings.ibkr_account_id
        if not account:
            raise ValueError("Configure the recovery account before qualifying an exit plan.")
        session = self.open_order_session()
        self._require_open_order_sync(session=session)
        self._require_managed_account()
        contract = await self._qualified_contract(symbol)
        self._require_open_order_sync(session=session)
        self._require_managed_account()
        con_id = int(getattr(contract, "conId", 0) or 0)
        if con_id <= 0:
            raise ValueError(f"IBKR could not qualify the recovery contract for {symbol}.")
        return account, con_id

    async def closing_executions(self, plan: ExitRecovery) -> list[ClosingExecution]:
        request = getattr(self.ib_client, "reqExecutionsAsync", None)
        if not callable(request) or plan.capture_account != self.settings.ibkr_account_id:
            raise ValueError("IBKR cannot retrieve executions for the recovery account.")
        self._require_open_order_sync()
        session = self.open_order_session()
        fills = await self._call(
            # Apply the window to canonical execution times after the read.
            # Gateway-side time filtering has not been measured for this account.
            request(ExecutionFilter(acctCode=plan.capture_account)),
            "closed recovery executions",
        )
        self._require_open_order_sync(session=session)
        rows = []
        for fill in fills:
            contract = fill.contract
            if int(contract.conId or 0) != plan.capture_con_id:
                if from_ibkr(contract.symbol, self.settings.market) == plan.symbol:
                    raise ValueError("IBKR execution contract conflicts with the recovery plan.")
                continue
            native = fill.execution
            normalized = from_ib_fill(fill, self.settings.market)
            if (
                normalized is None
                or normalized.execution_quantity is None
                or str(native.acctNumber) != plan.capture_account
            ):
                raise ValueError("IBKR returned an unattributable recovery execution.")
            rows.append(
                ClosingExecution(
                    str(native.execId or ""),
                    int(native.permId or 0),
                    str(native.acctNumber),
                    int(contract.conId),
                    normalized.side,
                    normalized.execution_quantity,
                    normalized.filled_at,
                )
            )
        return rows

    async def completed_orders(self) -> list[RestingOrder]:
        """Broker terminal rows, including legacy rows with orderId zero.

        Cancellation confirmation must use permId as well as orderId: IBKR's
        completed-order response can report zero for an older orderId while
        retaining its permanent identity. A failed read is never a clean book.
        """
        request = getattr(self.ib_client, "reqCompletedOrdersAsync", None)
        if not callable(request):
            raise RuntimeError("IBKR cannot verify completed orders")
        self._require_open_order_sync()
        session = self.open_order_session()
        pending = getattr(self, "_completed_orders_request", None)
        if pending is not None and not pending.done():
            raise RuntimeError("An earlier IBKR completed-order request is still pending")
        if pending is not None and not pending.cancelled():
            pending.exception()
        self._completed_orders_request = asyncio.ensure_future(request(False))
        trades = await self._call(
            asyncio.shield(self._completed_orders_request), "reqCompletedOrders"
        )
        self._require_open_order_sync(session=session)
        account = str(self.settings.ibkr_account_id or "")
        return [
            from_ib_open_order(trade, self.settings.market, completed=True)
            for trade in trades
            if str(getattr(trade.order, "account", "") or "") == account
        ]

    async def resting_stop_orders(self) -> dict[str, RestingStopOrder]:
        """Protective stops actually working at the broker, with enough to
        CHANGE one (M31b/M39, Stage 1 Task 4).

        This is the primary; `resting_stops` derives from it. One scan rather
        than two, because two could disagree about what counts as protection
        and "protected" is the answer the re-arm acts on.

        **`reqAllOpenOrders`, not `openTrades`.** `openTrades()` returns only
        the CONNECTED client's orders. A stop placed under a different clientId
        would be invisible to it - and invisible protection reads as NO
        protection, so the app would re-arm a position that is already
        protected and the duplicate would be refused for insufficient shares.
        The same measurement that showed this also showed the trap in the other
        direction: an order visible here may still not be CANCELLABLE from this
        connection, which is why the record carries `owner_client_id`.

        Returns an empty dict when nothing is working, which
        `OMS.verify_position_stops` reads as "no protection found" - and it
        means we went and looked, not that a page ran out.
        """
        trades = await self._all_open_orders()
        if trades is None:
            raise RuntimeError("IBKR could not verify protective orders")

        resting: dict[str, RestingStopOrder] = {}
        observed_stops: list[RestingStopOrder] = []
        owned_stops: list[RestingStopOrder] = []
        for trade in trades:
            stop = from_ib_resting_stop(trade, self.settings.market)
            if stop is None:
                continue
            # All visible stops need an age warning, including TWS/manual legs.
            # Ownership below still determines what may count as QAT protection.
            observed_stops.append(stop)
            if (
                self.settings.ibkr_account_id
                and not self.read_only
                and not self._owns_open_order(trade)
            ):
                quarantine = getattr(self, "_foreign_orders", None)
                if quarantine is not None:
                    quarantine.record(stop.symbol, self._foreign_identity(trade))
                logger.critical(
                    "OPERATOR ACTION REQUIRED: unowned stop on %s is not QAT protection",
                    stop.symbol,
                )
                continue
            owned_stops.append(stop)
            existing = resting.get(stop.symbol)
            if existing is None:
                resting[stop.symbol] = stop
                continue
            logger.warning(
                "%s has TWO live protective stops at the broker (%s @ %s and %s @ %s) - "
                "reporting the one that would fire first. A duplicate re-arm or a leg that "
                "outlived its parent.",
                stop.symbol,
                existing.order_id,
                existing.stop_price,
                stop.order_id,
                stop.stop_price,
            )
            resting[stop.symbol] = tighter_stop(
                existing, stop, selling=str(trade.order.action).upper() == "SELL"
            )
        expiry_store = getattr(self, "_gtc_expiry", None)
        if expiry_store is not None:
            expiry_store.record(observed_stops, owned_stops=owned_stops)
            today = datetime.now(ZoneInfo("Australia/Sydney")).date()
            for alert in expiry_store.due_alerts(today):
                logger.critical(
                    "OPERATOR ACTION REQUIRED: stop %s (%s) approaches its expected "
                    "GTC cancellation or has unknown placement age; verify protection "
                    "and decide the exit with DS",
                    alert["symbol"],
                    alert["order_id"],
                )
        return resting

    def last_owned_protection(
        self, symbol: str, order_ref: str | None = None
    ) -> dict[str, object] | None:
        store = self._gtc_expiry
        return store.last_owned_stop(symbol, order_ref) if store is not None else None

    async def resting_stops(self) -> dict[str, float]:
        """Symbol to stop price, from the one scan `resting_stop_orders` runs.

        M31b. The app keeps its own record of the stops it attached, and that
        record has been wrong: on 31 July six brackets' take-profit legs
        expired at the close, the paired stops were cancelled with them, and
        nothing noticed - reconciliation compares filled quantities and an
        expired protective leg changes none.
        """
        return {
            symbol: stop.stop_price for symbol, stop in (await self.resting_stop_orders()).items()
        }

    async def _gtc_renewal_snapshot(self, symbol: str) -> GtcRenewalPlan:
        trades = await self._all_open_orders()
        if trades is None:
            raise RuntimeError("IBKR open-order book is unavailable for GTC renewal")
        matches: list[GtcRenewalPlan] = []
        for trade in trades:
            resting = from_ib_open_order(trade, self.settings.market)
            if resting.symbol != symbol or resting.status in TERMINAL_STATUSES:
                continue
            if not self._owns_open_order(trade):
                raise ValueError(f"unowned order on {symbol} blocks GTC renewal")
            stop = from_ib_resting_stop(trade, self.settings.market)
            if stop is None:
                continue  # An owned OCA target may accompany the stop.
            order = trade.order
            if (
                str(order.tif) != "GTC"
                or str(order.action).upper() != "SELL"
                or stop.auto_cancel_date is None
            ):
                raise ValueError(f"GTC stop terms or auto-cancel date are unverified on {symbol}")
            matches.append(
                GtcRenewalPlan(
                    symbol=stop.symbol,
                    order_id=stop.order_id,
                    broker_order_id=int(order.orderId),
                    quantity=stop.quantity,
                    stop_price=stop.stop_price,
                    auto_cancel_date=stop.auto_cancel_date,
                    account=str(order.account),
                    con_id=int(trade.contract.conId),
                    oca_group=str(order.ocaGroup or ""),
                    oca_type=int(order.ocaType or 0),
                )
            )
        if len(matches) != 1:
            raise ValueError(f"exactly one owned working GTC stop is required on {symbol}")
        return matches[0]

    async def plan_gtc_renewal(self, symbol: str) -> GtcRenewalPlan:
        """Read the broker and produce exact terms for separate human approval."""
        return await self._gtc_renewal_snapshot(symbol)

    async def apply_approved_gtc_renewal(
        self, plan: GtcRenewalPlan, *, approved_plan_sha256: str, operator: str
    ) -> GtcRenewalPlan:
        """Amend the same owned stop in place; never cancel it or loosen terms."""
        self._check_not_read_only()
        configured = self.settings.operator_name.strip()
        if not configured or operator.strip() != configured or approved_plan_sha256 != plan.digest:
            raise ValueError("named operator and exact approved GTC plan hash are required")
        journal = self._gtc_renewal_journal
        if journal is None:
            raise ValueError("durable GTC renewal journal is unavailable")
        before = await self._gtc_renewal_snapshot(plan.symbol)
        if before != plan:
            raise ValueError("GTC renewal broker terms changed since approval")
        holdings = [
            position
            for position in await self.positions()
            if position.symbol == plan.symbol and position.qat_holding
        ]
        if len(holdings) != 1 or not math.isclose(
            holdings[0].quantity, plan.quantity, abs_tol=1e-6
        ):
            raise ValueError("GTC renewal stop does not cover the verified QAT holding")
        journal.append(
            {
                "status": "approved_intent",
                "operator": configured,
                "plan_sha256": plan.digest,
                "at_utc": datetime.now(UTC).isoformat(),
            }
        )
        # An in-place amendment preserves the original stop throughout. IBKR
        # assigns a new auto-expire date to modified GTC orders; a missing
        # extension is reported as failure, never mistaken for renewal.
        try:
            await self.modify_order(plan.order_id, stop_price=plan.stop_price)
            after = await self._gtc_renewal_snapshot(plan.symbol)
            if (
                after.symbol,
                after.order_id,
                after.broker_order_id,
                after.quantity,
                after.stop_price,
                after.account,
                after.con_id,
                after.oca_group,
                after.oca_type,
            ) != (
                plan.symbol,
                plan.order_id,
                plan.broker_order_id,
                plan.quantity,
                plan.stop_price,
                plan.account,
                plan.con_id,
                plan.oca_group,
                plan.oca_type,
            ) or after.auto_cancel_date <= plan.auto_cancel_date:
                raise RuntimeError(
                    "in-place GTC renewal did not extend the broker auto-cancel date"
                )
            journal.append(
                {
                    "status": "confirmed",
                    "operator": configured,
                    "plan_sha256": plan.digest,
                    "new_auto_cancel_date": after.auto_cancel_date.isoformat(),
                    "at_utc": datetime.now(UTC).isoformat(),
                }
            )
        except Exception:
            logger.critical(
                "OPERATOR ACTION REQUIRED: GTC renewal on %s was not confirmed and requires "
                "independent broker reconciliation",
                plan.symbol,
                exc_info=True,
            )
            raise
        return after

    def _price_side(self, order: Order, field: str) -> str:
        """Which side a given price field is actually transmitted as (M123).

        Protective legs REVERSE the entry's side - a long's stop and its target
        are both SELLs - unless the order IS the resting stop, in which case its
        own side is already the closing side.
        """
        if field == "limit_price":
            return order.side
        if order.order_type == "stop":
            return order.side
        return "sell" if order.side == "buy" else "buy"

    def _round_prices_onto_ticks(self, order: Order) -> None:
        """Move every price on this order onto a valid exchange increment (M123).

        Done HERE, at the broker boundary, because a broker adapter
        rounds to 2dp here: fifteen call sites construct order prices and none
        of them should have to know what an exchange's price steps are. Mutated
        in place rather than copied so the object the OMS keeps is the one the
        broker holds - a stop the app records at 1.8734 while IBKR rests at
        1.875 is the M95 Stage A failure in miniature.

        Nothing rounded before the ASX move and nothing needed to: the US tick
        is a cent at every price a megacap trades at, so the prior adapter's 2dp
        and "on tick" were the same thing. On the ASX between $0.10 and $2.00
        the step is half a cent, and an ATR-derived stop lands off it.
        """
        for attr in ("limit_price", "stop_price", "take_profit_price"):
            price = getattr(order, attr)
            if price is None:
                continue
            rounded = round_to_tick(price, self.settings.market, self._price_side(order, attr))
            if rounded != price:
                logger.info(
                    "%s %s moved onto the %s tick: %s -> %s",
                    order.symbol,
                    attr,
                    self.settings.market,
                    price,
                    rounded,
                )
                setattr(order, attr, rounded)

    async def place_order(self, order: Order) -> Order:
        if order.order_type == "opening_auction_limit":
            raise ValueError("opening auction limit is not verified against the Gateway GTC preset")
        self._check_not_read_only()
        if order.side == "buy":
            reason = await self.pending_identity_reason(order.symbol)
            if reason:
                raise ValueError(reason)
        self._round_prices_onto_ticks(order)
        contract = to_ib_contract(order.symbol, self.settings.market)
        if self._pending_legs is not None and order.side == "buy":
            qualified = await self._qualified_contract(order.symbol)
            if qualified is None or not int(getattr(qualified, "conId", 0) or 0):
                raise ValueError(
                    f"cannot establish conId for {order.symbol} before order placement"
                )
            contract = qualified  # type: ignore[assignment]
        elif self._pending_legs is not None:
            # A sell never waits for qualification: use the already-known
            # contract, or the local positions cache, without a Gateway call.
            cached = self._qualified_contracts.get(order.symbol)
            if cached is not None:
                contract = cached  # type: ignore[assignment]
            else:
                for position in self.ib_client.positions():
                    held = position.contract
                    if (
                        str(getattr(position, "account", "")) == self.settings.ibkr_account_id
                        and from_ibkr(held.symbol, self.settings.market) == order.symbol
                        and str(getattr(held, "secType", "")) == "STK"
                        and str(getattr(held, "currency", "")) == "AUD"
                        and "ASX"
                        in {
                            str(getattr(held, "exchange", "")),
                            str(getattr(held, "primaryExchange", "")),
                        }
                        and int(getattr(held, "conId", 0) or 0) > 0
                    ):
                        contract = held
                        break
        self._require_open_order_sync()
        if order.is_bracket:
            return await self._place_bracket(order, contract)
        if order.order_type == "stop" and order.take_profit_price is not None:
            return await self._place_oca(order, contract)
        ib_order = to_ib_order(order)
        ref = self._begin_leg(order, ib_order, "primary", contract)
        trade = self.ib_client.placeOrder(contract, ib_order)
        self._observe_leg(ref, ib_order, trade)
        app_order_id = order.order_id
        self._orders[app_order_id] = order
        self._ib_orders[app_order_id] = ib_order
        if order.side == "buy":
            await self._await_perm_id(trade, order.order_id)
            self._observe_leg(ref, ib_order, trade)
        result = from_ib_trade(trade, order)
        # `from_ib_trade` may have overwritten `order.order_id` with IBKR's
        # permId (see its docstring - the Task 3 identity bridge). Both
        # `_orders` and `_ib_orders` above were keyed under the id that
        # existed BEFORE that overwrite, so a caller holding the RETURNED
        # order - the only id it has after transmit - would get a KeyError
        # from `modify_order`/`cancel_order`, and a protective stop would
        # become uncancellable. Registered under the new id too, rather than
        # moved: OMS's own bookkeeping (`_sign_off_locked`) keeps the
        # ORIGINAL id as its dict key for the order's whole lifetime and
        # calls `broker.cancel_order`/`modify_order` back with that id, so
        # both identifiers have to keep resolving.
        if result.order_id != app_order_id:
            self._orders[result.order_id] = result
            self._ib_orders[result.order_id] = ib_order
        return result

    async def _adopt_from_broker(self, order_id: str) -> Order | None:
        """Learn an order the broker knows and this process does not (M99).

        Two ways an id can be real and unregistered, and the second is why this
        resolves against the broker rather than tightening placement.

        **The permId arrives late.** Real IBKR returns `permId=0` from
        `placeOrder` - TWS has not acknowledged - so `from_ib_trade` leaves the
        app's own id in place (correctly) and `place_order`'s dual
        registration never fires. Moments later the broker reports the order
        under its permId, which is exactly what `resting_stop_orders` returns.
        M39 then re-prices a stop through a split using the id the scan gave
        it, and got a `KeyError`. Found by the Task 4 live check; every fake in
        the suite stamped permId synchronously, so the tests agreed with each
        other and with nothing real.

        **The app never placed it.** An adopted position's protective stop has
        no local handle at all, and was equally unreachable.

        Registers what it finds, so a second call does not re-scan.
        """
        trades = await self._all_open_orders()
        if trades is None:
            return None

        for trade in trades:
            ib_order = trade.order
            if order_id not in {str(ib_order.permId), str(ib_order.orderId)}:
                continue

            owner = int(getattr(ib_order, "clientId", 0) or 0)
            if owner != self.settings.ibkr_client_id:
                # Measured 19 August: a cancel from another clientId fails with
                # error 10147 while reqAllOpenOrders() STILL SHOWS the order
                # and the local object reports PendingCancel. Visible is not
                # cancellable. The attempt is still made - IBKR is the
                # authority on its own orders - but it does not go unremarked.
                logger.warning(
                    "IBKR order %s belongs to clientId %s, not this session's %s. A modify "
                    "or cancel from here fails with error 10147 while the order stays "
                    "visible in reqAllOpenOrders(). Attempting anyway.",
                    order_id,
                    owner,
                    self.settings.ibkr_client_id,
                )

            order_type = str(ib_order.orderType)
            adopted = Order(
                symbol=from_ibkr(trade.contract.symbol, self.settings.market),
                side="buy" if str(ib_order.action).upper() == "BUY" else "sell",
                quantity=float(ib_order.totalQuantity),
                order_id=order_id,
                status="transmitted",
                stop_price=float(ib_order.auxPrice) or None,
                order_type="stop" if order_type.startswith("STP") else "market",
            )
            app_order_id = next(
                (
                    key
                    for key, known in self._ib_orders.items()
                    if getattr(known, "orderId", None) == ib_order.orderId
                    and getattr(known, "clientId", None) == getattr(ib_order, "clientId", None)
                ),
                None,
            )
            self._register(adopted, ib_order, [ib_order])
            # Item 56 / Task 3: this IS the moment the permId-shaped id
            # resolves to an order the app already knows about - the whole
            # reason this method exists. Told to the OMS via the bus (the
            # adapter must not import it, see the module docstring's
            # KillSwitchEvent precedent) so `_is_foreign_unrecorded` learns
            # it too, and a slow TWS acknowledgement does not still get
            # absorbed as a foreign fill and double the book.
            if app_order_id is not None:
                await self.bus.publish(
                    BrokerOrderIdResolvedEvent(order_id=order_id, app_order_id=app_order_id)
                )
            return adopted
        return None

    async def _known_order(self, order_id: str) -> Order:
        """The app Order for an id, resolving it against the broker if this
        process does not already hold it. Raises rather than resolving to
        nothing - an id nobody has heard of is a caller bug, and answering
        quietly would leave the app believing it had cancelled something."""
        order = self._orders.get(order_id)
        if order is not None:
            return order
        adopted = await self._adopt_from_broker(order_id)
        if adopted is None:
            raise KeyError(order_id)
        return adopted

    async def modify_order(self, order_id: str, **changes: object) -> Order:
        self._check_not_read_only()
        order = await self._known_order(order_id)
        self._require_open_order_sync()
        # M123. The re-priced value has to be on a tick too. A split-adjusted
        # stop is the old level divided by the ratio, which lands off the grid
        # far more often than it lands on it - and a rejected adjustment leaves
        # the OLD stop resting at the broker while the app records the new one.
        for key in ("limit_price", "stop_price", "take_profit_price"):
            if key in changes and changes[key] is not None:
                changes[key] = round_to_tick(
                    float(changes[key]),  # type: ignore[arg-type]
                    self.settings.market,
                    self._price_side(order, key),
                )
        for key, value in changes.items():
            setattr(order, key, value)
        ib_order = self._ib_orders.get(order_id)
        if ib_order is None:
            return order

        # Re-priced fields have to reach the broker, not just our own object.
        # Only `limit_price` did, so M39 re-pricing a resting stop through a
        # corporate action was accepted, recorded here, and never sent -
        # leaving the app believing the stop had moved while the broker held
        # the old level. That is the MNST shape: an unadjusted stop through a
        # split (M95 Stage A).
        #
        # And it has to reach the RIGHT ORDER. A bracketed entry is three
        # orders; repricing the parent when the stop moved would edit the
        # entry and report success, which is the same failure wearing a
        # different hat (M95 Stage B).
        group = self._ib_groups.get(order_id, [ib_order])
        touched: list[object] = []

        if "limit_price" in changes:
            ib_order.lmtPrice = changes["limit_price"]  # type: ignore[attr-defined]
            touched.append(ib_order)
        if "stop_price" in changes:
            target = self._leg_of_type(group, "STP") or ib_order
            target.auxPrice = changes["stop_price"]  # type: ignore[attr-defined]
            touched.append(target)
        if "take_profit_price" in changes:
            target = self._leg_of_type(group, "LMT")
            if target is not None:
                target.lmtPrice = changes["take_profit_price"]  # type: ignore[attr-defined]
                touched.append(target)

        if touched:
            contract = to_ib_contract(order.symbol, self.settings.market)
            for leg in touched:
                self.ib_client.placeOrder(contract, leg)  # type: ignore[arg-type]
                expiry_store = self._gtc_expiry
                if (
                    expiry_store is not None
                    and str(getattr(leg, "orderType", "")).upper() in {"STP", "STP LMT"}
                    and str(getattr(leg, "tif", "")).upper() == "GTC"
                ):
                    expiry_store.mark_modification_submitted(
                        str(getattr(leg, "orderRef", "") or ""),
                        float(getattr(leg, "auxPrice", 0) or 0),
                        float(getattr(leg, "totalQuantity", 0) or 0),
                        datetime.now(ZoneInfo("Australia/Sydney")),
                    )
        return order

    @staticmethod
    def _leg_of_type(group: list[object], order_type: str) -> object | None:
        """The leg of a group that carries a given IBKR order type.

        Skips the entry: a bracketed LIMIT entry and its take-profit leg are
        both "LMT", and repricing the entry when the target moved would be the
        precise mistake this exists to avoid. Legs carry a parentId or an
        ocaGroup; an entry carries neither.
        """
        for leg in group:
            if getattr(leg, "orderType", None) != order_type:
                continue
            if getattr(leg, "parentId", 0) or getattr(leg, "ocaGroup", ""):
                return leg
        # No protective leg of that type - fall back to a lone order, which is
        # the standalone-stop case where the order IS the protection.
        for leg in group:
            if getattr(leg, "orderType", None) == order_type:
                return leg
        return None

    @staticmethod
    def _unbound_manual_orders(
        orders: list[RestingOrder], account: str
    ) -> tuple[RestingOrder, ...]:
        unbound = [
            order
            for order in orders
            if not order.broker_order_id and order.status not in TERMINAL_STATUSES
        ]
        ids = {order.perm_id for order in unbound}
        if (
            not account
            or len(ids) != len(unbound)
            or 0 in ids
            or any(
                order.account != account or order.owner_client_id != 0 or order.con_id <= 0
                for order in unbound
            )
        ):
            raise SelectedStopRefused(
                "The account-wide binding scope is not identifiable. "
                "IBKR documents binding for manual TWS orders only. "
                "https://www.interactivebrokers.com/docs/tws-api/doc/order-management/open-orders"
            )
        return tuple(sorted(unbound, key=lambda order: order.perm_id))

    async def preview_manual_binding(self) -> tuple[RestingOrder, ...]:
        if self.read_only:
            raise SelectedStopRefused("This connection does not permit order binding.")
        return self._unbound_manual_orders(await self.open_orders(), self.settings.ibkr_account_id)

    async def bind_manual_orders(
        self,
        approved: tuple[RestingOrder, ...],
        authorize: Callable[[], None],
    ) -> tuple[RestingOrder, ...]:
        """Bind precisely the displayed account-wide scope and send no cancellations."""
        if self.read_only or not approved:
            raise SelectedStopRefused(
                "A writable connection and a shown binding scope are required."
            )
        account = self.settings.ibkr_account_id
        if self.settings.ibkr_client_id == 0:
            return await self._bind_visible_manual_orders(account, approved, authorize)
        async with self._open_protective_owner(0, account) as route:
            return await route._bind_visible_manual_orders(account, approved, authorize)

    async def _bind_visible_manual_orders(
        self,
        account: str,
        approved: tuple[RestingOrder, ...],
        authorize: Callable[[], None],
    ) -> tuple[RestingOrder, ...]:
        if self.settings.ibkr_client_id != 0 or self.read_only:
            raise SelectedStopRefused("Manual orders must be bound through writable client 0.")
        self._require_managed_account()
        session = self.open_order_session()
        before = self._unbound_manual_orders(await self.open_orders(), account)
        if before != approved:
            raise SelectedStopRefused("The account-wide binding scope changed. Review it again.")
        request = getattr(self.ib_client, "reqOpenOrdersAsync", None)
        wrapper = getattr(self.ib_client, "wrapper", None)
        original = getattr(wrapper, "orderBound", None)
        if not callable(request) or not callable(original):
            raise SelectedStopRefused("This connection cannot prove IBKR order binding.")
        expected = {order.perm_id for order in before}
        mapped: dict[int, int] = {}

        def observe(perm_id: int, client_id: int, order_id: int) -> None:
            if client_id == 0:
                mapped[perm_id] = order_id
            original(perm_id, client_id, order_id)

        async with self._open_orders_gate():
            self._require_open_order_sync(session=session)
            self._require_managed_account()
            pending = getattr(self, "_open_orders_request", None)
            if pending is not None and not pending.done():
                raise SelectedStopRefused("An earlier open-order request is still pending.")
            setattr(wrapper, "orderBound", observe)  # noqa: B010 - Scoped wire callback.
            try:
                authorize()
                pending = asyncio.ensure_future(request())
                self._open_orders_request = pending
                await self._call(asyncio.shield(pending), "client-0 manual-order binding")
            finally:
                setattr(wrapper, "orderBound", original)  # noqa: B010 - Restore the wire callback.
        after = await self.open_orders()
        self._require_open_order_sync(session=session)
        bound = tuple(
            sorted(
                (order for order in after if order.perm_id in expected),
                key=lambda order: order.perm_id,
            )
        )
        if (
            set(mapped) != expected
            or len(bound) != len(before)
            or any(
                new.owner_client_id != 0
                or not mapped.get(old.perm_id)
                or new.broker_order_id != mapped[old.perm_id]
                or replace(
                    new,
                    order_id=old.order_id,
                    broker_order_id=0,
                    status=old.status,
                    why_held=old.why_held,
                )
                != old
                for old, new in zip(before, bound, strict=True)
            )
        ):
            raise RuntimeError("The broker did not verify the exact approved binding scope.")
        return bound

    @asynccontextmanager
    async def protective_cancel_session(
        self,
        selected: tuple[RestingOrder, ...],
    ) -> AsyncIterator[IBAdapter]:
        """Use the owning client on this Gateway, without binding unrelated orders."""
        owners = {order.owner_client_id for order in selected}
        if (
            self.read_only
            or not selected
            or len(owners) != 1
            or any(order.account != self.settings.ibkr_account_id for order in selected)
        ):
            raise SelectedStopRefused(
                "The selected orders need one writable owning client and account."
            )
        owner = next(iter(owners))
        if owner is None or owner < 0 or any(not order.broker_order_id for order in selected):
            raise SelectedStopRefused(
                "No individual cancellation is available here. An unbound manual order "
                "requires client-0 binding, which can change other orders."
            )
        if owner == self.settings.ibkr_client_id:
            yield self
            return
        async with self._open_protective_owner(owner, self.settings.ibkr_account_id) as route:
            yield route

    @asynccontextmanager
    async def _open_protective_owner(
        self, client_id: int, account: str
    ) -> AsyncIterator[IBAdapter]:
        if not account or not self.ib_client.isConnected():
            raise SelectedStopRefused(
                "The original Gateway session or configured account is unavailable."
            )
        self._require_open_order_sync()
        client = IB()
        try:
            # IB.connectAsync with ID 0 autobinds manual orders. Connect at the
            # transport layer, then use only account-wide reads and exact cancellations.
            client.wrapper.clientId = client_id
            try:
                connect = cast(
                    Callable[[str, int, int, int], Awaitable[None]], client.client.connectAsync
                )
                await connect(self.settings.ibkr_host, self.settings.ibkr_port, client_id, 4)
                if client.managedAccounts() != [account]:
                    raise ValueError("the owner session did not expose the same single account")
            except Exception as exc:
                raise SelectedStopRefused(
                    f"Owner client {client_id} is unavailable for individual cancellation: {exc}"
                ) from exc
            settings = self.settings.model_copy(update={"ibkr_client_id": client_id})
            route = IBAdapter(
                cast(IBClientProtocol, client),
                self.bus,
                settings=settings,
                live_trading_confirmed=self.settings.is_live,
            )
            route._protective_scoped_owner_check = client_id != 0
            yield route
        finally:
            client.disconnect()

    async def cancel_selected_stop(
        self, selected: RestingOrder, retained: RestingOrder, session: int
    ) -> None:
        await self.cancel_selected_orders((selected,), retained, session)

    async def cancel_selected_orders(
        self,
        selected: tuple[RestingOrder, ...],
        retained: RestingOrder,
        session: int,
    ) -> None:
        """Send each listed cancellation once and never use broker group expansion."""
        if self.read_only or not self.ib_client.isConnected():
            raise SelectedStopRefused("The broker connection cannot cancel orders.")
        try:
            self._require_open_order_sync(session=session)
        except ConnectionError as exc:
            raise SelectedStopRefused(str(exc)) from exc
        selected_ids = {order.perm_id for order in selected}
        if (
            not selected
            or len(selected_ids) != len(selected)
            or 0 in selected_ids
            or retained.perm_id in selected_ids
            or not retained.perm_id
            or not is_sell_stop(retained)
            or retained.account != self.settings.ibkr_account_id
            or not retained.con_id
            or not math.isfinite(retained.quantity)
            or retained.quantity <= 0
            or retained.stop_price is None
            or not math.isfinite(retained.stop_price)
            or retained.stop_price <= 0
            or any(
                not is_protective_leg(order)
                or not order.broker_order_id
                or order.account != retained.account
                or order.symbol != retained.symbol
                or order.con_id != retained.con_id
                or order.owner_client_id != self.settings.ibkr_client_id
                for order in selected
            )
        ):
            raise SelectedStopRefused(
                "The selected or retained orders lack a safe broker identity."
            )

        if getattr(self, "_protective_scoped_owner_check", False):
            own = getattr(self.ib_client, "reqOpenOrdersAsync", None)
            if not callable(own):
                raise SelectedStopRefused("The Gateway cannot prove original client ownership.")
            async with self._open_orders_gate():
                scoped = await self._call(own(), "owner client open orders")
            own_orders = [self._order_row(trade) for trade in scoped]
            if any(
                len(owned_matches := [row for row in own_orders if row.perm_id == order.perm_id])
                != 1
                or not same_working_order(owned_matches[0], order)
                for order in selected
            ):
                raise SelectedStopRefused(
                    "The owner connection did not confirm all selected orders."
                )
            await self.open_orders()
            holdings = [
                pos for pos in await self.execution_positions() if pos.symbol == retained.symbol
            ]
            if (
                len(holdings) != 1
                or not holdings[0].qat_holding
                or holdings[0].account != retained.account
                or holdings[0].con_id != retained.con_id
                or not math.isclose(
                    holdings[0].quantity, retained.quantity, rel_tol=0, abs_tol=1e-6
                )
            ):
                raise SelectedStopRefused(
                    "The owner connection could not recheck the holding at send."
                )

        read_trades = getattr(self.ib_client, "openTrades", None)
        if not callable(read_trades):
            raise SelectedStopRefused("The broker cannot recheck the live stop identities at send.")
        raw = list(read_trades())
        live = [self._order_row(trade) for trade in raw]
        targets = []
        matched_selected = []
        for expected in (*selected, retained):
            matches = [
                (order, trade)
                for order, trade in zip(live, raw, strict=True)
                if order.perm_id == expected.perm_id
            ]
            is_selected = expected.perm_id in selected_ids
            if len(matches) != 1 or not same_working_order(matches[0][0], expected):
                raise SelectedStopRefused(
                    "A selected order or the retained stop changed before cancellation."
                )
            if (
                expected.status not in {"Submitted", "PreSubmitted"}
                or expected.filled_quantity != 0
                or expected.quantity <= 0
                or not math.isfinite(expected.quantity)
                or (
                    expected.total_quantity > 0
                    and not math.isclose(
                        expected.quantity, expected.total_quantity, rel_tol=0, abs_tol=1e-6
                    )
                )
            ):
                raise SelectedStopRefused("A partially filled or non-working order cannot be used.")
            if is_selected:
                matched_selected.append(matches[0][0])
                targets.append(matches[0][1].order)
        validate_cancel_effects(live, tuple(matched_selected), retained, retained.quantity)
        try:
            self._require_open_order_sync(session=session)
        except ConnectionError as exc:
            raise SelectedStopRefused(str(exc)) from exc
        selected_by_id = {order.perm_id: order for order in selected}
        for index, (expected, leg) in enumerate(zip(selected, targets, strict=True)):
            self._require_open_order_sync(session=session)
            if index:
                try:
                    latest = [self._order_row(trade) for trade in read_trades()]
                    latest_matches = [
                        order for order in latest if order.perm_id == expected.perm_id
                    ]
                    retained_matches = [
                        order for order in latest if order.perm_id == retained.perm_id
                    ]
                    if (
                        len(latest_matches) != 1
                        or not same_working_order(latest_matches[0], expected)
                        or len(retained_matches) != 1
                        or not same_working_order(retained_matches[0], retained)
                    ):
                        raise RuntimeError(
                            "An order changed after an earlier cancellation was sent."
                        )
                    latest_selected = tuple(
                        order for order in latest if order.perm_id in selected_by_id
                    )
                    if len({order.perm_id for order in latest_selected}) != len(latest_selected):
                        raise SelectedStopRefused("The latest book contains a duplicate selection.")
                    for order in latest_selected:
                        original = selected_by_id[order.perm_id]
                        if (
                            order.account != original.account
                            or order.con_id != original.con_id
                            or order.owner_client_id != original.owner_client_id
                            or order.broker_order_id != original.broker_order_id
                            or order.order_ref != original.order_ref
                        ):
                            raise SelectedStopRefused(
                                "A selected order has changed broker identity."
                            )
                    validate_cancel_effects(
                        latest, latest_selected, retained_matches[0], retained.quantity
                    )
                except SelectedStopRefused as exc:
                    raise RuntimeError(
                        "The order book changed after an earlier cancellation was sent."
                    ) from exc
            self.ib_client.cancelOrder(leg)

    def set_cancel_halt_guard(self, guard: Callable[[], bool]) -> None:
        self._cancel_halt_guard = guard

    def _require_cancel_allowed(self, order_id: str, sent_leg_ids: list[str]) -> None:
        guard = getattr(self, "_cancel_halt_guard", None)
        if guard is not None and guard():
            raise CancelRefusedWhileHaltedError(order_id, tuple(sent_leg_ids))

    async def cancel_order(self, order_id: str) -> Order:
        """Cancel the order, and everything attached to it, VERIFIED.

        IBKR cascades a parent cancel to its children, and "cascades" is not a
        guarantee this project accepts on trust: on 19 August a cancel
        reported `PendingCancel` while being rejected outright (error 10147 -
        an order belongs to the clientId that placed it, and another client
        cannot cancel it). An orphaned stop resting against a position that no
        longer exists is worth one extra read.
        """
        self._check_not_read_only()
        session = self.open_order_session()
        order = await self._known_order(order_id)
        self._require_open_order_sync(session=session)
        ib_order = self._ib_orders.get(order_id)
        group = self._ib_groups.get(order_id) or ([ib_order] if ib_order is not None else [])
        if not group:
            # ⚠️ FALL BACK TO THE LIVE CLIENT before giving up. `open_orders()`
            # calls reqAllOpenOrdersAsync, which populates the client's open
            # trades with orders this session never placed - exactly the
            # previous-session legs this path exists for.
            group = self._resolve_from_open_trades(order_id)
        if not group:
            raise CancelNotResolvedError(
                f"cancel_order({order_id!r}) resolved no live broker order. This "
                f"session did not place it and the client does not report it, so "
                f"nothing was cancelled - reporting success here is what would put "
                f"the account short."
            )

        sent_leg_ids: list[str] = []
        for leg in group:
            self._require_cancel_allowed(order_id, sent_leg_ids)
            self.ib_client.cancelOrder(leg)  # type: ignore[arg-type]
            sent_leg_ids.append(str(getattr(leg, "orderId", "?")))

        # Then confirm, where the client can tell us. `openTrades` is optional
        # on IBClientProtocol, so this degrades to the unverified path rather
        # than failing on a client that does not serve it.
        open_trades = getattr(self.ib_client, "openTrades", None)
        if callable(open_trades):
            for trade in await self._legs_still_working(group, open_trades):
                logger.warning(
                    "IBKR leg %s is STILL WORKING after the group cancel (status %s) - "
                    "cancelling it individually",
                    getattr(trade.order, "orderId", "?"),
                    getattr(getattr(trade, "orderStatus", None), "status", "?"),
                )
                self._require_open_order_sync(session=session)
                self._require_cancel_allowed(order_id, sent_leg_ids)
                self.ib_client.cancelOrder(trade.order)
                sent_leg_ids.append(str(getattr(trade.order, "orderId", "?")))

        # ⚠️ OPTIMISTIC - no broker confirmation yet, only that `cancelOrder`
        # was issued. See `_TERMINAL_ORDER_STATUSES`, which deliberately does
        # NOT treat this write as done, for exactly that reason.
        order.status = "cancelled"
        return order

    async def _legs_still_working(self, group: list[object], open_trades: Any) -> list[Any]:
        """Legs of `group` that IBKR is still working, after a bounded re-read.

        ⚠️ ASKING THIS IMMEDIATELY AFTER `cancelOrder` HALTED THE ACCOUNT TWICE
        on 9 September. The old check matched on IDENTITY alone - is this trade
        one of the legs we just cancelled - and read once, the instant the
        cancels went out. A cancel IBKR is honouring sits in `PendingCancel`
        and stays VISIBLE in `openTrades()`, so every leg looked like a
        survivor, each got a redundant second cancel, and IBKR answered 10148
        ("cannot be cancelled, state: PendingCancel"). 10148 is not enumerated
        in `ib_errors`, so the kill switch halted - correctly, on a rejection
        this code manufactured. IAG.AX then sat 6,699 shares unprotected,
        because the re-arm rail's replacement stop needs the sign-off the halt
        was blocking.

        Two things fix it, and the handoff prescribed both before the incident:
        *"a bounded re-read (~3 polls over 2s) before declaring survivors - NOT
        a looser predicate."*

        * **Status, not just identity.** `WORKING_STATUSES` is this project's
          CAPTURE vocabulary - "what must I cancel" - and that is exactly the
          question here. A leg in `PendingCancel` has a cancel in flight; one in
          `Cancelled` is done. Neither needs another.
        * **Re-read, because one read is a race.** A status filter alone still
          reads before the broker has moved the leg, and would send the
          redundant cancel anyway on a slower round trip.

        ⚠️ THIS DOES NOT LOOSEN THE SELL-SIDE RULE, and the distinction is the
        whole reason `resting_orders` keeps two vocabularies. VERIFICATION -
        "is it definitely gone, may I sell into this?" - stays fail-closed on
        `not in TERMINAL_STATUSES`, with `PendingCancel` deliberately in
        neither set, and lives in `OMS._release_protective_legs`, which does its
        own re-read. This method answers a third question - "is a second cancel
        worth sending?" - where a false negative costs nothing and a false
        positive halts the account.
        """
        ours = {id(leg) for leg in group}
        survivors: list[Any] = []
        for attempt in range(_CANCEL_CONFIRM_POLLS):
            survivors = [
                trade
                for trade in open_trades()
                if (
                    any(getattr(trade, "order", None) is leg for leg in group)
                    or id(getattr(trade, "order", None)) in ours
                )
                and getattr(getattr(trade, "orderStatus", None), "status", "") in WORKING_STATUSES
            ]
            if not survivors:
                return []
            if attempt + 1 < _CANCEL_CONFIRM_POLLS:
                await asyncio.sleep(_CANCEL_CONFIRM_INTERVAL_SECONDS)
        # Bounded on purpose: a leg that has not moved after the last poll is a
        # genuine survivor and must be cancelled again. Waiting indefinitely for
        # a status that is not coming would leave a real orphan resting.
        return survivors

    def _resolve_from_open_trades(self, order_id: str) -> list[object]:
        """Live orders matching `order_id`, matched on permId.

        `RestingOrder.order_id` carries the broker's permId, which is what
        survives a restart - `orderId` is per-session and does not.
        """
        open_trades = getattr(self.ib_client, "openTrades", None)
        if not callable(open_trades):
            return []
        found: list[object] = []
        for trade in open_trades():
            order = getattr(trade, "order", None)
            if order is None:
                continue
            if str(getattr(order, "permId", "")) == str(order_id):
                found.append(order)
        return found

    def _order_for_req_id(self, req_id: int) -> str | None:
        """The app's order id for an IBKR reqId, or None if it is not ours.

        ⚠️ THIS IS THE GATE THAT MAKES FAIL-CLOSED SAFE. `errorEvent` carries
        connection and market-data notices as well as order errors, so an
        error that matches no order of ours must never be classified as one -
        see `ib_errors.classify`, whose `is_order_scoped` this feeds.

        Matched on `orderId`, not `permId`: real `IB.placeOrder` assigns
        `orderId` synchronously, before the request even reaches the socket
        (`ib_async`'s `ib.py`), which is the only id that can possibly be
        attached to a rejection arriving this early. `permId` (M99) is not
        stamped until TWS acknowledges, moments later.

        Bracket legs are searched too: a rejection can name a child's
        orderId, and the group is the same order as far as this app is
        concerned.

        ⚠️ ONLY A "filled" ORDER IS DONE HERE (Task 5 review, round 2) - not
        ib_async's own broader `isDone()` (which also covers Cancelled/
        Inactive), and not the three-status set this used to share with
        oms.py's `cancel_order` guard. Both would be WRONG for this gate
        specifically, because "cancelled" and "rejected" on `self._orders`
        can each be a LOCAL, OPTIMISTIC write THIS adapter made before any
        broker confirmation - `cancel_order` sets "cancelled" the moment
        `cancelOrder` is issued, and `_on_ib_error` sets "rejected" for a
        REJECT or HALT action, the latter precisely when the code is not
        understood yet. Excluding either from order-scoping would let it
        suppress the very next real error about the SAME order: a
        "cancelled" write followed by error 10147 (cancel actually refused,
        19 August) or any other unrecognised code must still resolve to
        order-scoped and HALT, not silently vanish into `None` -> IGNORE ->
        DEBUG. "filled" is different in kind - `from_ib_trade` only ever
        writes it from `trade.orderStatus`, the broker's own report - so a
        filled order really is done, and a late 202 against it (an OCA
        sibling IBKR cancels when its twin fills) must not resurrect it as
        order-scoped, overwrite the fill, or halt trading over history.

        Nothing ever removes an entry from `_orders`/`_ib_orders`/
        `_ib_groups` - they have to stay matchable for as long as a genuine
        late rejection could still arrive - which means a filled order's
        orderId stays matchable FOREVER too, and this gate is what stops a
        late notice against it from doing anything.
        """
        app_id = self._match_req_id(req_id)
        if app_id is None:
            return None
        order = self._orders.get(app_id)
        if order is not None and order.status in _TERMINAL_ORDER_STATUSES:
            return None
        return app_id

    def _match_req_id(self, req_id: int) -> str | None:
        """The raw orderId match, before `_order_for_req_id` filters it by
        whether the matched order is still open."""
        for app_id, ib_order in self._ib_orders.items():
            if getattr(ib_order, "orderId", None) == req_id:
                return app_id
        for app_id, group in self._ib_groups.items():
            if any(getattr(leg, "orderId", None) == req_id for leg in group):
                return app_id
        return None

    def set_commission_listener(self, listener: Callable[[BrokerCommission], None]) -> None:
        """Where each completed order's commission is handed (M175)."""
        self._commission_listener = listener

    def _on_ib_commission(self, trade: object, fill: object, report: object) -> None:
        """ib_async's `commissionReportEvent`. Never raises - like
        `_on_ib_error`, it runs inside the library's own dispatch, where an
        exception would vanish. A check that fails costs a check, not an order.
        """
        try:
            self._tally_commission(trade, fill, report)
        except Exception:  # noqa: BLE001 - see docstring
            logger.exception(
                "Could not tally an IBKR commission report - that order's commission "
                "goes unchecked"
            )

    def _tally_commission(self, trade: object, fill: object, report: object) -> None:
        execution = getattr(fill, "execution", None)
        contract = getattr(fill, "contract", None)
        if execution is None or contract is None:
            return
        side = _COMMISSION_SIDES.get(str(getattr(execution, "side", "")).upper())
        order_id = str(getattr(execution, "permId", 0) or "")
        exec_id = str(getattr(execution, "execId", "") or "")
        if side is None or not order_id or not exec_id:
            return
        if order_id in self._commission_settled:
            return
        tally = self._commission_tallies.get(order_id)
        if tally is None:
            total = _order_total_quantity(trade)
            if total is None:
                if order_id not in self._commission_unknown_total:
                    self._commission_unknown_total.add(order_id)
                    logger.info(
                        "IBKR order %s reported no total quantity, so the commission check "
                        "cannot tell when it is complete - skipped, not guessed",
                        order_id,
                    )
                return
            tally = _CommissionTally(
                symbol=from_ibkr(str(getattr(contract, "symbol", "")), self.settings.market),
                side=side,
                total_quantity=total,
            )
            self._commission_tallies[order_id] = tally
        if exec_id in tally.exec_ids:
            return
        tally.exec_ids.add(exec_id)
        shares = float(getattr(execution, "shares", 0.0) or 0.0)
        tally.shares += shares
        tally.notional += shares * float(getattr(execution, "price", 0.0) or 0.0)
        commission = float(getattr(report, "commission", math.nan))
        if math.isfinite(commission) and 0.0 <= commission < _UNUSABLE_COMMISSION:
            tally.commission += commission
        else:
            tally.usable = False
        tally.currency = str(getattr(report, "currency", "") or tally.currency)
        if tally.shares + 1e-9 < tally.total_quantity:
            return
        del self._commission_tallies[order_id]
        self._commission_settled.add(order_id)
        if not tally.usable:
            logger.info(
                "IBKR sent no usable commission for part of order %s (%s) - its commission "
                "check is skipped",
                order_id,
                tally.symbol,
            )
            return
        if self._commission_listener is not None:
            self._commission_listener(
                BrokerCommission(
                    order_id=order_id,
                    symbol=tally.symbol,
                    side=tally.side,
                    quantity=tally.shares,
                    notional=tally.notional,
                    commission=tally.commission,
                    currency=tally.currency,
                )
            )

    def _on_ib_error(
        self,
        req_id: object,
        error_code: object,
        error_string: object,
        contract: object = None,
    ) -> None:
        """React to an error IBKR reported over `errorEvent`.

        Never raises. ib_async/eventkit calls this synchronously from its own
        callback dispatch (see the `connect` subscription), not from a task
        this application scheduled - an exception escaping here surfaces
        inside the library's own loop rather than anywhere this app could
        observe it, exactly what swallowed Error 383 on 3 September.

        Marks the order rejected for BOTH `ErrorAction.REJECT` and
        `ErrorAction.HALT` - a halting error is still, first, a rejection;
        the order will not fill either way. Only whether trading continues
        differs.

        ⚠️ `ErrorAction.WARN` changes NOTHING about the order, and returns
        before either the status write or the HALT check (Task 5 review,
        round 2). These are the codes `ib_errors.BENIGN_ORDER_WARN_CODES`
        documents as ones ib_async's own wrapper.py keeps the trade LIVE
        for - writing "rejected" onto an order that can still fill is the
        exact defect this branch exists to avoid.

        Publishes `OrderRejectedEvent` for both REJECT and HALT (never WARN,
        which returns above before reaching here) so the OMS can reverse the
        optimistic booking sign-off made - see that event's own docstring for
        why it carries BOTH the booked and the executed quantity rather than
        just telling the OMS "this order is done". WARN must never feed it:
        reversing the booking of an order that is still live would be wrong
        in the other direction.
        """
        # Narrowed with isinstance rather than coerced with int(). The
        # parameters are typed `object` because eventkit hands this whatever
        # the library passes and a malformed call must not raise into its
        # dispatch - but `int(...)` on an `object` does not type-check, and
        # silencing that with a `type: ignore` would hide a real conversion
        # failure behind a comment naming the wrong error code. `bool` is an
        # `int` subclass and is excluded: a True reqId is not order 1.
        if (
            not isinstance(error_code, int)
            or not isinstance(req_id, int)
            or isinstance(error_code, bool)
            or isinstance(req_id, bool)
        ):
            logger.debug("IBKR error with unusable ids: %r %r", req_id, error_code)
            return
        code = error_code
        rid = req_id

        try:
            app_id = self._order_for_req_id(rid)
            action = classify(code, is_order_scoped=app_id is not None)
            if action is ErrorAction.IGNORE:
                logger.debug(
                    "IBKR error %s (reqId %s) matches no order: %s", code, rid, error_string
                )
                return

            if action is ErrorAction.WARN:
                # ⚠️ STILL LIVE (Task 5 review, round 2). No status write, no
                # publish, no halt - see `ib_errors.BENIGN_ORDER_WARN_CODES`
                # and this method's own docstring for why.
                logger.warning(
                    "IBKR warning for order %s (reqId %s), code %s: %s. The order "
                    "remains live at the broker; nothing changed.",
                    app_id,
                    rid,
                    code,
                    error_string,
                )
                return

            order = self._orders.get(app_id or "")
            if order is not None:
                order.status = "rejected"
            logger.error(
                "IBKR REJECTED order %s (reqId %s), code %s: %s. The order is marked "
                "rejected and will not be retried.",
                app_id,
                rid,
                code,
                error_string,
            )
            # ⚠️ REJECT and HALT both reach here - only WARN returned above.
            # Published only when `order` resolved (the same guard the status
            # write above uses): without it there is no symbol and no
            # quantity to reverse anything against. See OrderRejectedEvent's
            # own docstring for why both booked_quantity and
            # order.filled_quantity are carried rather than just "reversed".
            # ⚠️ NEVER FOR A PROTECTIVE STOP. Sign-off deliberately does not
            # book one - `_record_fill` returns before the booking for
            # `is_protective_stop` (M31d), because a resting stop does not fill
            # and does not change the position. So there is nothing to give
            # back, and a stop's `quantity` is the size of the position it
            # GUARDS: reversing against it would zero out a real holding in the
            # ledger and hand reconciliation a discrepancy that never happened.
            #
            # Reachable, not theoretical: error 354 refuses any order placed
            # without market data, and a stop re-arm is an order.
            if order is not None and not order.is_protective_stop:
                asyncio.ensure_future(
                    self.bus.publish(
                        OrderRejectedEvent(
                            order_id=order.order_id,
                            symbol=order.symbol,
                            side=order.side,
                            booked_quantity=order.quantity,
                            executed_quantity=order.filled_quantity,
                            reason=f"IBKR error {code}: {error_string}",
                        )
                    )
                )
            if code == 383:
                self._audit_size_limit(str(error_string))
            if action is ErrorAction.HALT:
                # ⚠️ Unrecognised, so it halts. Adding a code to
                # BENIGN_ORDER_WARN_CODES or BENIGN_ORDER_REJECT_CODES is the
                # deliberate way to stop this.
                asyncio.ensure_future(
                    self.bus.publish(
                        KillSwitchEvent(
                            reason=(
                                f"IBKR rejected an order with unrecognised code {code}: "
                                f"{error_string}"
                            ),
                            triggered_by="ib-adapter",
                        )
                    )
                )
        except Exception:  # noqa: BLE001 - must not raise into ib_async's loop
            logger.exception("Failed to handle IBKR error %r", error_code)

    async def balances(self) -> AccountBalances:
        """Derived from the account summary: the IB translation layer does not
        map margin or day-trade fields, so those stay None rather than being
        guessed at from the three figures that are mapped."""
        return balances_from_summary(await self.account())

    async def _await_perm_id(self, trade: object, app_order_id: str) -> None:
        """Give TWS its moment to acknowledge, so we learn our own order's id.

        `IB.placeOrder` returns a LIVE `Trade` before TWS has acknowledged it,
        so `permId` is 0 at that instant and `from_ib_trade` correctly declines
        to write a junk id. Nothing then ever revisited it: `_broker_order_ids`
        held the app's UUID, the execution arrived keyed on the permId, and
        `_is_foreign_unrecorded` absorbed the app's own entry as foreign. On
        26 August that doubled the book on two symbols and halted the session.

        The order is ALREADY LIVE at the broker when this runs - this waits to
        learn its name, not to send it. `_adopt_from_broker`'s docstring
        records that the permId arrives "moments later", which is what makes a
        short wait the whole fix rather than a new identity scheme.
        """
        deadline = self.settings.ibkr_permid_wait_seconds
        if deadline <= 0:
            return
        loop = asyncio.get_running_loop()
        started = loop.time()
        while loop.time() - started < deadline:
            order_obj = getattr(trade, "order", None)
            status = getattr(trade, "orderStatus", None)
            if getattr(order_obj, "permId", 0) or getattr(status, "permId", 0):
                return
            # Yields to the event loop so ib_async can process the ack.
            await asyncio.sleep(0.05)
        logger.warning(
            "IBKR did not report a permId for order %s within %.1fs; its durable "
            "orderRef remains pending. No second transmission is permitted.",
            app_order_id,
            deadline,
        )

    async def _call(self, coro: Awaitable[_T], what: str) -> _T:
        """Every IBKR request, under a deadline (item 34, root cause).

        The adapter previously had eight awaits on the client and no timeout on
        any of them. `reqExecutionsAsync` resolves only when IBKR sends
        `execDetailsEnd`, and if that message is lost - a known failure after a
        reconnect - the future never completes. On 25 August that wedged the
        reconciliation poll for 6h50m across nine new positions, and said
        nothing, because a hung await raises nothing.

        RAISES rather than returning a default, deliberately. A timeout means
        "we could not look", and every caller here has a consumer that reads an
        empty result as "there is nothing there" - which would turn a dead
        broker connection into a fabricated all-clear. Losing one poll loudly
        is recoverable; losing every future poll silently is what happened.
        """
        timeout = self.settings.ibkr_call_timeout_seconds
        try:
            return await asyncio.wait_for(coro, timeout=timeout)
        except TimeoutError:
            logger.error(
                "IBKR did not answer %s within %.0fs. The call is abandoned so the caller "
                "can fail and retry rather than hang forever (item 34).",
                what,
                timeout,
            )
            raise

    def _open_orders_gate(self) -> asyncio.Lock:
        """Serialises every `reqAllOpenOrders` (item 34, ROOT CAUSE).

        `reqAllOpenOrdersAsync` registers its future under the LITERAL key
        `"openOrders"`, and `Wrapper.startReq` OVERWRITES that key without
        resolving or cancelling what was there. `openOrderEnd` then resolves
        whichever future survived, so of N concurrent readers exactly one is
        answered and the rest await a future nobody will ever complete.

        Two independent tasks in this application reach it, and their intervals
        are BOTH 300.0 - `reconciliation_poll_seconds` and
        `protection_sweep_seconds` - with the engines started in the same
        second. So the timers are phase-locked and collide on EVERY tick, which
        is why the startup scan always succeeded (the orchestrator awaits each
        `start()` in turn, so nothing overlaps) and every poll after it did not.

        Built lazily, not in `__init__`, because an `asyncio.Lock` wants the
        running loop and much of the suite constructs adapters through
        `__new__`. The check-and-set has no `await` between its halves, so on a
        single event loop it cannot interleave.
        """
        gate = getattr(self, "_all_open_orders_lock", None)
        if gate is None:
            gate = asyncio.Lock()
            self._all_open_orders_lock = gate
        return gate

    async def _all_open_orders(self) -> list[Any] | None:
        """Every order working at the broker, or None if the client cannot ask.

        ⚠️ The lock is taken BEFORE `request()` is called, and that ordering is
        the whole fix. `reqAllOpenOrdersAsync` is a plain `def` that returns a
        future, so it registers itself the moment it is CALLED - not when it is
        awaited. Wrapping only the await (inside `_call`) would let both
        callers clobber the key first and serialise nothing.

        The deadline bounds each reader. If it expires, the request keeps
        ownership of the shared open-orders response until its End arrives.
        Otherwise that late End could falsely complete a new request as empty.
        """
        self._require_open_order_sync()
        request = getattr(self.ib_client, "reqAllOpenOrdersAsync", None)
        if not callable(request):
            return None
        async with self._open_orders_gate():
            self._require_open_order_sync()
            pending = getattr(self, "_open_orders_request", None)
            if pending is not None and not pending.done():
                raise RuntimeError("An earlier IBKR open-order request is still pending")
            if pending is not None and not pending.cancelled():
                pending.exception()
            self._open_orders_request = asyncio.ensure_future(request())
            orders: list[Any] = await self._call(
                asyncio.shield(self._open_orders_request), "reqAllOpenOrders"
            )
            self._require_open_order_sync()
            return orders

    async def positions(self) -> list[Position]:
        """Held positions, carrying the broker's mark (item 45).

        `IB.positions()` returns `Position(account, contract, position,
        avgCost)` and no price. `IB.portfolio()` returns `PortfolioItem` with
        `marketPrice`, is already populated by the `updatePortfolio` events the
        Gateway pushes, and costs no extra request. Before this, every row of
        the Positions panel showed a blank Last, P&L and To stop, and every one
        read `(escape unknown)` - because the minimum-hold loss escape had no
        price to measure a loss against. That is a rail, not a display.

        **`positions()` stays the source of truth for QUANTITY.**
        `check_reconciliation` builds its kill-switch input from this set, so
        the portfolio is used ONLY to enrich the price. A portfolio item that
        disagreed about size must not silently redefine the book.
        """
        return await self._position_rows(self.ib_client.positions())

    async def execution_positions(self) -> list[Position]:
        """Request a completed position snapshot before rebasing executions."""
        self._require_open_order_sync()
        session = self.open_order_session()
        request = getattr(self.ib_client, "reqPositionsAsync", None)
        if not callable(request):
            raise RuntimeError("IBKR position snapshots are unavailable")
        # ib_async keys this stream by a single shared request name. In
        # particular, never let a late positionEnd complete a replacement.
        pending = self._execution_position_request
        if pending is not None and not pending.done():
            raise RuntimeError("An earlier IBKR position snapshot is still pending")
        if pending is not None and not pending.cancelled():
            pending.exception()
        self._execution_position_request = asyncio.ensure_future(request())
        rows = await self._call(
            asyncio.shield(self._execution_position_request), "execution positions"
        )
        holdings = await self._position_rows(rows)
        self._require_open_order_sync(session=session)
        return holdings

    async def _position_rows(self, positions: list[IBPosition]) -> list[Position]:
        marks = self._portfolio_marks()
        unique: dict[tuple[str, int, str], IBPosition] = {}
        for pos in positions:
            key = self._position_key(pos)
            prior = unique.get(key)
            if prior is not None:
                if (prior.position, prior.avgCost) != (pos.position, pos.avgCost):
                    raise ValueError(f"conflicting IBKR position callbacks for {key}")
                continue
            unique[key] = pos
        holdings: list[Position] = []
        account = str(getattr(self.settings, "ibkr_account_id", "") or "")
        for key, pos in unique.items():
            contract = pos.contract
            asx_stock = (
                self.settings.market == "ASX"
                and account.startswith("DU")
                and str(getattr(pos, "account", "")) == account
                and str(getattr(contract, "secType", "")) == "STK"
                and str(getattr(contract, "currency", "")) == "AUD"
                and "ASX"
                in {
                    str(getattr(contract, "exchange", "")),
                    str(getattr(contract, "primaryExchange", "")),
                }
                and int(getattr(contract, "conId", 0) or 0) > 0
            )
            qualified = (
                await self._qualified_contract(from_ibkr(contract.symbol, self.settings.market))
                if asx_stock
                else None
            )
            managed = bool(
                qualified is not None
                and int(getattr(qualified, "conId", 0) or 0) == int(contract.conId)
            )
            mark = marks.get(key)
            holdings.append(
                from_ib_position(
                    pos,
                    self.settings.market,
                    mark[0] if mark is not None else None,
                    qat_holding=managed,
                    mark_observed_at=mark[1] if mark is not None else None,
                )
            )
        return holdings

    @staticmethod
    def _position_key(position: Any) -> tuple[str, int, str]:
        contract = position.contract
        account = str(getattr(position, "account", "") or "")
        con_id = int(getattr(contract, "conId", 0) or 0)
        # A missing conId cannot establish identity. The symbol fallback only
        # keeps legacy adapter doubles distinct; such holdings are foreign.
        return account, con_id, "" if con_id > 0 else str(contract.symbol)

    def _portfolio_marks(self) -> dict[tuple[str, int, str], tuple[float, datetime]]:
        """Broker marks keyed by account/conId, with conservative observation age.

        `IB.portfolio()` is a cache with no source event timestamp. Re-reading
        the same cached price cannot make it fresh; retain the first observed
        time until the value changes. This can overstate staleness when a new
        event repeats the same price, which is safer than inventing recency.

        A mark of zero or less is dropped: IBKR reports 0.0 for an instrument
        it has no data on, and a position marked at zero measures as a total
        loss.
        """
        portfolio = getattr(self.ib_client, "portfolio", None)
        if not callable(portfolio):
            return {}
        marks: dict[tuple[str, int, str], tuple[float, datetime]] = {}
        prior_marks = getattr(self, "_mark_cache", {})
        for item in portfolio():
            price = float(getattr(item, "marketPrice", 0.0) or 0.0)
            if math.isfinite(price) and price > 0:
                key = self._position_key(item)
                previous = prior_marks.get(key)
                stamp = (
                    previous[1]
                    if previous is not None and previous[0] == price
                    else datetime.now(UTC)
                )
                marks[key] = (price, stamp)
        self._mark_cache = marks
        return marks

    async def account(self) -> AccountSummary:
        """The account summary, asked through the form that works in a loop.

        `IB.accountSummary()` is a SYNC wrapper around `util.run`, which calls
        `loop.run_until_complete` - and this application runs inside an asyncio
        loop already, so it raises "This event loop is already running". That
        made `account()` and `balances()` unusable in the running app while
        passing every test, because the fakes implement `accountSummary` as a
        plain method returning a list (M102).

        Found the first time the APP ran on IBKR rather than a script. The same
        trap as M99's synchronous permId: a fake wrong in exactly the direction
        production is.
        """
        summary = getattr(self.ib_client, "accountSummaryAsync", None)
        if callable(summary):
            return from_ib_account_values(await summary())
        return from_ib_account_values(self.ib_client.accountSummary())
