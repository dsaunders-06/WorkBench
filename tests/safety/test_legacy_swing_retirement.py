"""Retired legacy swing remains research-only and keeps its stored identity."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from qat.config import Settings
from qat.data.broker.adapter import Order, Position
from qat.data.broker.mock_broker import MockBroker
from qat.data.broker.simulated_broker import SimulatedBroker
from qat.domain.autonomy.gate import AccountState, AutonomyGate
from qat.domain.backtester import replay_session
from qat.domain.events import MarketDataEvent, OrderFilledEvent
from qat.domain.performance.reports import build_report
from qat.domain.performance.scorecard import build_scorecard
from qat.domain.performance.trades import ClosedTrade
from qat.domain.risk_engine.kill_switch import KillSwitch
from qat.domain.strategies.swing import SwingStrategy
from qat.preflight import Status, settings_checks
from qat.presentation import workbench
from qat.presentation.blotter import BlotterScreen
from qat.presentation.runtime import Runtime
from qat.presentation.settings import SettingsScreen

LABEL = "Legacy swing (research only)"
OPEN = datetime(2026, 7, 23, 11, tzinfo=ZoneInfo("Australia/Sydney"))
ACCOUNT = AccountState(100_000, 50_000, 0)


def settings(tmp_path, **changes):
    return Settings(_env_file=None, data_dir=str(tmp_path), **changes)


def runtime(tmp_path, **changes):
    return Runtime.build_demo(settings=settings(tmp_path, **changes), watchlist=("BHP.AX",))


def legacy_order(side="buy"):
    return Order(
        symbol="BHP.AX",
        side=side,
        quantity=10,
        order_id="legacy",
        status="pending_signoff",
        reference_price=100,
        strategy="swing",
    )


def test_startup_refuses_retired_name_but_deploys_other_valid_names(tmp_path, caplog):
    rt = runtime(tmp_path, deployed_strategies="swing,breakout")
    assert [s.name for s in rt.strategy_engine.strategies] == ["breakout"]
    assert any(
        r.levelname == "ERROR" and "swing" in r.message.lower() and "retired" in r.message.lower()
        for r in caplog.records
    )


def test_direct_live_engine_deploy_refuses_legacy_swing(tmp_path):
    rt = runtime(tmp_path, deployed_strategies="breakout")
    rt.strategy_engine.deploy(SwingStrategy())
    assert [s.name for s in rt.strategy_engine.strategies] == ["breakout"]


@pytest.mark.asyncio
async def test_legacy_workbench_backtest_and_walk_forward_are_research_only(tmp_path, qtbot):
    rt = runtime(tmp_path, ui_level="professional")
    screen = workbench.WorkbenchScreen(rt)
    qtbot.addWidget(screen)
    index = screen.strategy_picker.findText(LABEL)
    if index < 0:  # Exercise the old implementation too, before the label change.
        index = screen.strategy_picker.findText("swing")
    assert index >= 0
    screen.strategy_picker.setCurrentIndex(index)
    await screen._run_backtest()
    assert screen._last_result is not None
    await screen._run_walk_forward()
    assert screen.wf_table.rowCount() > 0, screen.wf_headline.text()
    assert not screen.deploy_button.isEnabled()
    screen._on_deploy_clicked()
    assert not rt.strategy_engine.strategies
    assert screen.strategy_picker.currentText() == LABEL


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_gate_without_research_permission_refuses_swing_in_auto(tmp_path, side):
    gate = AutonomyGate(
        settings(tmp_path, execution_mode="auto", autonomous_strategies="swing"), KillSwitch()
    )
    result = gate.evaluate(legacy_order(side), ACCOUNT, now=OPEN)
    assert not result.allowed
    assert "retired" in result.reason.lower()


def test_runtime_gate_refuses_configured_legacy_auto_permission(tmp_path):
    rt = runtime(tmp_path, execution_mode="auto", autonomous_strategies="swing")
    decision = rt.autonomy_gate.evaluate(legacy_order(), ACCOUNT, now=OPEN)
    assert not decision.allowed
    assert "retired" in decision.reason.lower()


def test_promotion_choices_exclude_legacy(tmp_path, qtbot):
    screen = SettingsScreen(runtime(tmp_path, autonomous_strategies="swing,breakout"))
    qtbot.addWidget(screen)
    offered = [
        screen._strategy_model.item(i).text() for i in range(screen._strategy_model.rowCount())
    ]
    assert "swing" not in offered
    assert "breakout" in offered
    assert screen.selected_strategies() == ["breakout"]


@pytest.mark.parametrize(
    ("mode", "names", "level"),
    [
        ("auto", "swing", Status.FAIL),
        ("auto", "swing,breakout", Status.WARN),
        ("recommend", "swing", Status.WARN),
    ],
)
def test_preflight_reports_retired_names_and_effective_autonomy(tmp_path, mode, names, level):
    checks = settings_checks(
        settings(
            tmp_path, execution_mode=mode, autonomous_strategies=names, deployed_strategies="swing"
        )
    )
    assert any(
        c.status == level and "swing" in c.detail.lower() and "retired" in c.detail.lower()
        for c in checks
    )


def trades():
    return [
        ClosedTrade(
            symbol="BHP.AX",
            strategy="swing",
            quantity=10,
            entry_price=100,
            exit_price=120,
            stop_price=95,
            opened_at=OPEN,
            closed_at=OPEN + timedelta(hours=1),
        )
        for _ in range(40)
    ]


def test_legacy_scorecard_is_historical_and_never_qualifies_another_strategy(tmp_path):
    cfg = settings(tmp_path, autonomous_strategies="swing")
    history = trades()
    card = build_scorecard("swing", history, cfg)
    assert card.stats.trade_count == 40
    assert card.strategy == "swing"
    assert not card.currently_promoted
    assert not card.eligible
    assert card.status == "historical"
    assert LABEL in card.summary_line()
    assert "trading unattended" not in card.summary_line()
    other = build_scorecard("breakout", history, cfg)
    assert other.stats.trade_count == 0
    assert not other.eligible


def test_report_labels_historical_strategy_without_mutating_key(tmp_path):
    history = trades()
    report = build_report("daily", "review", history, [], OPEN.date(), OPEN.date())
    assert set(report.by_strategy) == {"swing"}
    assert LABEL in report.to_markdown()
    assert all(trade.strategy == "swing" for trade in history)


@pytest.mark.asyncio
async def test_stale_legacy_deployment_does_not_attribute_unknown_entries(tmp_path):
    rt = runtime(tmp_path, deployed_strategies="swing")
    bridge = rt.signal_bridge
    assert bridge is not None
    for symbol, attribution in (("BHP.AX", None), ("CBA.AX", "swing")):
        await bridge._on_fill(
            OrderFilledEvent(
                order_id=symbol,
                symbol=symbol,
                side="buy",
                quantity=10,
                price=100,
                strategy=attribution,
                ts=OPEN,
            )
        )
    await bridge.reconcile_entry_strategies()
    entries = bridge.position_entries()
    assert entries["BHP.AX"].strategy is None
    assert entries["CBA.AX"].strategy == "swing"


@pytest.mark.asyncio
@pytest.mark.parametrize("attribution", ["authoritative_swing", "breakout", "swing", None])
async def test_generic_time_stop_excludes_methodology_only_at_threshold(
    tmp_path, attribution, caplog
):
    caplog.set_level("INFO")
    rt = runtime(tmp_path, time_stop_trading_days=30)
    bridge = rt.signal_bridge
    assert bridge is not None
    # 42 calendar days = exactly 30 weekdays; the previous day is below threshold.
    await bridge._on_fill(
        OrderFilledEvent(
            order_id="buy",
            symbol="BHP.AX",
            side="buy",
            quantity=10,
            price=100,
            strategy=attribution,
            ts=OPEN,
        )
    )
    rt.broker.positions = AsyncMock(return_value=[Position("BHP.AX", 10, 100)])
    rt.oms.submit_exit_order = AsyncMock()
    await bridge._on_market_data(
        MarketDataEvent(symbol="BHP.AX", price=100, volume=1, ts=OPEN + timedelta(days=41))
    )
    rt.oms.submit_exit_order.assert_not_awaited()
    await bridge._on_market_data(
        MarketDataEvent(symbol="BHP.AX", price=100, volume=1, ts=OPEN + timedelta(days=42))
    )
    if attribution == "authoritative_swing":
        await bridge._on_market_data(
            MarketDataEvent(symbol="BHP.AX", price=100, volume=1, ts=OPEN + timedelta(days=200))
        )
        rt.oms.submit_exit_order.assert_not_awaited()
    else:
        rt.oms.submit_exit_order.assert_awaited_once_with(
            "BHP.AX", quantity=10, price=100, reason="time_stop"
        )
        assert "backstop" in caplog.text.lower()


def test_replay_explicitly_grants_only_its_simulated_broker_permission(tmp_path, monkeypatch):
    passed = []
    original = replay_session.AutonomyGate

    def capture(*args, **kwargs):
        passed.append(kwargs.get("research_broker"))
        return original(*args, **kwargs)

    monkeypatch.setattr(replay_session, "AutonomyGate", capture)
    bars = pd.DataFrame(
        {"open": [100.0], "high": [102.0], "low": [98.0], "close": [101.0], "volume": [1000.0]},
        index=pd.date_range("2026-07-23", periods=1, tz="UTC"),
    )
    session = replay_session.ReplaySession(
        {"BHP.AX": bars},
        [SwingStrategy()],
        settings(tmp_path, execution_mode="auto", autonomous_strategies="swing"),
    )
    assert isinstance(session.broker, SimulatedBroker)
    assert passed == [session.broker]


def test_research_permission_refuses_non_simulated_broker(tmp_path):
    with pytest.raises(ValueError, match="simulated broker"):
        AutonomyGate(
            settings(tmp_path, execution_mode="auto", autonomous_strategies="swing"),
            KillSwitch(),
            research_broker=MockBroker(),
        )


def test_blotter_displays_legacy_label_without_changing_order(tmp_path, qtbot):
    rt = runtime(tmp_path)
    screen = BlotterScreen(rt)
    qtbot.addWidget(screen)
    order = legacy_order()
    screen._render([order])
    assert screen.orders_table.item(0, 8).text() == LABEL
    assert order.strategy == "swing"
