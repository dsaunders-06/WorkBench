"""Top-level window: mode banners + tabs for the nine screens.

Paper vs live must be unmistakable at all times (spec §K/§13.3) - the banner
is always visible and colour-coded, not something a screen can hide. M13 adds
a second banner on the same principle for execution mode, since "is anything
trading without me right now" is exactly as important to know at a glance, and
it updates live as the kill-switch trips rather than only at startup.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from qat.config import RETIRED_STRATEGY_NAMES
from qat.domain.events import KillSwitchEvent, MarketDataFeedEvent, RegimeHealthEvent
from qat.presentation import theme
from qat.presentation.ai_advisor import AiAdvisorScreen
from qat.presentation.blotter import BlotterScreen
from qat.presentation.cards_panel import RecommendationCardsPanel
from qat.presentation.dashboard import DashboardScreen
from qat.presentation.performance import PerformanceScreen
from qat.presentation.regime_monitor import RegimeMonitorScreen
from qat.presentation.risk_console import RiskConsoleScreen
from qat.presentation.runtime import Runtime
from qat.presentation.screener import ScreenerScreen
from qat.presentation.settings import SettingsScreen
from qat.presentation.workbench import WorkbenchScreen

# The banners, through the design system (M75). `theme.banner` was written for
# exactly these - "the mode and execution banners, which state the two facts
# that change what every other number on screen means" - and every literal
# below was already a theme primitive spelled out by hand.
#
# Colours are unchanged to the byte; only the padding moves, 6px to the 4px
# rhythm's 8px. That is the consolidation the scale exists for, and it is
# stated here rather than discovered later.
_PAPER_STYLE = theme.banner(theme.SUCCESS)
_LIVE_STYLE = theme.banner(theme.DANGER)

_RECOMMEND_STYLE = theme.banner(theme.ACCENT)
_AUTO_STYLE = theme.banner(theme.WARNING)
_HALTED_STYLE = theme.banner(theme.DANGER_STRONG)
# Amber, not the halt red: an outage is a condition to notice, a halt is a
# decision that was taken. Painting them identically would blur the two.
_FEED_DOWN_STYLE = theme.banner(theme.WARNING)


class MainWindow(QMainWindow):
    def __init__(self, runtime: Runtime) -> None:
        super().__init__()
        self.runtime = runtime
        settings = runtime.settings
        self.setWindowTitle("Quant Advisory Terminal")
        self.resize(1200, 800)

        central = QWidget()
        layout = QVBoxLayout(central)

        banner = QLabel(f"MODE: {settings.trading_mode.upper()}")
        banner.setStyleSheet(_LIVE_STYLE if settings.is_live else _PAPER_STYLE)
        layout.addWidget(banner)

        self._feed_down_reason: str | None = None
        # Driven by events only, never asserted at startup. The engine reports
        # itself the moment it processes a bar, so lighting this before the
        # first tick would warn on every launch - and a banner that always
        # warns is a banner nobody reads. A run that never receives a tick at
        # all is already covered by MARKET DATA DOWN, which outranks this.
        self._regime_down_reason: str | None = None
        self.execution_banner = QLabel()
        layout.addWidget(self.execution_banner)
        self._refresh_execution_banner()
        runtime.bus.subscribe(KillSwitchEvent, self._on_kill_switch)
        # Catches the paths that publish nothing - a staleness trip, and this
        # window's own Risk Console halting or resetting the switch.
        runtime.kill_switch.add_listener(self._refresh_execution_banner)
        runtime.bus.subscribe(MarketDataFeedEvent, self._on_feed_health)
        runtime.bus.subscribe(RegimeHealthEvent, self._on_regime_health)
        # Deploying from the Workbench must clear the banner immediately, not
        # at whatever the next unrelated repaint happens to be.
        runtime.strategy_engine.add_deployment_listener(self._refresh_execution_banner)

        tabs = QTabWidget()
        tabs.addTab(DashboardScreen(runtime), "Dashboard")
        tabs.addTab(WorkbenchScreen(runtime), "Strategy Workbench")
        tabs.addTab(RegimeMonitorScreen(runtime), "Regime Monitor")
        risk_console = RiskConsoleScreen(runtime)
        tabs.addTab(risk_console, "Risk Console")
        order_alert = QPushButton()
        order_alert.setStyleSheet(theme.banner(theme.WARNING))
        order_alert.clicked.connect(lambda: tabs.setCurrentWidget(risk_console))
        layout.addWidget(order_alert)

        def refresh_order_alert() -> None:
            oms = runtime.oms
            alerts = oms.duplicate_stop_alerts()
            warning = oms.duplicate_stops.journal_error or oms.resting_orders_read_error
            names = ", ".join(alert.symbol for alert in alerts)
            text = f"Protective stops need review · {names}" if alerts else warning or ""
            order_alert.setText(text)
            order_alert.setVisible(bool(text))

        self._order_alert_timer = QTimer(self)
        self._order_alert_timer.timeout.connect(refresh_order_alert)
        self._order_alert_timer.start(2000)
        refresh_order_alert()
        tabs.addTab(AiAdvisorScreen(runtime), "AI Advisor")
        tabs.addTab(BlotterScreen(runtime), "Order Blotter")
        shadow_runner = getattr(runtime, "shadow_runner", None)
        cards_panel = RecommendationCardsPanel(
            None if shadow_runner is not None else getattr(runtime, "recommendation_service", None),
            operator_name=lambda: runtime.settings.operator_name,
            read_only=shadow_runner is not None,
        )
        if shadow_runner is not None:
            cards_panel.set_cards(shadow_runner.cards)
            self._shadow_refresh = QTimer(self)
            self._shadow_refresh.setInterval(30_000)
            self._shadow_refresh.timeout.connect(lambda: cards_panel.set_cards(shadow_runner.cards))
            self._shadow_refresh.start()
        tabs.addTab(cards_panel, "Recommendation Cards")
        tabs.addTab(ScreenerScreen(runtime), "Screener")
        tabs.addTab(PerformanceScreen(runtime), "Performance")
        self.settings_screen = SettingsScreen(runtime)
        tabs.addTab(self.settings_screen, "Settings")
        layout.addWidget(tabs)

        self.setCentralWidget(central)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt's name
        """Do not throw away settings the operator changed but did not save (M55).

        Every field on the Settings screen is restart-required, which makes an
        unsaved edit invisible twice over: it did not take effect, and nothing
        on screen says so. An operator can change a risk limit, close the
        window, restart, and reasonably believe the new limit is live.

        Three answers rather than two. Save/Discard alone forces a decision the
        operator may not be ready to make, and is how unsaved work gets thrown
        away by someone who only meant to stop the prompt.
        """
        changed = self.settings_screen.unsaved_changes()
        if not changed:
            super().closeEvent(event)
            return

        names = ", ".join(changed[:6])
        more = f", and {len(changed) - 6} more" if len(changed) > 6 else ""
        answer = QMessageBox.question(
            self,
            "Save settings before closing?",
            f"{len(changed)} unsaved change(s) on the Settings screen:\n\n{names}{more}.\n\n"
            "These take effect at the next launch. Closing without saving discards them.",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            event.ignore()
            return
        if answer == QMessageBox.StandardButton.Save:
            self.settings_screen.save_now()
        super().closeEvent(event)

    async def _on_kill_switch(self, event: KillSwitchEvent) -> None:
        # The reason comes from the event, not from KillSwitch.reason: both
        # this and KillSwitchEngine subscribe to the same event and the bus
        # runs handlers concurrently, so reading shared state here would be a
        # race on whether the engine had tripped the switch yet.
        self._refresh_execution_banner(halt_reason=event.reason)

    async def _on_feed_health(self, event: MarketDataFeedEvent) -> None:
        """A dead feed has to be as visible as a halt.

        The first unattended session ran six hours with no market data while
        this banner read AUTO-TRADE ACTIVE. Nothing was trading - no ticks
        means no signals - but the screen asserted the opposite of the truth,
        which is the failure the banner exists to prevent.
        """
        self._feed_down_reason = None if event.healthy else event.reason
        self._refresh_execution_banner()

    async def _on_regime_health(self, event: RegimeHealthEvent) -> None:
        """A classifier that has stopped must not look like one that agrees.

        StrategyEngine falls open to its default regime, so a dead engine keeps
        the application trading with the regime gate silently disabled. On
        28 July the HMM crashed on every fit and nothing on screen changed.
        """
        self._regime_down_reason = None if event.healthy else event.reason
        self._refresh_execution_banner()

    def _refresh_execution_banner(self, halt_reason: str | None = None) -> None:
        """Three states, never two: off, active, and halted-with-a-reason.

        Collapsing "halted" into "off" would be the dangerous simplification -
        an operator needs to be able to tell "I turned this off" from "it
        stopped itself, and here is why".
        """
        settings = self.runtime.settings

        if halt_reason or self.runtime.kill_switch.tripped:
            reason = halt_reason or self.runtime.kill_switch.reason or "unknown reason"
            self.execution_banner.setText(f"EXECUTION HALTED - KILL-SWITCH: {reason}")
            self.execution_banner.setStyleSheet(_HALTED_STYLE)
            return

        if self._feed_down_reason:
            self.execution_banner.setText(f"MARKET DATA DOWN - {self._feed_down_reason}")
            self.execution_banner.setStyleSheet(_FEED_DOWN_STYLE)
            return

        # Ranked below both: a halt needs a human and an outage may clear,
        # where a dead classifier means the app is still trading normally and
        # the regime gate simply is not gating. Least urgent of the three, and
        # the easiest to never notice - which is why it is on the banner.
        if self._regime_down_reason:
            self.execution_banner.setText(
                f"REGIME ENGINE DOWN - {self._regime_down_reason}; strategies gated on the "
                f"{self.runtime.strategy_engine.default_regime.value} default"
            )
            self.execution_banner.setStyleSheet(_FEED_DOWN_STYLE)
            return

        # Nothing deployed means no signal can be produced by any path, so a
        # banner promising that orders will self-sign is promising something
        # that cannot happen. The overnight session of 30 July ran to a flat
        # account under AUTO-TRADE ACTIVE, and the record could not afterwards
        # distinguish "gated off by the regime" from "nothing was ever
        # deployed". Stated here rather than as a separate banner rank,
        # because an empty set is the designed startup state (spec §K) and
        # only becomes a contradiction when the banner over-claims.
        if not self.runtime.strategy_engine.strategies:
            self.execution_banner.setText(
                "NO STRATEGY DEPLOYED - nothing can trade until one is deployed from the "
                "Strategy Workbench"
            )
            self.execution_banner.setStyleSheet(_FEED_DOWN_STYLE)
            return

        if settings.autonomy_enabled:
            promoted = (
                ", ".join(
                    n
                    for n in settings.autonomous_strategies_tuple
                    if n not in RETIRED_STRATEGY_NAMES
                )
                or "none promoted"
            )
            self.execution_banner.setText(
                f"EXECUTION: AUTO-TRADE ACTIVE - orders self-sign ({promoted})"
            )
            self.execution_banner.setStyleSheet(_AUTO_STYLE)
            return

        self.execution_banner.setText("EXECUTION: RECOMMEND - every order awaits your sign-off")
        self.execution_banner.setStyleSheet(_RECOMMEND_STYLE)
