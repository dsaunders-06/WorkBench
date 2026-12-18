"""Typed, validated application configuration.

Default trading_mode is always "paper" - this is a hard safety default
(spec §L, Acceptance Criteria O), covered by tests/safety/test_default_paper_mode.py.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from qat.paths import data_dir as default_data_dir
from qat.paths import env_path

RETIRED_STRATEGY_NAMES = frozenset({"swing"})

_DEFAULT_FRED_SERIES = ("DGS3MO", "DGS10", "T10Y3M", "VIXCLS", "BAA10Y")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="QAT_",
        # A placeholder only. model_config is evaluated once, at import, so a
        # path baked in here could never follow QAT_HOME; __init__ below
        # resolves the real one per construction.
        env_file=None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def __init__(self, **values: Any) -> None:
        """Resolve the .env at construction, not at import (M22).

        model_config is evaluated once when the class is created, so an
        absolute path written there is fixed for the life of the process and
        cannot follow a later QAT_HOME - which made the behaviour impossible to
        test and surprising to anyone relocating the app directory. Callers
        passing _env_file explicitly, including the tests that pass None, are
        left alone.
        """
        values.setdefault("_env_file", env_path())
        super().__init__(**values)

    # --- Trading mode --------------------------------------------------
    trading_mode: Literal["paper", "live"] = "paper"

    # Synthetic prices, history, fundamentals and macro require an explicit
    # isolated demo session. The normal application startup does not infer
    # permission to fabricate data from the absence of credentials.
    demo_mode: bool = False

    # The Phase 3 path is shadow-only and disabled until the operator supplies
    # a separate outside-Git operational root and real dated ASX authorities.
    phase3_shadow_enabled: bool = False
    phase3_operational_root: str = ""
    phase3_authorities_dir: str = ""
    phase3_calendar_sha256: str = ""
    phase3_membership_sha256: str = ""
    phase3_halts_sha256: str = ""
    phase3_actions_sha256: str = ""
    phase3_catchup_approval_file: str = ""
    phase3_catchup_approval_sha256: str = ""
    phase3_membership_successor_file: str = ""
    phase3_membership_successor_sha256: str = ""
    phase3_catchup_audit_file: str = ""
    phase3_liquidity_max_participation: Decimal | None = None
    phase3_liquidity_entry_impact_bps: Decimal | None = None
    phase3_liquidity_stop_exit_impact_bps: Decimal | None = None

    @model_validator(mode="after")
    def _demo_cannot_reach_real_orders(self) -> Settings:
        if self.demo_mode and (self.broker != "mock" or self.trading_mode != "paper"):
            raise ValueError("demo mode requires mock broker and paper mode")
        if self.phase3_shadow_enabled and (
            self.demo_mode
            or self.broker != "ibkr"
            or self.trading_mode != "paper"
            or self.execution_mode != "recommend"
            or not self.phase3_operational_root
            or not self.phase3_authorities_dir
        ):
            raise ValueError(
                "Phase 3 shadow requires IBKR paper recommend mode and authority paths"
            )
        liquidity = (
            self.phase3_liquidity_max_participation,
            self.phase3_liquidity_entry_impact_bps,
            self.phase3_liquidity_stop_exit_impact_bps,
        )
        if any(value is not None for value in liquidity) and not all(
            value is not None for value in liquidity
        ):
            raise ValueError("Phase 3 liquidity values must be configured together")
        return self

    # Human approvals and safety resets must identify the person who acted.
    # Blank permits read-only startup, but the action paths refuse it.
    operator_name: str = ""
    # Optional DS-pinned ASX corporate-action authority for stop warnings.
    # Both a file and its approved SHA-256 are required; absent means inactive.
    protection_actions_authority_path: str = ""
    protection_actions_authority_sha256: str = ""

    # --- Execution mode (M13) ------------------------------------------------
    # "recommend": every order waits for a human sign-off in the Order Blotter,
    #   carrying the reasoning behind it. This is the default and always has
    #   been the only behaviour before M13.
    # "auto": the AutonomyGate may sign off qualifying orders unattended.
    #
    # Defaulting to "recommend" is a safety requirement, not a preference - an
    # unattended execution path must never be what you get by doing nothing.
    execution_mode: Literal["recommend", "auto"] = "recommend"

    # Unattended execution is confined to paper accounts. This is deliberately
    # a separate flag from trading_mode rather than a check on it, so that
    # reaching live autonomous trading needs a code change and not just a
    # config edit - there is no supported configuration in which this app
    # trades real money with no human in the loop.
    allow_autonomous_live_trading: bool = False

    # Strategies cleared to trade unattended, comma-separated. Empty means none:
    # autonomy is earned per strategy through the promotion gate, never
    # inherited by every strategy at once because one of them proved out.
    autonomous_strategies: str = ""

    # Strategies live at startup, comma-separated. Distinct from
    # autonomous_strategies: this decides whether a strategy is *evaluated at
    # all*, that one decides whether its orders may self-sign.
    #
    # Added M27b, and the sequencing matters. Until now the live set existed
    # only in memory: it started empty at every launch (spec §K - nothing
    # trades until a human vets it in the Workbench) and was filled by a button
    # click. That is a defensible rule for an attended session and an
    # impossible one for an unattended test, which is the phase this
    # application is actually in - a run left going overnight inherited nothing
    # and could not trade whatever the market did.
    #
    # Declared here rather than persisted from the button, so the live set is
    # something the operator states and can read back, not something the app
    # remembers having been told once. Workbench deployments remain
    # session-only additions on top.
    deployed_strategies: str = ""

    # Halt new autonomous BUYs when the day's P&L is this far under water.
    # Protective sells are never gated by it - they reduce risk.
    autonomous_pause_buys_below_day_pnl_pct: float = Field(default=-0.04, lt=0)
    autonomous_halve_size_below_day_pnl_pct: float = Field(default=-0.02, lt=0)

    # Reject an auto-signed order whose price has drifted this far from the
    # price it was sized against - sizing, stop and target would all be stale.
    autonomous_price_drift_limit_pct: float = Field(default=0.03, gt=0)

    # How often the equity monitor polls the broker to feed the daily-loss and
    # drawdown rails. These rails were dead code before M13; nothing called them.
    equity_poll_seconds: float = Field(default=60.0, gt=0)

    # --- Live book risk (2026-09-02 spec) ------------------------------------
    # Portfolio risk measured over the book ACTUALLY HELD, because the figure
    # the advisory used to read comes from the last risk DECISION - and with the
    # book at 10 of 10, no decision reaches the portfolio checker at all.
    book_risk_poll_seconds: float = Field(default=60.0, gt=0)

    # Below this many overlapping return observations, VaR and ES are reported
    # as UNKNOWN rather than computed. ⚠️ Not a tuning knob: the underlying
    # compute_historical_var returns 0.0 below two observations, and a zero
    # reaching the model reads as "no tail risk".
    book_risk_min_observations: int = Field(default=30, ge=2)

    # A snapshot older than this is treated exactly as a missing one. Three
    # polls. Item 6 refused a search back through the audit CSV because the most
    # recent stored value was two days old and measured on a book that no longer
    # existed; a live value with no age bound is the same failure with a fresher
    # face.
    #
    # ⚠️ "Three polls" is only true at the defaults, and the pair is checked
    # below rather than merely asserted in a comment. Raise the poll interval
    # past this bound and EVERY reading is stale on arrival: all four Risk
    # Console tiles and the model's book_now go dark permanently, with nothing
    # logged - visible as dashes rather than dangerous, but silent.
    book_risk_max_age_seconds: float = Field(default=180.0, gt=0)

    @model_validator(mode="after")
    def _book_risk_age_bound_outlives_its_poll(self) -> Settings:
        """The staleness bound must survive at least two polls.

        Without this, `book_risk_max_age_seconds` and `book_risk_poll_seconds`
        are independent numbers whose documented relationship holds only at the
        defaults - and the test asserting `180 == 3 * 60` cannot fail, because
        it reads those same defaults.
        """
        if self.book_risk_max_age_seconds < 2 * self.book_risk_poll_seconds:
            raise ValueError(
                f"book_risk_max_age_seconds ({self.book_risk_max_age_seconds}) must be at "
                f"least twice book_risk_poll_seconds ({self.book_risk_poll_seconds}), or "
                "every measurement is stale before the next one replaces it and the risk "
                "tiles go permanently blank."
            )
        return self

    # --- Interface (M45) -----------------------------------------------------
    # How much the interface explains, and how much it shows.
    #
    # "guided"       - every figure carries what it means; advanced controls
    #                  are absent rather than greyed out.
    # "standard"     - everything present, explanations on demand.
    # "professional" - maximum density, explanations off.
    #
    # Deliberately NOT a safety control. Warnings, the mode banners, refusal
    # reasons and the sign-off gate behave identically at all three levels: a
    # professional user does not get a quieter kill-switch.
    ui_level: Literal["guided", "standard", "professional"] = "standard"

    # --- Storage ---------------------------------------------------------
    storage_backend: Literal["sqlite", "timescale"] = "sqlite"
    database_url: str = "sqlite:///./qat.db"

    # --- Broker ------------------------------------------------------------
    # mock = in-process simulator (default, no credentials needed)
    # ibkr = Interactive Brokers Gateway/TWS
    broker: Literal["mock", "ibkr"] = "mock"

    # --- IBKR ------------------------------------------------------------
    ibkr_host: str = "127.0.0.1"
    ibkr_port: int = 4002  # paper Gateway default; 7497 for paper TWS
    ibkr_client_id: int = 1

    @model_validator(mode="after")
    def _normal_ibkr_client_id_is_positive(self) -> Settings:
        if self.ibkr_client_id <= 0:
            raise ValueError(
                "client 0 lets IBKR bind manual TWS orders without DS's scoped approval; "
                "the approved binding route opens its own client-0 connection"
            )
        return self

    # A holding is managed only when this exact account and the qualified ASX
    # conId match. Empty refuses new exposure rather than guessing an account.
    ibkr_account_id: str = ""
    # DS-approved 12 October 2026. Literal keeps an environment override from
    # changing the gate without a reviewed code change and DS decision.
    current_quote_max_age_seconds: Literal[1800] = 1800

    # --- Risk limits (paper §6/§18, Table 18.1; overridable per-strategy later) ---
    per_trade_risk_pct: float = Field(default=0.01, gt=0, le=0.02)
    kelly_fraction: float = Field(default=0.5, gt=0, le=1.0)
    # Closed trades a strategy needs before its OWN results size its trades
    # rather than the defaults (M35).
    #
    # 20, not the 5 that MIN_TRADES_FOR_STATS allows for display. Kelly is
    # violently sensitive to win rate - at a 1.5 win/loss ratio, moving from
    # 0.55 to 0.75 roughly triples the fraction - so a strategy that opened
    # with four winners would size up hard on noise. Displaying a statistic
    # early is harmless; risking money on it is not.
    edge_min_trades: int = Field(default=20, ge=1)
    atr_stop_multiple: float = Field(default=2.5, gt=0)
    portfolio_es_limit_pct: float = Field(default=0.03, gt=0)
    daily_loss_limit_pct: float = Field(default=0.03, gt=0)
    max_drawdown_limit_pct: float = Field(default=0.20, gt=0)
    # Lowered from 25% in M30, and only viable because the governor now TRIMS
    # to this cap rather than refusing (see governor.evaluate). At 25% it
    # almost never bound: 1% risk over a ~5% stop already sizes swing to about
    # 20% of equity, so the limit sat just above where the sizer landed. Under
    # the old reject semantics 15% would have refused every swing trade
    # outright rather than making it smaller.
    #
    # 15% trims a $20,000 position to $15,000, taking realised per-trade risk
    # to about 0.75%, and cuts what the worst gap observed on this universe
    # (-22.1%) costs from 5.5% of equity to 3.3%.
    max_single_name_concentration_pct: float = Field(default=0.15, gt=0, le=1.0)
    # The largest share of AVAILABLE CASH a single order may spend. Buys above
    # it are TRIMMED to fit; exits are exempt entirely (see `OMS.submit_order`).
    #
    # A FRACTION, not a sum, and that is the whole point. This was
    # `max_order_notional = 50_000.0` - a bare default argument on
    # `OMS.__init__` with no comment, no setting and no measurement, and the
    # only risk limit in the system that was an absolute figure. Every other
    # rail is a percentage of equity and grew with the account; this one did
    # not, so it and the 15% single-name cap were consistent at about $333k of
    # equity and nowhere else.
    #
    # It bound for the first time on 24 August 2026, at ~1.0M AUD: the
    # half-Kelly sizer asked for ~12.5% of equity, about $125k, and the flat
    # $50k refused the first real ASX entry signal this system ever produced,
    # 48 times in a row.
    #
    # Expressed against CASH rather than equity deliberately. The paper account
    # holds a round 1M AUD that says nothing about how much of a real position
    # the market would absorb; on a live account cash is the figure that
    # actually constrains what can be bought, and liquidity will bite long
    # before the balance does. A fraction travels from paper to live without
    # needing to be re-derived, which a dollar figure tuned at 1M would not.
    #
    # 0 IS ALLOWED AND MEANS NO NEW ENTRIES. A trim to zero cannot make one
    # whole share, so every buy is refused while exits stay exempt - which is a
    # usable "stop opening positions but let the book run off" switch rather
    # than a misconfiguration. 1.0 disables the cap.
    max_order_pct_of_cash: float = Field(default=0.10, ge=0.0, le=1.0)

    # Risk appetite for the macro regime matrix, which scales every exposure
    # shift it proposes by the mandate's RISK SCALING UNIT (`SB`):
    #
    #   conservative  SB 0.10  - wealth preservation, regulated client accounts
    #   moderate      SB 0.20  - the balanced baseline (default)
    #   aggressive    SB 0.35  - absolute-return mandates, heavy leverage
    #
    # ⚠️ SB IS A SCALING UNIT, NOT A CAP. It sets how hard the portfolio leans
    # into a given deviation from normal volatility - higher unit, larger swing
    # for the same signal. Total swings are dynamic and CAN EXCEED it under
    # extreme stress, deliberately: a downside response that stopped at the unit
    # would under-protect in exactly the conditions it exists for. A bear cut is
    # unbounded above, recovery adds 0.05 on top, shock is a flat 0.10 and
    # recession halves the baseline outright.
    #
    # ⚠️ A NAMED MANDATE rather than a free float: "why is the unit 0.27?" has
    # no auditable answer, "the account is on a conservative mandate" does. The
    # values live in `domain/macro_analysis/signal.py` (`MANDATE_SCALING_UNIT`).
    #
    # ⚠️ ADVISORY ONLY, AND THAT IS AN OPERATOR CONSTRAINT rather than a
    # preference: "this sits outside of the authority of autonomy, resultant
    # action must be human driven only for now" (8 September 2026). Nothing this
    # feeds may reach `RiskEngine.regime_scalar` or any order path.
    macro_risk_mandate: Literal["conservative", "moderate", "aggressive"] = "moderate"

    # The FRED series the macro regime matrix reads its GROWTH axis from.
    # Operator decision, 8 September 2026.
    #
    # ⚠️ THIS IS A GLOBAL RISK-APPETITE PROXY, NOT AUSTRALIAN GROWTH, and the
    # label matters more than the choice. CFNAI-MA3 is the Chicago Fed National
    # Activity Index - 85 US indicators, three-month average. The book is ASX.
    # It is here because the honest Australian options are all worse: AU real
    # GDP (NGDPRSAXDCAUQ) is quarterly and was 160 days old when measured, the
    # OECD's AUSRECDM has not updated since July 2022, and the ABS and Melbourne
    # Institute releases are not on FRED at all. A timely global proxy, named as
    # one, beats a domestic figure too stale to describe the present.
    #
    # ⚠️ Its bands are the CHICAGO FED'S OWN (-0.70 recession, +0.20 strong),
    # which is the real argument for it: it retires two thresholds this project
    # had invented rather than adding a third. See `classify_activity_index`.
    #
    # ⚠️ AN ACTIVITY INDEX NEEDS `classify_activity_index`, NOT
    # `classify_growth` - CFNAI is normalised so ZERO IS TREND GROWTH, and
    # taking its year-on-year change would be taking the change of a DEVIATION.
    # `read_growth` dispatches on the series name and REFUSES one it does not
    # recognise, because guessing wrong here is silent.
    #
    # ⚠️ NAMING IT IS NOT FEEDING IT. Nothing reads this yet: the matrix has no
    # screen, and the growth axis needs the series' HISTORY rather than the
    # latest value the macro feed publishes. Until that wiring exists the matrix
    # refuses, which is the correct answer rather than a bug.
    macro_growth_series: str = "CFNAIMA3"

    # The largest share count this broker will accept without holding the order
    # for manual confirmation. NOT queryable through the IBKR API - it is a
    # TWS-local Precautionary Settings value - so the app has to be told it.
    #
    # ⚠️ Defaults to None, meaning no ceiling is known and nothing is trimmed.
    # A default of 500 would silently enforce one particular TWS instance's
    # configuration on every install.
    #
    # On 3 September a 790-share order was STAGED rather than transmitted
    # against a limit of 500, and the app booked a position the broker never
    # held. Error 383 audits this value whenever IBKR rejects on size.
    #
    # ⚠️ DO NOT COPY THE NUMBER OUT OF THE TWS DIALOG WITHOUT CHECKING IT.
    # Measured 4 September: with that preset reading 20,000 the broker ACCEPTED
    # a 64,229-share TAH.AX order, so the dialog's figure is not a share count
    # in the way this setting is - or was not being applied to these orders.
    # Setting this to 20,000 on that evidence would have trimmed a legitimate
    # position by 69% to respect a limit that did not bind. The trustworthy
    # source is Error 383's own wording, which `_audit_size_limit` reads back.
    broker_max_order_shares: int | None = Field(default=None, gt=0)

    # 40% -> 30%, and only now that the governor can trim to it (M31c). At 15%
    # single-name, 40% never bound before the third position in a sector was
    # already on; 30% bites at two-and-a-bit, which is the point - sector is
    # the correlation that survives having picked different tickers, and it is
    # the one that shows up precisely when the names stop looking different.
    max_sector_concentration_pct: float = Field(default=0.30, gt=0, le=1.0)
    # Correlation as an actual limit, not a table to look at (M33).
    #
    # Single-name says one ticker. Sector says one GICS label. Neither catches
    # six names that happen to move together, and a portfolio of eight
    # "different" positions with 0.85 pairwise correlation is one position
    # taken eight times with eight lots of commission.
    #
    # Sector is the proxy this system has used for it, and the proxy fails in
    # exactly the conditions the limit exists for: correlations converge in a
    # crisis, and a bank and a homebuilder in different sectors stop being
    # different at the moment it matters.
    #
    # 0.7 because that is roughly where two names stop diversifying each other
    # in any useful way - at 0.7 a second position adds about 30% of the risk
    # reduction a genuinely independent one would.
    correlation_cluster_threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    # How many recent observations the correlation is measured over (M58b).
    #
    # It used to be the whole buffer - 300 daily bars - and a 300-day
    # correlation is a different quantity from a 60-day one. Measured across
    # 500 overlapping returns on the ten held names: AMAT and AMD, two
    # semiconductor names, score 0.79 on 60 days and 0.58 on 300. The long
    # window averages away exactly the co-movement this rail exists to catch,
    # because correlations converge in the conditions that matter and a
    # year-long mean dilutes them back down.
    #
    # Sixty because it is a quarter of a trading year - long enough that
    # twenty-plus overlapping observations are essentially guaranteed, short
    # enough to still be describing the present regime.
    #
    # Applied ONLY to the correlation, not to the shared return series: VaR and
    # Expected Shortfall are computed from the same dict and want more history,
    # not less. Truncating at the source would quietly degrade both.
    correlation_window_bars: int = Field(default=60, ge=20)
    # Same number as sector, deliberately: a correlated cluster IS a sector,
    # measured rather than labelled, so a different cap would be saying the
    # measurement means something different from the label it replaces.
    max_correlated_cluster_pct: float = Field(default=0.30, gt=0, le=1.0)

    # --- Event risk: earnings (M57) ------------------------------------------
    # Every other rail here reasons about a distribution of price moves. An
    # earnings announcement is not a draw from that distribution - it is a
    # scheduled, binary event whose gap can jump straight through a resting
    # stop, which is the one hazard a stop cannot protect against. The ledger
    # has already paid for this once: the CVS stop gapped at an open and filled
    # 47 shares in pieces.
    #
    # Halve rather than refuse, deliberately. Refusing loses the trade outright,
    # and at a ten-position limit this book already turns away hundreds of
    # candidates a night for capacity it cannot use. Halving keeps the setup
    # and takes the binary risk at half weight, which is what the hazard
    # actually warrants - the direction is unknown, the magnitude is not.
    enforce_earnings_event_risk: bool = True
    # Trading days, matching every other holding rail here. Five covers the
    # announcement and the session either side of it; a wider window would
    # catch setups whose thesis resolves long before the print.
    earnings_blackout_days: int = Field(default=5, ge=0)
    earnings_event_size_scalar: float = Field(default=0.5, gt=0.0, le=1.0)

    # --- Gap risk, budgeted separately from stop risk (M30) ------------------
    # Every other risk figure here means "if the stop fills". A gap opens
    # through it, and the stop is irrelevant to a price that never traded
    # there - so the shock applies to NOTIONAL and gets its own budget.
    #
    # 6% sits a little above the 99th percentile of 28,987 measured overnight
    # moves on this universe (5.5%). Not the worst case - that was -22.1% -
    # because a budget sized on the worst case refuses everything. It is the
    # level at which simultaneous gaps across the whole book should still
    # leave the account intact.
    gap_shock_pct: float = Field(default=0.06, gt=0, le=1.0)
    # What that shock may cost across everything held overnight. Level with the
    # 5% aggregate risk-at-stop cap, so neither hazard is treated as the lesser
    # one. Implies a gross-exposure ceiling of about 83% of equity.
    max_gap_risk_at_shock_pct: float = Field(default=0.05, gt=0, le=1.0)

    # --- Trading costs (M27) -------------------------------------------------
    # IBKR charges a MINIMUM per transaction, which a bps-only model cannot
    # express: at 5bps a $2,000 trade models as $1 against a real $6. The fixed
    # fee hurts small trades hardest, so understating it is exactly backwards.
    # Which IBKR schedule to price against. At ASX Tier I both models charge
    # 0.088%, but Tiered adds exchange and clearing fees on top, so Fixed is
    # the cheaper of the two above the floor crossover.
    ibkr_pricing_model: Literal["fixed", "tiered"] = "fixed"

    # Overridden per market by MARKET_COST_PROFILES unless set explicitly.
    broker_min_commission: float = Field(default=6.60, ge=0)
    commission_bps: float = Field(default=5.0, ge=0)
    slippage_bps: float = Field(default=5.0, ge=0)

    # Costs are recorded during paper trading. The point of a paper test is to
    # learn whether a strategy survives what it will actually pay. The ledger
    # records the broker's CHARGE only (M175) - slippage is already inside
    # every fill price, and the pre-trade estimate is where it is modelled.
    apply_costs_in_paper: bool = True

    # The cost rail, expressed against RISK rather than notional. Every order
    # has a stop, so 1R is always known, whereas a profit target is optional
    # strategy metadata. It also scales correctly: $12 round-trip is 1.2% of a
    # $1,000 risk but 4% of a $300 one, and it is the small trade that needs
    # refusing.
    max_cost_to_risk_pct: float = Field(default=0.10, gt=0, le=1.0)

    # Churn control. Ten concurrent positions turned over weekly costs $6,240 a
    # year at $12 a round trip - 6.2% of a $100k account before a single losing
    # trade. At ten trading days it is 3.1%.
    enforce_min_holding_period: bool = True
    min_holding_trading_days: int = Field(default=10, ge=0)

    # The escape hatch, and the reason a minimum hold is defensible at all
    # (M31). A minimum hold blocks a signal-DETERIORATION exit, which is not a
    # protective one - so on its own it can sit through a broken thesis to save
    # $12 of commission. Above this loss the hold stops applying.
    #
    # Expressed in R because that is what the loss means: at 0.5R down, half
    # the risk budgeted for the whole trade is already spent and the commission
    # saved is small against what remains. Protective exits - the resting
    # broker stop, the delever sweep, the kill-switch - are never delayed by
    # any of this; they do not come through the signal path.
    min_holding_loss_escape_r: float = Field(default=0.5, gt=0)

    # Force an exit after this many trading days regardless of signal (M31).
    # Markets do not know what "two weeks" means, so the time stop is the
    # counterweight to the minimum hold: one stops the system churning, the
    # other stops it holding forever on a thesis that never resolved.
    enforce_time_stop: bool = True
    time_stop_trading_days: int = Field(default=30, ge=1)

    # Turnover budget: entries per rolling seven days, across the account.
    # Ten concurrent positions turned over weekly costs $6,240 a year at $12 a
    # round trip - 6.2% of a $100k account before a single losing trade.
    max_entries_per_week: int = Field(default=10, ge=1)

    # --- Portfolio governor (M15) --------------------------------------------
    # Total loss if every open position hit its stop at once. Per-trade limits
    # bound one trade and say nothing about ten trades each within budget; the
    # reference implementation measured 36.8% against a 5% cap before this
    # existed. A position with no known stop counts its whole value as at risk.
    max_aggregate_risk_at_stop_pct: float = Field(default=0.05, gt=0, le=1.0)

    # A count, not a percentage - the simplest bound on how thinly the
    # portfolio is spread. Pending orders occupy a slot, since an order awaiting
    # sign-off is committed exposure that has not filled yet.
    max_concurrent_positions: int = Field(default=10, gt=0)

    # Symbols the strategy may ENTER, comma-separated. Empty means no
    # restriction, which is the ordinary state and must stay the default.
    #
    # For deliberate machinery testing (M61): observing a corporate action means
    # holding the affected name, and admitting it means widening the position
    # and risk caps - at which point the strategy is free to open anything else
    # in the same session. This narrows that to the symbol under test without
    # touching how anything is sized.
    #
    # ENTRY ONLY, deliberately. `symbol_allow_list` already exists on the OMS
    # and gates exits as well, so pointing THAT at one symbol would make every
    # other held position unsellable through the app - a gate silently
    # suppressing the only route to selling, which is what M56c was.
    entry_allow_list: str = ""

    # The delever sweep targets this fraction of the cap rather than the cap
    # itself: landing exactly on the boundary re-triggers the sweep from
    # ordinary price movement alone on the very next check.
    delever_target_fraction_of_cap: float = Field(default=0.9, gt=0, lt=1.0)

    # Whether the sweep may trim positions on its own. Off by default: it
    # SELLS, and a rail that sells without being asked is a bigger delegation
    # than one that merely blocks buying. Off, a breach is reported and blocks
    # new risk but unwinds only as positions close naturally.
    delever_sweep_enabled: bool = False

    reconciliation_poll_seconds: float = Field(default=300.0, gt=0)

    # How long ONE reconciliation poll may take before it is declared hung
    # (item 34). A healthy poll takes about a second; this is generous by two
    # orders of magnitude and still bounded, which is the point.
    #
    # On 25 August the poll wedged at 09:09:52 and completed none of the ~20
    # due in the next 6h50m. Nothing raised, so nothing was logged, and a dead
    # reconciliation loop looked exactly like a healthy one. The IBKR adapter
    # has no timeout on any of its awaits: `reqExecutionsAsync`, reached first
    # through `absorb_broker_fills`, resolves only when IBKR sends
    # `execDetailsEnd`, and a lost one hangs the caller forever.
    #
    # A loop whose only failure mode is silence cannot be monitored by reading
    # its log. It needs a deadline.
    reconciliation_poll_timeout_seconds: float = Field(default=120.0, gt=0)

    # How long any single IBKR request may take before it is abandoned
    # (item 34, root cause). Before this the adapter had EIGHT awaits on the
    # client and ZERO timeouts, so a lost response hung whatever loop made the
    # call for the life of the process. `reqExecutionsAsync` resolves only when
    # IBKR sends `execDetailsEnd`; that is what wedged reconciliation for a
    # whole session on 25 August, silently, because a hung await raises
    # nothing.
    #
    # Generous against calls measured at about a second, because the purpose is
    # to bound the failure rather than to police latency.
    ibkr_call_timeout_seconds: float = Field(default=60.0, gt=0)

    # How long `place_order` waits, after transmitting, for TWS to report the
    # order's permId (item 56). `IB.placeOrder` returns a LIVE Trade before
    # TWS has acknowledged it, so permId is 0 at that exact instant and
    # `from_ib_trade` correctly leaves the app's own id in place rather than
    # write a junk one. Nothing ever revisited it: `_broker_order_ids` kept
    # the app's UUID, the execution arrived keyed on the permId, and
    # `_is_foreign_unrecorded` absorbed the app's own entry as foreign. On
    # 26 August that doubled the book on two symbols and halted the session.
    #
    # The order is already live at the broker while this runs - it costs
    # nothing there. `ge=0`, not `gt=0`: zero is a legal way to switch the
    # wait off entirely without editing code, at the cost of returning to
    # today's silent failure.
    ibkr_permid_wait_seconds: float = Field(default=5.0, ge=0)

    # How often to re-check that every held position still has protection
    # resting, and to propose it where it does not (M33e).
    #
    # Detection was already continuous - verify_position_stops runs on the
    # reconciliation poll - but REPAIR only ever ran at startup, so a bracket
    # dying mid-session stayed dead until somebody restarted the app. Every
    # repair watched on 1 August needed a human to close and reopen it. For a
    # system meant to run unattended across days that is the difference
    # between self-healing and self-diagnosing.
    protection_sweep_seconds: float = Field(default=300.0, gt=0)

    # Whether resting orders are reconciled against the book at all (M141,
    # item 23). On by default: it only observes and quarantines.
    #
    # The gap it closes is that NOTHING watched open orders. On 24 August an
    # interrupted session left sixteen orphaned GTC bracket legs at the broker
    # and a FLAT TNE.AX carried up to 12,304 shares of automatic short risk,
    # which buying power would not have refused.
    resting_order_reconcile_enabled: bool = True

    # Whether the reconciler may CANCEL what it finds, and only on symbols the
    # book is flat in.
    #
    # Off by default, for `delever_sweep_enabled`'s reason one step down:
    # cancelling is a smaller delegation than selling, but it is still this
    # application acting on the account unattended, on a detector with no field
    # history. A HELD symbol carrying excess is never trimmed - choosing which
    # OCA group dies is a judgement made badly without a human, and getting it
    # wrong strips the stop from a real long.
    resting_order_cancel_enabled: bool = False

    # What the corporate-action monitor is allowed to DO (M39).
    #
    # "shadow" runs everything - the announcements query, the ex-date gating,
    # the ratio, the never-tighten invariant - and logs the adjustment it WOULD
    # place, modifying no order. "act" places it.
    #
    # Shadow is the default, and that is what makes the first deployment of M39
    # a no-op by construction: it changes no trading decision until somebody
    # deliberately promotes it. The shadow period is also the only way to watch
    # the detector's judgement against real announcements - including the CRWD
    # false positive already in the book - without spending a position slot or
    # any risk budget on a machinery test.
    corporate_action_mode: Literal["shadow", "act"] = "shadow"

    # How old a symbol's last PRINT may be before that symbol is excluded from
    # signal generation (M28a). Never halts the account.
    #
    # It was 60s and it tripped the kill-switch, which is why the operator had
    # to suppress it with a 69-hour value to keep sessions running. Every trip
    # it ever produced was a false positive: with a 60s poll against a 60s
    # threshold, a trade arriving 40s old is already past the line before the
    # next poll arrives. It was measuring arithmetic, not risk.
    #
    # 15 minutes suits what it now means. A megacap prints continuously; a
    # thin ticker or a halted one legitimately does not, and sizing a trade
    # against an hour-old print is the hazard worth naming. Feed death is a
    # separate question, measured on receive time.
    data_staleness_seconds: float = Field(default=900.0, gt=0)

    # --- Promotion gate (M16) ------------------------------------------------
    # What a strategy must demonstrate on REALISED trades before it is eligible
    # to trade unattended. These make "fine tuned" a falsifiable claim rather
    # than a judgement call. The gate advises: an operator may still promote a
    # strategy it has not cleared, but the scorecard shows them doing it.
    promotion_min_trades: int = Field(default=30, gt=0)
    promotion_min_average_r: float = Field(default=0.2)
    promotion_min_win_rate: float = Field(default=0.4, ge=0.0, le=1.0)
    # A good average hides a single catastrophic trade. The worst loss may not
    # exceed this multiple of the average win.
    promotion_max_loss_to_avg_win: float = Field(default=3.0, gt=0)

    # When true, the autonomy gate additionally requires a promoted strategy to
    # still MEET the bar on its own realised trades, so one that has degraded
    # stops trading unattended without anyone having to notice. Off by default
    # only because a fresh install has no trade history and would otherwise
    # block everything for a reason that looks like a bug; turn it on once the
    # ledger has data.
    enforce_promotion_evidence: bool = False

    # Enforcement is NOT optional on a live account (M29).
    #
    # The policy said "earn autonomy" and the code granted it anyway, which is
    # exactly the inconsistency governance exists to prevent. But turning the
    # flag on during the paper phase is self-defeating in a way worth naming:
    # the bar is 30 closed trades, paper is where those trades are supposed to
    # come from, and enforcing it there means nothing ever trades, so no
    # evidence is ever produced, so the bar is never met. Circular.
    #
    # Resolved by binding it to what is actually at stake rather than to a flag
    # someone has to remember. Paper collects the evidence; live requires it,
    # always, whatever the setting says. An operator can opt in early on paper;
    # nobody can opt out on live.
    @property
    def promotion_evidence_enforced(self) -> bool:
        return self.enforce_promotion_evidence or self.is_live

    # --- Order policy (M11) --------------------------------------------------
    # Long-only by default: a "sell" signal for a symbol with no holding is
    # dropped rather than opening a short. Strategies emit directional signals
    # continuously, so without this the blotter fills with sell orders for
    # things the account never held.
    allow_short_selling: bool = False

    # Cash floor that a buy may never eat into (spec M12). Two guarantees sit
    # on this: the account can never be leveraged (a buy's notional can never
    # exceed available cash - not configurable), and cash can never be fully
    # depleted. gt=0 is what makes the second one structural: the reserve is
    # tunable but cannot be set to zero, so it cannot be quietly switched off.
    min_cash_reserve: float = Field(default=1.0, gt=0)

    # --- Data pipeline (M2/M14) ----------------------------------------------
    # Absolute for the same reason as env_file above: the trade ledger and the
    # journals must not depend on the working directory of whoever launched the
    # application.
    data_dir: str = Field(default_factory=lambda: str(default_data_dir()))
    fred_series: tuple[str, ...] = _DEFAULT_FRED_SERIES

    # Daily-bar tickers bridged onto the bus as MacroEvent, so a Yahoo series
    # can fill a regime-engine column that only FRED could reach before
    # (2026-09-08). `^AXVI` is the S&P/ASX 200 VIX - measured 8 September 2026,
    # 129 daily closes with a last of 11.97, while the proposed `^AJOVIX` 404s.
    #
    # ⚠️ EMPTY BY DEFAULT. This reaches the network and feeds the engine that
    # sizes the book; opting in is an operator decision, not something a fresh
    # install starts doing on its own.
    bar_macro_series: tuple[str, ...] = ()

    # Which series fills the regime engine's `vix_level` column.
    #
    # ⚠️ THE DEFAULT DOES NOT MOVE, and that is deliberate rather than lazy.
    # `vix_level` led the raw feature spread at 85.1% in the 8 September live
    # fit; the matrix is standardised before hmmlearn sees it, so that is not
    # the bias it appears to be, but what fills this column ends up sizing the
    # book. Swapping the US VIX for the Australian one is the operator's call.
    #
    # ⚠️ AND NAMING IT IS NOT FEEDING IT. Pointing this at `^AXVI` without
    # adding `^AXVI` to `bar_macro_series` leaves the column at zero forever -
    # silently, because the engine fits happily on a flat feature. `preflight`
    # checks the pair and says so.
    regime_vix_series: str = "VIXCLS"

    # The level this application's VIX must exceed to count as a SHOCK.
    #
    # ⚠️ IT TRAVELS WITH THE SERIES, and that is why it is a setting rather than
    # a constant. Measured 8 September 2026: 25.0 is the 82.7nd percentile of
    # 9,266 VIXCLS readings - true on 17.3% of days, looser than the word
    # suggests but the source document's number. The S&P/ASX 200 VIX is a
    # QUIETER index: over the two years Yahoo serves, `^AXVI` has a median of
    # 11.52 and a 99th percentile of 18.47, and reaches 25.0 on 0.2% of ASX
    # days. Point the series at `^AXVI` and leave this at 25.0 and the SHOCK
    # regime is switched off, silently and permanently. Pre-flight warns.
    #
    # ⚠️ NO AUSTRALIAN DEFAULT IS OFFERED. The percentile translation gives
    # 13.13, drawn from two years that contain no crisis - a busy Tuesday, not a
    # shock. Calibrating a stress trigger on a sample with no stress in it is
    # the confident-number-from-the-wrong-data failure this project keeps
    # finding, so the number is left to whoever has better history.
    vix_shock_level: float = Field(default=25.0, gt=0)

    # "synthetic" = the seeded random walk every milestone up to M13 ran on.
    # "yfinance" = real (free, delayed, rate-limited) market data.
    #
    # Synthetic remains the default so the demo app and the test suite are
    # unchanged and offline by default. Nothing about a strategy's behaviour on
    # synthetic prices tells you anything about its behaviour on real ones.
    market_data_source: Literal["synthetic", "yfinance"] = "synthetic"
    # Company news for the advisory screen (M117). Defaults to "none":
    # news is third-party text and reaches a model, so it is opt-in rather
    # than something a fresh install starts doing on its own.
    #
    # M126: default flipped to "yfinance". The operator decision of 21 August
    # is that Yahoo is the single news source for now - IBKR measured ZERO
    # headlines for RIO.AX and NHF.AX over 90 days, listcorp refuses bots, and
    # ASX ComNews is licensed. Yahoo is not merely the lazy option here, it is
    # the only free one that returns anything on .AX at all.
    #
    # ⚠️ THE IBKR HALF OF THAT IS RETRACTED, MEASURED 4 SEPTEMBER 2026. The
    # account has EIGHT subscribed news providers (Briefing.com x2, Dow Jones
    # x6), and `reqHistoricalNews` over the same 90 days returns headlines for
    # RIO.AX and NHF.AX - the very symbols recorded as zero, NHF being the one
    # the two-source rule was abandoned over. The zero was a fact about how we
    # asked, not about IBKR: with no provider codes the query cannot return
    # anything. Same shape as `reqMarketDataType` defaulting to the real-time
    # tier - a measurement of what we GOT, written down as a property of the
    # broker.
    #
    # ⚠️ THIS DOES NOT MAKE `news_min_sources = 2` SAFE TO RESTORE. Eight
    # provider CODES are two PUBLISHERS, and one wire story appears on several
    # of them - "Albermarle Hires BHP's Ragnar Udd" came back under both DJ-RTA
    # and DJ-N on 3 September. Counting codes would report corroboration for a
    # single Dow Jones story, which is the syndication trap `data/news.py`
    # already warns about, and would leave the rule looking restored while being
    # weaker than the one it replaced. Yahoo AND Dow Jones is a real second
    # publisher; DJ-N and DJ-RTA are not.
    #
    # ⚠️ AND LICENSING IS UNRESOLVED. Dow Jones terms generally forbid storing
    # and redistributing headlines, and this application writes them into the
    # decision journal. Settle that against the actual subscription before
    # adding "ibkr" to the literal below.
    #
    # Opting IN by default does not weaken the injection stance: the two-source
    # rule still runs at the edge in `data/news.py`, the text still travels as
    # inert `news` rather than instruction, and `tests/safety/
    # test_prompt_injection_in_context_is_ignored.py` still guards the boundary.
    # What changes is only whether the fetch happens.
    news_source: Literal["none", "yfinance"] = "yfinance"

    # How many INDEPENDENT outlets must carry a story before it is shown to the
    # model at all.
    #
    # LOOSENED TO 1 on 21 August by operator decision, against a measurement.
    # The two-source rule was surfacing nothing on the symbols actually being
    # asked about: `data/news.py` records the reason - NHF's six items came
    # from ONE outlet, so nothing could corroborate them, and the binding limit
    # is Yahoo's coverage of ASX names rather than the threshold. A rule that
    # discards everything is not a strict rule, it is a silent one.
    #
    # WHAT THIS COSTS, stated plainly because the default is the weaker one:
    # at 1, a single planted story reaches the model, which is exactly what the
    # two-source rule existed to prevent. The defences that remain are the ones
    # that never depended on counting outlets - the text still travels as inert
    # `news` rather than as instruction, `drop_other_listings` still runs, and
    # tests/safety/test_prompt_injection_in_context_is_ignored.py still guards
    # the boundary. The screen also names the outlets behind every story, so a
    # single-source claim is visible as one rather than passing as corroborated.
    #
    # Set to 2 to restore the original rule. The primary-source exception is
    # unaffected either way: an exchange filing is the news, not a report about
    # it, and has never been held to this bar.
    news_min_sources: int = Field(default=1, ge=1)

    # Where company fundamentals come from (M18). "mock" is the seeded
    # generator every milestone up to M17 ran on; it answers every field for
    # every symbol, which is exactly why it must not be the thing a real
    # decision rests on. "yfinance" returns real figures and leaves genuinely
    # unavailable ones empty, so the fundamentals strategies abstain instead of
    # scoring an ETF on an invented return on equity.
    fundamentals_source: Literal["mock", "yfinance"] = "mock"

    # Fundamentals move quarterly, so a week-old figure is current. The cache
    # bounds how often an unofficial, rate-limited vendor is asked.
    fundamentals_cache_days: float = Field(default=7.0, gt=0)

    # Whether the feed and strategy engine follow market hours (M19). On real
    # data leaving them running around the clock means polling a rate-limited
    # vendor all night, emitting signals from the previous close, and tripping
    # the staleness rail within a minute of every close.
    #
    # Ignored on simulated prices, which have no trading hours: a demo app that
    # looks dead all weekend reads as a bug rather than a feature.
    session_follows_market_hours: bool = True
    session_poll_seconds: float = Field(default=20.0, gt=0)

    # How often the shared account poller re-reads the broker (M21). The retired broker
    # documents 200 requests a minute per account, read straight off the
    # X-Ratelimit-Limit response header; the Dashboard's own two-second timer
    # was spending sixty of them on repainting one tile. Five seconds costs
    # twelve a minute for account, balances and positions together.
    account_poll_seconds: float = Field(default=5.0, gt=0)

    # --- Walk-forward defaults (M19) -----------------------------------------
    # Window sizes for the Workbench's walk-forward panel, in daily bars.
    # Roughly six months in-sample against three months out-of-sample.
    walk_forward_in_sample_bars: int = Field(default=120, gt=0)
    walk_forward_out_sample_bars: int = Field(default=60, gt=0)

    # How much of the regime probability distribution must sit inside a
    # strategy's suitable regimes before it may trade (M27b).
    #
    # The gate used to read the single argmax label. On 30 July that label was
    # `high_vol` at 0.31 against `bull` at 0.29 - so a 0.02 difference between
    # the top two decided whether the only promoted strategy traded at all,
    # while 0.49 of the mass sat in regimes where it was eligible. Taking the
    # argmax of a nearly flat distribution and treating it as certainty threw
    # away the confidence the model had already computed.
    #
    # 0.5 means "more likely in than out". Note the consequence for an
    # uninformative classifier: with seven regimes and a flat distribution a
    # four-regime strategy sits at 0.57 and trades, a one-regime strategy at
    # 0.14 and does not. That is the intended direction - when the model knows
    # nothing, breadth of mandate decides, not an arbitrary argmax.
    regime_eligibility_mass: float = Field(default=0.5, gt=0.0, le=1.0)

    # Which columns the regime feature matrix carries, in order (Milestone C).
    #
    # ORDERED because the matrix is positional and the HMM is fitted on column
    # order: two runs whose lists differ only in order build different matrices
    # and are silently incomparable.
    #
    # ⚠️ THIS IS A SIZING INPUT. The regime label sets the exposure scalar. The
    # default is byte-identical to the six columns that shipped before this
    # setting existed, so nothing moves unless the list does.
    #
    # It exists so the ablation harness can make a feature absent by a Settings
    # value rather than a branch - the rule `ablation.py` states for rails, and
    # which records `if enabled(...)` guards in the decision path as REJECTED.
    #
    # ⚠️ `log_return` and `realized_vol` are NOT ordinary features and the
    # harness refuses to ablate them: `hmm_core` reads their state statistics
    # and `fusion` turns those into the z-scores that decide which fitted state
    # is called bull. Removing either would not drop a signal, it would rename
    # every label.
    # Spelled out rather than imported from `feature_matrix`: `config` is
    # imported almost everywhere and that module pulls numpy and pandas in
    # behind it. `test_the_default_is_todays_six_columns_unchanged` pins this
    # against `FEATURE_NAMES`, so drift is caught without buying the coupling -
    # the same trade the macro exposure anchor makes in `prompts.py`.
    regime_features: tuple[str, ...] = (
        "log_return",
        "realized_vol",
        "vix_level",
        "yield_curve_slope",
        "credit_spread",
        "breadth",
    )

    # Interval ticks are aggregated into OHLC bars over (M14), daily since
    # M27a.
    #
    # It was 60s, which meant swing's EMA20/EMA50 were 20 and 50 *minutes* and
    # the regime HMM's 60-bar fit window was one hour of market. Both were
    # specified in daily bars, and no strategy in this system had ever been
    # evaluated on the data it was designed for. The intraday feed keeps its
    # role for execution pricing, staleness and account state; it is no longer
    # the source of signal history.
    #
    # Viable only alongside the warm start (domain/warm_start.py): at this
    # interval an unseeded buffer needs ten weeks to fill an EMA50.
    bar_interval_seconds: float = Field(default=86_400.0, gt=0)

    # How often the real feed is polled. Yahoo is delayed by roughly 15 minutes
    # for most exchanges, so polling faster than this spends rate-limit budget
    # without producing newer prices.
    yfinance_poll_seconds: float = Field(default=60.0, gt=0)

    # How far behind the market the yfinance feed structurally is (M128).
    #
    # MEASURED on 21 August 2026 against the live vendor: the ASX opened at
    # 10:00 and the first intraday bars appeared at 10:22, with the 10:02 bar
    # visible at 10:22. Twenty minutes, near enough exactly - which is also what
    # IBKR publishes its own free ASX tier at.
    #
    # This is NOT a tolerance to be tuned. It is a claim about the vendor, and
    # `data_staleness_seconds` is measured beyond it. Setting it too high blinds
    # the staleness rail; too low and every symbol reads as permanently stale
    # and nothing signals at all.
    market_data_delay_seconds: float = Field(default=1200.0, ge=0)

    # --- AI advisory (M8) --------------------------------------------------
    anthropic_model: str = "claude-sonnet-5"
    # LM Studio's default port; still works with Ollama by pointing this at
    # Ollama's own OpenAI-compatible URL instead - LocalEngine is generic.
    local_llm_base_url: str = "http://localhost:1234/v1"
    local_llm_model: str = "local-model"
    ai_context_max_chars: int = Field(default=8_000, gt=0)
    ai_cost_budget_calls_per_day: int = Field(default=200, gt=0)

    # --- AI provider selection (M10) ----------------------------------------
    # Every AI request lands in one of two LLMRouter slots - "general" (regime
    # narrative, when not sensitive and within budget) or "sensitive" (any
    # request touching positions, an absolute privacy override). Each slot's
    # backing provider is independently selectable rather than a single
    # app-wide toggle, so the sensitive slot can stay local-only even if the
    # general slot uses Anthropic's cloud API.
    general_request_provider: Literal["anthropic", "local", "demo"] = "demo"
    sensitive_request_provider: Literal["local", "anthropic", "demo"] = "demo"

    # --- Market & watchlist (M10) --------------------------------------------
    market: Literal["ASX"] = "ASX"
    watchlist_category: Literal["curated", "etf", "megacap"] = "curated"
    # Plain comma-separated strings, not tuple[str, ...] fields: pydantic-settings
    # JSON-decodes any complex-typed env value before a field_validator ever runs,
    # so a human-editable comma-separated env value would fail to parse as JSON.
    # A plain str field sidesteps that entirely.
    watchlist_curated_asx: str = "STW.AX,BHP.AX,CBA.AX,CSL.AX"
    watchlist_max_symbols: int = Field(default=10, gt=0)
    watchlist_min_avg_volume: int = Field(default=100_000, ge=0)

    # --- Presentation (M11) ---------------------------------------------------
    # Caps how many order rows the blotter renders at once; the underlying
    # order history is never truncated, only the view.
    blotter_max_rows: int = Field(default=500, gt=0)

    # --- Logging -----------------------------------------------------------
    log_level: str = "INFO"

    @property
    def watchlist_curated_asx_tuple(self) -> tuple[str, ...]:
        return tuple(s.strip() for s in self.watchlist_curated_asx.split(",") if s.strip())

    @property
    def is_live(self) -> bool:
        return self.trading_mode == "live"

    @property
    def synthetic_demo_allowed(self) -> bool:
        return self.demo_mode and self.broker == "mock" and self.trading_mode == "paper"

    @property
    def autonomous_strategies_tuple(self) -> tuple[str, ...]:
        return tuple(s.strip() for s in self.autonomous_strategies.split(",") if s.strip())

    @property
    def deployed_strategies_tuple(self) -> tuple[str, ...]:
        return tuple(s.strip() for s in self.deployed_strategies.split(",") if s.strip())

    def entry_allow_list_set(self) -> set[str] | None:
        """Symbols the strategy may enter, or None for no restriction.

        None rather than an empty set, because the two mean opposite things
        downstream: an empty set would refuse every entry in the book, and a
        setting left at its default must never do that. Upper-cased, since
        every symbol elsewhere in the system is.
        """
        symbols = {s.strip().upper() for s in self.entry_allow_list.split(",") if s.strip()}
        return symbols or None

    @property
    def autonomy_enabled(self) -> bool:
        """Both conditions, never just the mode: autonomy in a live account
        requires an explicit second flag that ships False and has no Settings
        UI, so a live unattended session cannot be reached by configuration
        alone."""
        if self.execution_mode != "auto":
            return False
        if self.is_live and not self.allow_autonomous_live_trading:
            return False
        return True
