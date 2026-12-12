"""Broker-agnostic interface. IBAdapter (M7) and MockBroker both implement this."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol

from qat.domain.corporate_actions.announcements import Announcement

OrderStatus = Literal["new", "pending_signoff", "transmitted", "filled", "cancelled", "rejected"]


@dataclass(slots=True)
class Order:
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float
    order_id: str
    status: OrderStatus = "new"
    limit_price: float | None = None
    filled_price: float | None = None
    # The amount that actually EXECUTED, as distinct from `quantity`, which is
    # what was ORDERED (3 September 2026).
    #
    # ⚠️ `None` means "this adapter does not report executed quantity", which is
    # a DIFFERENT CLAIM from zero. Read as the order's size it re-creates the
    # defect this field exists to fix - on 3 September TWS staged a 790-share
    # order on a precautionary limit and the app booked all 790 against a broker
    # holding none. Read as 0 it under-books a real fill.
    filled_quantity: float | None = None
    # The price this order was sized against at submission. Kept so the
    # sign-off cash check has a known cost even when the broker cannot supply a
    # live quote - without it, an adapter that does not serve market data
    # leaves the check with no price at all.
    reference_price: float | None = None
    # Which strategy produced this order, when one did. Carried so the
    # autonomy gate can be granted per-strategy rather than all-or-nothing, and
    # so the decision journal can attribute an outcome to the strategy that
    # caused it. None for manual and exit orders, which belong to no strategy.
    strategy: str | None = None
    # Protective exits attached to the entry, submitted to the broker as one
    # bracket (M14). These live AT THE BROKER, which is the entire point: a
    # stop held only in this process disappears the moment the process does,
    # leaving the position naked. An unattended system that can die overnight
    # needs its protection to outlive it.
    stop_price: float | None = None
    take_profit_price: float | None = None
    # "stop" means the order IS a resting protective stop, not a market order
    # carrying one (M31d). Without the distinction a sell with a stop_price is
    # indistinguishable from a market sell, and submitting it as one would
    # liquidate the position it was meant to protect.
    order_type: Literal["market", "stop", "opening_auction_limit"] = "market"
    # Phase 3 intent: the next ASX opening auction only. A broker translator
    # must prove this restriction or refuse; an ordinary limit is not enough.
    auction_open: datetime | None = None
    # The next scheduled earnings announcement as it was known when this order
    # was sized (M41). Diagnostics, never mechanism - the event-risk rail works
    # off a distance and has already done its work by the time this is carried.
    # It rides here so that a closed trade can answer whether it was held
    # through a print, which is not reconstructable afterwards: by the time the
    # trade closes, the calendar has moved on to the next quarter.
    earnings_date: date | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # A restored card-plan banked stop retains its approved OCA link to the
    # target already resting at IBKR. Phase 1 stops leave this unset.
    oca_group: str | None = None

    @property
    def is_bracket(self) -> bool:
        """Protective legs attached to an entry. A standalone stop is not one:
        it has no entry to attach to, and asking the broker to bracket it is
        how you get an order rejected."""
        if self.order_type == "stop":
            return False
        return self.stop_price is not None or self.take_profit_price is not None

    @property
    def is_protective_stop(self) -> bool:
        return self.order_type == "stop" and self.side == "sell"


@dataclass(frozen=True, slots=True)
class BrokerFill:
    """An execution the BROKER performed, which this app did not transmit (M34).

    A protective stop or target filling is the normal way a position closes
    here, and it happens entirely at the broker: no order leaves this process,
    so nothing publishes OrderFilledEvent and nothing tells the trade ledger a
    trade closed. Two things follow, and both bite.

    Reconciliation compares tracked quantity against the broker's and trips the
    kill-switch on any divergence, so a stop doing exactly its job halts the
    session. And every closed trade this system will ever produce comes from a
    stop, a target, or the time stop - two of the three are broker-side - so
    the ledger stays empty and the promotion gate never accumulates the
    evidence the whole plan rests on.

    ⚠️ `quantity` is the order's CUMULATIVE filled quantity, not the size of one
    execution. Every consumer subtracts what it has already absorbed from it,
    so a per-execution figure here silently discards fills.

    This is not a stylistic preference. On 26 August 2026 an IBKR take-profit
    filled 3,217 shares in 183 executions; `from_ib_fill` supplied
    `execution.shares` while `OMS._is_foreign_unrecorded` compared it against a
    stored cumulative, so only executions setting a new running maximum were
    absorbed. 374 shares reached the ledger and 2,843 did not, and the kill
    switch tripped on the difference. The retired broker returned one order
    object per order with cumulative quantity, hiding this assumption.

    ⚠️ `price` carries the SAME contract, and for the same reason: it is the
    order's CUMULATIVE AVERAGE fill price, not
    the price one execution filled at. `OMS._unabsorbed_part` recovers an
    increment's own price from the DIFFERENCE of two running averages
    (`(fill.price * fill.quantity) - (prior.price * prior.quantity)`, divided
    by the delta quantity), which is only correct if `price` is the running
    average at each snapshot. A per-execution price here does not raise or
    even look wrong - it just blends two unrelated numbers, and a second
    piece filled at a different price is recorded at the wrong figure. That
    number reaches `closed_trades.csv`, which is what the promotion gate
    reads.
    """

    order_id: str
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float
    price: float
    filled_at: datetime
    app_order_id: str | None = None
    execution_quantity: float | None = None


@dataclass(frozen=True, slots=True)
class BrokerCommission:
    """What the broker billed for ONE completed order, as it reported it (M175).

    Totalled across the order's executions - IBKR sends one commission report
    per execution, and the per-order floor is spread across them. A plain
    record, so the judging happens in the domain (`CommissionAuditor`) and the
    data layer never imports the cost model.
    """

    order_id: str
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float
    notional: float
    commission: float
    currency: str


@dataclass(frozen=True, slots=True)
class RestingStopOrder:
    """A protective stop working at the broker, with enough to CHANGE it (M39).

    `resting_stops()` answers "is this position protected, and at what level",
    which is all M31b needed, and it throws the order id away. Re-pricing a stop
    through a split needs the id, and covering a doubled share count needs the
    quantity - so the richer answer gets its own accessor rather than widening
    the one every protection check already depends on.
    """

    symbol: str
    order_id: str
    stop_price: float
    quantity: float
    # The broker's own "why is this order held" marker, RAW (Task 4).
    #
    # IBKR reports `whyHeld='trigger'` for a stop it is holding on its own
    # servers awaiting the trigger, rather than one working at the exchange,
    # and `'child,trigger'` for a bracket leg. That distinction reaches the
    # risk model directly: a stop held at the broker does not protect outside
    # regular hours, which is exactly the case the gap-risk rail exists for
    # and exactly how MNST lost 51.4%.
    #
    # Carried RAW rather than as a `simulated: bool`, because "held at IBKR"
    # and "simulated on this exchange" are different claims and only the first
    # is observed. `None` means this adapter does not report one - a DIFFERENT
    # claim from "it is working at the exchange".
    why_held: str | None = None
    # Which broker-side client owns the order (Task 4).
    #
    # An IBKR order belongs to the clientId that placed it: a cancel or modify
    # from another fails with error 10147 while `reqAllOpenOrders()` STILL
    # SHOWS the order and the local object reports `PendingCancel`. Visible is
    # not cancellable, so "is this position protected" and "can I actually move
    # that stop" are different questions - and this record is what M39 calls
    # `modify_order` from. `None` means the adapter does not scope orders this
    # way.
    owner_client_id: int | None = None
    # Broker-reported GTC auto-cancel date; None means IBKR did not provide one.
    auto_cancel_date: date | None = None
    # Durable application reference sent to IBKR; absent for manual orders.
    order_ref: str = ""


@dataclass(frozen=True, slots=True)
class RestingOrder:
    """One order open at the broker, translated and NOT judged (M141, item 23).

    Distinct from `RestingStopOrder`, which answers "is this position
    protected". This answers "what is working at the broker", which is a
    different question and the one nothing was asking: on 24 August sixteen
    orphaned GTC bracket legs rested against a FLAT TNE.AX and no code path
    could see them.

    **Nothing is filtered on the way in - not type, not status.** A bracket's
    take-profit LIMIT leg is dropped by `from_ib_resting_stop` and is exactly
    half of what went orphaned. Filtering is each consumer's own business, and
    keeping it out of here is what stops the orphan scan's WIDE working-status
    set leaking into `from_ib_resting_stop`'s deliberately narrow one.
    """

    symbol: str
    order_id: str
    side: str
    order_type: str
    # `orderStatus.remaining`, not `totalQuantity`: a half-filled stop carries
    # half the risk, and the excess calculation is a quantity comparison.
    #
    # `remaining` is the right number ONLY once it has actually been
    # populated (I7, final review). Verified in installed ib_async 2.1.0:
    # `wrapper.openOrder` constructs `OrderStatus(status=orderState.status)`
    # for an order this session has never seen before - the orphan case
    # exactly - and `OrderStatus.remaining` defaults to `0.0` until the
    # separate `orderStatus` callback fills it in. If that callback has not
    # landed yet, this reads `quantity=0.0` on an order that is not actually
    # empty, and `unjustified_resting_risk` would drop it at its own
    # zero-quantity filter - reporting the book clean on the exact incident
    # this feature exists to catch. `total_quantity` below is the fallback
    # that makes that condition detectable at all.
    quantity: float
    status: str
    oca_group: str | None = None
    # The OCA fallback. A bracket's legs share a parent even where IBKR sends
    # no ocaGroup, and taking the MAX within a group rather than the sum is
    # what stops a correct bracket reading as double the risk it is.
    parent_perm_id: int | None = None
    owner_client_id: int | None = None
    why_held: str | None = None
    stop_price: float | None = None
    limit_price: float | None = None
    # `order.totalQuantity` (I7, final review) - the ONE fallback for the case
    # described at `quantity` above: a working order whose `remaining` reads
    # 0.0 only because IBKR has not yet delivered the separate `orderStatus`
    # callback that populates it, not because the order is actually done.
    # Defaulted rather than required so the many pre-existing call sites that
    # construct a `RestingOrder` with a real, already-populated `quantity`
    # need not also state a total that means nothing for them.
    total_quantity: float = 0.0
    # Keep both IBKR identities: completed-order callbacks can report orderId
    # as zero while permId remains the durable identity of the same leg.
    broker_order_id: int = 0
    perm_id: int = 0
    # Sent to IBKR as orderRef; together with perm_id proves durable ownership.
    order_ref: str = ""
    account: str = ""
    con_id: int = 0
    # Raw broker time-in-force. An absent value is not proof of GTC.
    tif: str = ""
    oca_type: int = 0
    filled_quantity: float | None = 0.0
    parent_order_id: int = 0


class SelectedStopRefused(ValueError):
    """A selected stop cancellation was refused before any broker call to cancel."""


@dataclass(slots=True)
class Position:
    symbol: str
    quantity: float
    avg_price: float
    # The broker's own mark, when it reports one (M66).
    #
    # Optional and defaulted, so MockBroker, the IBKR seam and every existing
    # test keep working untouched. `None` means "this adapter does not report a
    # mark", which is a DIFFERENT CLAIM from "the mark is zero" - read as zero,
    # every position would measure as risk-free.
    #
    # A retired broker's mark matched SIP rather than IEX for ten historical
    # positions. The field remains optional for the current IBKR adapter.
    current_price: float | None = None
    account: str = ""
    con_id: int = 0
    sec_type: str = ""
    exchange: str = ""
    primary_exchange: str = ""
    currency: str = ""
    # Non-IB test brokers have no contract identity. IBAdapter always sets this
    # explicitly after comparing the account and qualified ASX conId.
    qat_holding: bool = True
    mark_observed_at: datetime | None = None

    @property
    def identity(self) -> tuple[str, int]:
        return self.account, self.con_id


@dataclass(frozen=True, slots=True)
class PriceObservation:
    """One broker price with its field, data tier and two distinct clocks."""

    value: float | None
    field: str | None
    market_data_type: int | None
    source_timestamp: datetime | None
    observed_timestamp: datetime

    def refusal(self, *, max_age: timedelta) -> str | None:
        if self.value is None:
            return "absent current quote"
        if math.isnan(self.value):
            return "NaN current quote"
        if not math.isfinite(self.value):
            return "non-finite current quote"
        if self.value <= 0:
            return "nonpositive current quote"
        if self.market_data_type is None:
            return "market data type missing"
        if self.source_timestamp is None or self.source_timestamp.tzinfo is None:
            return "untimestamped current quote"
        if self.observed_timestamp.tzinfo is None:
            return "untimestamped observation"
        age = self.observed_timestamp.astimezone(UTC) - self.source_timestamp.astimezone(UTC)
        if age < timedelta(0):
            return "future source timestamp"
        if age > max_age:
            return f"stale current quote age={age.total_seconds():.0f}s"
        return None


def spendable_from(cash: float | None, min_cash_reserve: float) -> float | None:
    """What a buy may spend: cash the application has not reserved.

    ⚠️ ONE definition with three readers (item 22). The no-leverage rail
    computes this, the Balances panel shows it, and the per-order cap keyed off
    RAW cash instead - a third basis for one question, the shape that hurt
    `trading_date` (one caller of four) and `minimum_hold_status` before each was
    extracted.

    `None` when cash is unknown, never 0.0: "the broker did not report cash" and
    "there is no cash" are different, and only the first should refuse an order
    for a reason naming the broker.
    """
    if cash is None:
        return None
    return max(0.0, cash - min_cash_reserve)


@dataclass(slots=True)
class AccountSummary:
    net_liquidation: float
    cash: float
    buying_power: float
    gross_position_value: float | None = None
    """Market value of what is actually held (M133).

    Added despite `AccountBalances`' note below about not widening this
    structure, and the reason is that this is NOT a display concern. Exposure
    was computed as `(equity - cash) / equity`, which counts anything that is
    neither a position nor spendable cash as though it were invested - and on
    21 August that made the daily report print "Avg exposure 0.2%" for an
    account holding NOTHING, because IBKR's `AccruedCash` sat in the gap.

    None rather than 0.0 when the broker does not report it. An unreported
    figure is not a figure of zero, and exposure computed from a guess is the
    defect this field exists to remove.
    """


@dataclass(frozen=True, slots=True)
class AccountBalances:
    """The broker's own balance sheet, for display (spec M21).

    Deliberately separate from AccountSummary rather than an extension of it.
    AccountSummary is load-bearing - the no-leverage cash rule and the risk
    engine size against it - and widening it would invite a display concern
    into a safety-critical structure. This one is read by screens only.

    Every field is optional because a broker can genuinely not know: a historical
    paper account returned nothing for day-trade count or the PDT flag, and an
    unreported count is not the same fact as a count of zero. None renders as
    a dash, never as 0.
    """

    # What the money is
    equity: float | None = None
    last_equity: float | None = None  # previous close, for the day's P&L
    cash: float | None = None
    long_market_value: float | None = None
    short_market_value: float | None = None

    # What can be spent, by the broker's rules
    buying_power: float | None = None
    regt_buying_power: float | None = None
    daytrading_buying_power: float | None = None
    non_marginable_buying_power: float | None = None
    multiplier: float | None = None

    # What is pledged
    initial_margin: float | None = None
    maintenance_margin: float | None = None
    sma: float | None = None
    accrued_fees: float | None = None

    # Standing of the account
    status: str | None = None
    currency: str | None = None
    daytrade_count: int | None = None
    pattern_day_trader: bool | None = None
    trading_blocked: bool | None = None
    account_blocked: bool | None = None
    shorting_enabled: bool | None = None

    @property
    def day_pnl(self) -> float | None:
        """The broker's own definition: equity against previous-close equity.

        Taken from the broker rather than recomputed so this figure and the
        broker's own page cannot disagree - two different numbers for "today"
        is worse than one number with a caveat.
        """
        if self.equity is None or self.last_equity is None:
            return None
        return self.equity - self.last_equity

    @property
    def day_pnl_pct(self) -> float | None:
        change = self.day_pnl
        if change is None or not self.last_equity:
            return None
        return change / self.last_equity

    def spendable_cash(self, min_cash_reserve: float) -> float | None:
        """What THIS application will let a buy spend. See `spendable_from`.

        Shown beside buying power because the two differ by a factor of four on
        a margin account, and that gap is the most confusing thing about
        running this app next to the broker's own screen. Buying power is what
        the broker would allow; this is what the no-leverage rule permits.
        """
        return spendable_from(self.cash, min_cash_reserve)


def balances_from_summary(summary: AccountSummary) -> AccountBalances:
    """The three figures every broker reports, for adapters with no richer view.

    Everything else stays None, which the panel renders as a dash - an honest
    "this broker does not report it" rather than a fabricated zero.
    """
    return AccountBalances(
        equity=summary.net_liquidation,
        cash=summary.cash,
        buying_power=summary.buying_power,
    )


class BrokerAdapter(Protocol):
    async def get_market_data(self, symbol: str) -> dict[str, float]: ...

    async def get_historical(self, symbol: str, bars: int) -> list[dict[str, float]]: ...

    async def place_order(self, order: Order) -> Order: ...

    async def modify_order(self, order_id: str, **changes: object) -> Order: ...

    async def cancel_order(self, order_id: str) -> Order: ...

    async def positions(self) -> list[Position]: ...

    async def account(self) -> AccountSummary: ...

    # Optional (M21): richer balance data for display. Adapters that cannot
    # answer more than the three core figures need not implement it - callers
    # fall back to balances_from_summary().
    async def balances(self) -> AccountBalances: ...

    # Optional (M34): executions the broker performed on this app's behalf -
    # a resting stop or target filling. Adapters that cannot answer return an
    # empty list, which leaves the previous behaviour exactly as it was.
    #
    # `symbols` bounds the question to what the caller is tracking (M48), and
    # `since` is a FILL-time window - not a "submitted since" one, which is
    # what a retired broker's `after=` parameter meant.
    async def recent_fills(
        self, since: datetime, symbols: list[str] | None = None
    ) -> list[BrokerFill]: ...

    # Optional (M31b): protective orders actually resting at the broker, so the
    # app can verify its own belief rather than assume it. Adapters that cannot
    # answer return an empty tuple, which reads as "unknown" rather than
    # "none" - see OMS.verify_position_stops.
    async def resting_stops(self) -> dict[str, float]: ...

    # Optional (M39): corporate actions the broker has published for one symbol.
    # Per-symbol rather than market-wide because `target_symbol` is absent on
    # roughly 10% of records, so a scan cannot reliably attribute an
    # announcement. Adapters that cannot answer return an empty list, which
    # reads as "nothing known" - and the detector's persisted store is what
    # stops a failed query on ex-date morning meaning "no split is coming".
    async def announcements(self, symbol: str, since: date, until: date) -> list[Announcement]: ...

    # The same protective legs `resting_stops` finds, carrying the order id and
    # quantity needed to MODIFY one (M39). Separate rather than a widening of
    # `resting_stops`, which every protection check depends on and needs
    # neither field.
    async def resting_stop_orders(self) -> dict[str, RestingStopOrder]: ...

    # Optional (M141, item 23): all open orders at the broker, translated and
    # not judged. Unlike `resting_stop_orders`, this returns every order type
    # and status - filtering is each consumer's own business. Adapters that
    # cannot answer return an empty list, the same convention `recent_fills`
    # and `announcements` use above - `OMS.check_resting_orders` treats that
    # identically to a real broker with nothing open, never as "unknown".
    async def open_orders(self) -> list[RestingOrder]: ...


PROTECTIVE_ORDER_TYPES = frozenset({"STP", "STP LMT", "LMT", "TRAIL", "TRAIL LIMIT"})


def is_protective_leg(order: RestingOrder) -> bool:
    """A working SELL of a bracket type - something an exit is entitled to cancel.

    Everything else working on the symbol is an intruder (M139): a working BUY
    cancelled silently is how an account came to hold 4x the intended position
    on 24 August.

    ⚠️ Lives here, beside `RestingOrder`, rather than in `position_closer`
    where it started. Both the OPERATOR close and the AUTONOMOUS exit need the
    same answer, and `position_closer` imports `OMS`, so the OMS could not
    import it back without a cycle. Two copies of a predicate that decides what
    may be cancelled is not a thing to have.
    """
    return order.side.lower() == "sell" and order.order_type.upper() in PROTECTIVE_ORDER_TYPES
