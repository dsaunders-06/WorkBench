"""The autonomy gate (spec M13): may THIS order be signed off unattended?

Design rules this module exists to enforce:

* **Deny by default.** Every path that is not an explicit allow returns a
  block with a reason. A new failure mode that nobody anticipated lands in the
  default branch, which blocks.
* **Buys and sells are not symmetric.** A buy adds risk and passes every gate.
  A sell reduces risk, and a rail whose effect is "the account may not
  de-risk" is a broken rail - so the cash floor, the day-P&L pause and the
  strategy promotion list deliberately do not apply to sells.
* **No LLM anywhere in this file.** The gate is arithmetic and clock checks.
  An earlier build of the original app put a model in the path of protective
  exits and it declined 100% of 494 sell signals in a day, which turned
  "be cautious" into a portfolio that could only ever grow. Nothing here can
  develop an opinion.

This module decides; it does not act. Applying the decision is
AutonomousExecutor's job, and the OMS sign-off gate is still the only thing
that reaches a broker.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from qat.config import RETIRED_STRATEGY_NAMES, Settings
from qat.data.broker.adapter import Order
from qat.data.broker.simulated_broker import SimulatedBroker
from qat.domain import market_calendar as mc
from qat.domain.performance.scorecard import StrategyScorecard
from qat.domain.risk_engine.kill_switch import KillSwitch
from qat.domain.strategies.swing import strategy_display_name


def market_for_symbol(symbol: str) -> mc.Market:
    """Accept an explicit ASX suffix; refuse an unknown exchange."""
    if symbol.upper().endswith(".AX"):
        return "ASX"
    raise ValueError(f"ASX symbol required: {symbol}")


@dataclass(frozen=True, slots=True)
class AccountState:
    equity: float
    cash: float
    day_pnl_pct: float


@dataclass(frozen=True, slots=True)
class GateDecision:
    allowed: bool
    reason: str
    quantity: float
    market: str = ""
    session_phase: str | None = None
    resized: bool = False

    @property
    def outcome(self) -> str:
        return "auto_signed" if self.allowed else "blocked"


class AutonomyGate:
    def __init__(
        self,
        settings: Settings,
        kill_switch: KillSwitch,
        clock: Callable[[], datetime] | None = None,
        scorecard_source: Callable[[str], StrategyScorecard | None] | None = None,
        last_print_source: Callable[[str], datetime | None] | None = None,
        *,
        research_broker: SimulatedBroker | None = None,
    ) -> None:
        if research_broker is not None and type(research_broker) is not SimulatedBroker:
            raise ValueError("Research permission requires the replay's simulated broker")
        self._research_broker = research_broker
        self.settings = settings
        self.kill_switch = kill_switch
        # Supplied as a callable rather than a ledger reference so the gate
        # stays a pure decision function with no knowledge of where evidence
        # comes from, and so it can be exercised without a trade history.
        self.scorecard_source = scorecard_source
        # Injectable so tests can pin a session rather than depending on when
        # the suite happens to run - a market-hours gate tested against the
        # wall clock passes or fails by time of day.
        self.clock = clock
        # When this symbol last PRINTED, or None if it never has (item 33). A
        # callable for the same reason `scorecard_source` is one: the gate stays
        # a pure decision function and can be exercised without a feed.
        #
        # ⚠️ None DISABLES the check, which keeps every existing call site and
        # the backtester unchanged - and means an unwired gate is silently inert.
        # That is items 59 and 67 and M156's shape, so the wiring is pinned by
        # its own test rather than trusted.
        self.last_print_source = last_print_source

    def evaluate(
        self,
        order: Order,
        account: AccountState,
        current_price: float | None = None,
        now: datetime | None = None,
    ) -> GateDecision:
        market = market_for_symbol(order.symbol)
        if now is None and self.clock is not None:
            now = self.clock()
        session = mc.session_for(market, now)
        phase = session.phase

        def block(reason: str) -> GateDecision:
            return GateDecision(
                allowed=False,
                reason=reason,
                quantity=0.0,
                market=market,
                session_phase=phase,
            )

        # --- Rails that apply to every order, buy or sell --------------------
        if self.settings.execution_mode != "auto":
            return block("execution mode is 'recommend' - orders await human sign-off")
        if self.settings.is_live and not self.settings.allow_autonomous_live_trading:
            return block("autonomous execution is not permitted on a live account")
        if order.strategy is not None and order.strategy in RETIRED_STRATEGY_NAMES:
            if self._research_broker is None:
                return block(
                    f"{strategy_display_name(order.strategy)} is retired from live trading"
                )
        if self.kill_switch.tripped:
            return block(f"kill-switch active: {self.kill_switch.reason}")
        if order.status != "pending_signoff":
            return block(f"order is not pending sign-off (status={order.status})")
        if order.quantity <= 0:
            return block("order quantity is not positive")
        # --- A resting protective order outranks the session check (M33c) ---
        #
        # Found by running it: on 1 August the app detected an unprotected
        # position, proposed the repair, and then blocked ITSELF from applying
        # it because the market was shut - while a manual sign-off of the same
        # order was accepted by the retired broker without complaint, because GTC orders
        # rest fine outside hours.
        #
        # The rail was dormant in precisely the window it exists for. Brackets
        # die AT the close; that is when all six positions lost their stops.
        # Unattended, the fix would have sat in the blotter until Monday with
        # the positions bare all weekend.
        #
        # Deliberately narrower than "any sell". A market sell transmitted into
        # a closed market is an unpriced fill at the open, and stays blocked. A
        # stop or OCO placed GTC executes nothing until its level trades, so
        # placing it early costs nothing and is the entire point.
        if order.is_protective_stop:
            return GateDecision(
                allowed=True,
                reason="resting protective order - rests GTC, so a closed session is "
                "the right time to place it rather than a reason to wait",
                quantity=order.quantity,
                market=market,
                session_phase=phase,
            )

        if not session.is_open:
            return block(f"{market} market is closed ({session.closed_reason})")

        # The exchange is running a single-price auction, so there is no quoted
        # price to hit. A market order placed into one fills at whatever the
        # auction strikes - the same unpriced fill the closed-market rule above
        # refuses, arriving through a door the calendar used to leave open,
        # because it reported the ASX open at 10:00 when the opening auction
        # runs to roughly 10:10.
        #
        # ⚠️ DELIBERATELY BELOW the `is_protective_stop` return, which outranks
        # every rule here. A resting GTC stop is already at the broker and takes
        # part in the auction whether or not this process transmits anything, so
        # refusing a DISCRETIONARY exit removes no protection - it delays a
        # signal or time stop by minutes. Inserted above that return instead,
        # this would kill the repair path in the window it exists for, which is
        # the M33c defect one boundary further in.
        #
        # ⚠️ AND IT OUTRANKS THE PHASE RULE ON PURPOSE, which changes what a BUY
        # is told. The auction window sits inside Opening Volatility, so a buy
        # was already refused and no behaviour moves; but the exchange running
        # an auction is a fact about the EXCHANGE and outranks this app's own
        # risk-appetite phase as an explanation. "Opening Volatility" therefore
        # stops appearing as a refusal reason in the first ten ASX minutes.
        if session.trading_state == "opening_auction":
            return block(
                "the opening auction is running - a market order into a single-price "
                "auction fills at the auction price, not a quoted one"
            )

        # --- Sells: risk-reducing, so the risk-appetite rails do not apply ---
        if order.side == "sell":
            return GateDecision(
                allowed=True,
                reason="protective/exit sell - risk-reducing orders are not gated on "
                "appetite limits",
                quantity=order.quantity,
                market=market,
                session_phase=phase,
            )

        # --- Buys: every gate ------------------------------------------------

        # ⚠️ ABSENCE IS NOT STALENESS (item 33). `_check_staleness_once` skips a
        # symbol it has never seen - `if last is None: continue` - so nothing
        # else refuses an entry on a symbol that has not printed at all.
        #
        # And a PRE-SESSION print is a RACE rather than a coincidence: the
        # staleness rail would catch it on its next PERIODIC pass, while the
        # signal behind this order was computed ON TICK ARRIVAL. A wider margin
        # cannot close that; asserting here, at the point of decision, does.
        #
        # Below the sell and protective-stop exemptions on purpose: refusing an
        # EXIT because the feed is quiet would strand a position in exactly the
        # conditions where getting out matters.
        if self.last_print_source is not None:
            last_print = self.last_print_source(order.symbol)
            if last_print is None:
                return block(
                    f"{order.symbol} has no price at all this session, so there is nothing "
                    "current to size against - ABSENT, not stale"
                )
            # trading_date, never a calendar or UTC date: the exchange's session
            # is the only correct notion of "this session", and a UTC date is
            # the bug M120 fixed in the unattended fixture.
            if mc.trading_date(market, last_print) < mc.trading_date(market, now):
                return block(
                    f"{order.symbol}'s last price is from a previous session "
                    f"({last_print:%Y-%m-%d %H:%M}), so it is not current"
                )

        if not session.is_autonomous_eligible:
            return block(f"session phase '{phase}' is not eligible for unattended execution")

        promoted = tuple(
            name
            for name in self.settings.autonomous_strategies_tuple
            if self._research_broker is not None or name not in RETIRED_STRATEGY_NAMES
        )
        if not order.strategy:
            return block("order carries no strategy attribution, so it cannot be promoted")
        if order.strategy not in promoted:
            return block(
                f"strategy '{order.strategy}' is not on the autonomous list "
                f"({', '.join(promoted) if promoted else 'none promoted'})"
            )

        # Evidence gate (M16, made unskippable on live in M29). Being on the
        # operator's list is necessary but not sufficient: the strategy must
        # also still meet the promotion bar on its own realised trades. A
        # strategy that qualified last month and has since degraded stops
        # trading unattended without anyone having to notice and edit a
        # setting.
        #
        # `promotion_evidence_enforced` is true on any live account regardless
        # of the flag - paper is where the evidence is produced, live is where
        # it is required, and that is not a thing anyone should be able to
        # forget. The bar reads net figures as of M28; before that it would
        # have gated on numbers already known to be optimistic.
        if self.settings.promotion_evidence_enforced and self.scorecard_source is not None:
            card = self.scorecard_source(order.strategy)
            if card is not None and not card.eligible:
                failures = "; ".join(c.detail for c in card.failing)
                return block(
                    f"strategy '{order.strategy}' is promoted but no longer meets the "
                    f"evidence bar: {failures}"
                )

        if account.day_pnl_pct <= self.settings.autonomous_pause_buys_below_day_pnl_pct:
            return block(
                f"day P&L {account.day_pnl_pct:.2%} is at or below the "
                f"{self.settings.autonomous_pause_buys_below_day_pnl_pct:.2%} pause threshold"
            )

        if (
            order.reference_price is None
            or not math.isfinite(order.reference_price)
            or order.reference_price <= 0
        ):
            return block("buy has no valid reference price for the price-drift check")

        if current_price is not None:
            drift = abs(current_price - order.reference_price) / order.reference_price
            if drift > self.settings.autonomous_price_drift_limit_pct:
                return block(
                    f"price has drifted {drift:.2%} from the {order.reference_price:.2f} "
                    f"this order was sized against (limit "
                    f"{self.settings.autonomous_price_drift_limit_pct:.2%})"
                )

        quantity = order.quantity
        resized = False
        if account.day_pnl_pct <= self.settings.autonomous_halve_size_below_day_pnl_pct:
            quantity = max(1.0, quantity // 2)
            resized = True
            if quantity <= 0:
                return block("halved size rounds to zero shares")

        reason = "all autonomy preconditions met"
        if resized:
            reason += (
                f"; size halved from {order.quantity:g} to {quantity:g} on day P&L "
                f"{account.day_pnl_pct:.2%}"
            )

        return GateDecision(
            allowed=True,
            reason=reason,
            quantity=quantity,
            market=market,
            session_phase=phase,
            resized=resized,
        )
