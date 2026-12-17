"""Phase 4 halt policy characterisations at the actual OMS and adapter seams."""

from copy import deepcopy
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from qat.domain.decision_journal import DecisionJournal
from qat.domain.oms.exit_recovery import ExitRecovery, ExitRecoveryStore
from qat.domain.risk_engine.kill_switch import ExecutionReconciliationHold
from tests.data.broker import test_ib_gtc_renewal as renewal_fixtures
from tests.safety import test_duplicate_stop_resolution as duplicate_fixtures
from tests.safety import test_exit_recovery as exit_fixtures


def _latch_unverified_hold(oms, symbol):
    now = oms._now().isoformat()
    hold = ExecutionReconciliationHold(
        symbol=symbol,
        acknowledged_buys={"acknowledged-order": (5, 5)},
        known_quantities={},
        since=now,
        rebased_at=now,
        observed_at=now,
        difference=5,
    )
    oms.kill_switch.require_execution_reconciliation(hold)
    assert oms.kill_switch.tripped
    assert oms.kill_switch.execution_holds == (hold,)
    assert oms.kill_switch.reset_blocking_reason is not None


def _halt_state(switch):
    return (
        switch.tripped,
        switch.reason,
        deepcopy(switch.execution_holds),
        switch.reset_blocking_reason,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("execution_hold", [False, True], ids=["halt", "execution-hold"])
async def test_confirmed_manual_binding_preserves_halt(tmp_path, execution_hold):
    """P4-06, path E: DS permits confirmed manual binding throughout a halt."""
    oms, broker = duplicate_fixtures.make_oms(tmp_path)
    existing = replace(duplicate_fixtures.stop(22), owner_client_id=0, broker_order_id=0)
    extra = replace(
        duplicate_fixtures.stop(33),
        owner_client_id=0,
        broker_order_id=0,
        symbol="BBB.AX",
        con_id=456,
    )
    broker.orders = [duplicate_fixtures.stop(11), existing, extra]

    async def preview():
        return tuple(order for order in broker.orders if not order.broker_order_id)

    async def bind(approved, authorize):
        assert approved == await preview()
        authorize()
        return tuple(replace(order, broker_order_id=-order.perm_id) for order in approved)

    broker.preview_manual_binding = preview
    broker.bind_manual_orders = AsyncMock(side_effect=bind)
    alert = await duplicate_fixtures.alert_for(oms)
    shown = await oms.preview_manual_stop_binding(alert)
    assert {row.perm_id for row in shown} == {22, 33}
    assert not duplicate_fixtures.audit(tmp_path)

    if execution_hold:
        _latch_unverified_hold(oms, alert.symbol)
    else:
        oms.kill_switch.trip("DS halt")
        assert oms.kill_switch.tripped
        assert oms.kill_switch.reason == "DS halt"
    before = _halt_state(oms.kill_switch)

    message = await oms.confirm_manual_stop_binding(alert, shown, operator="DS")

    assert message == "Manual orders were bound. Review the updated alert before any cancellation."
    broker.bind_manual_orders.assert_awaited_once()
    assert broker.bind_manual_orders.await_args.args[0] == shown
    assert broker.sent == []
    rows = duplicate_fixtures.audit(tmp_path)
    assert [row["result"] for row in rows] == ["binding-authorized", "binding-confirmed"]
    assert {row["perm_id"] for row in rows[-1]["after"]} == {22, 33}
    assert _halt_state(oms.kill_switch) == before


@pytest.mark.asyncio
async def test_approved_gtc_renewal_amends_stop_without_kill_switch_input(tmp_path):
    """P4-06, path H: DS permits approved GTC renewal while halted.

    The adapter has no kill-switch input by design.
    The named operator and exact plan hash are the approval gate DS chose.
    """
    adapter = renewal_fixtures._adapter(
        tmp_path,
        [
            [renewal_fixtures._trade("20261231")],
            [renewal_fixtures._trade("20261231")],
            [renewal_fixtures._trade("20270331")],
        ],
    )
    plan = await adapter.plan_gtc_renewal("BHP.AX")
    renewed = await adapter.apply_approved_gtc_renewal(
        plan, approved_plan_sha256=plan.digest, operator="Alice Example"
    )

    adapter.modify_order.assert_awaited_once_with(plan.order_id, stop_price=plan.stop_price)
    adapter.cancel_order.assert_not_awaited()
    assert renewed.order_id == plan.order_id
    assert renewed.stop_price == plan.stop_price
    assert renewed.quantity == plan.quantity
    assert renewed.auto_cancel_date.isoformat() == "2027-03-31"


@pytest.mark.asyncio
async def test_captured_stop_restoration_proceeds_with_unverified_hold(tmp_path):
    """P4-07, path I: a captured protective stop may be restored during an unverified hold."""
    broker = exit_fixtures.ExitBroker()
    broker.legs.clear()
    ExitRecoveryStore(tmp_path / "exit_recovery.json").put(ExitRecovery("AAA", 100, 90))
    oms = exit_fixtures.make_oms(broker, tmp_path)
    _latch_unverified_hold(oms, "AAA")
    before = _halt_state(oms.kill_switch)

    await oms.recover_exit_protection()

    assert len(broker.sent) == 1
    restored = broker.sent[0]
    assert restored.status == "transmitted"
    assert restored.is_protective_stop
    assert restored.symbol == "AAA"
    assert restored.quantity == 100
    assert restored.stop_price == 90
    assert ExitRecoveryStore(tmp_path / "exit_recovery.json").plans["AAA"].stage == "working"
    assert _halt_state(oms.kill_switch) == before


@pytest.mark.asyncio
async def test_ordinary_protective_rearm_is_refused_with_unverified_hold(tmp_path):
    """P4-07, path K: ordinary re-arm sign-off is blocked and journalled during a hold."""
    broker = exit_fixtures.ExitBroker()
    broker.legs.clear()
    oms = exit_fixtures.make_oms(broker, tmp_path)
    oms.journal = DecisionJournal(tmp_path)
    order = await oms.submit_protective_stop("AAA", 100, 90)
    assert order.status == "pending_signoff"
    _latch_unverified_hold(oms, "AAA")
    before = _halt_state(oms.kill_switch)

    refused = await oms.sign_off(order.order_id, "DS")

    assert refused.status == "rejected"
    assert broker.sent == []
    decisions = [
        row
        for row in oms.journal.entries()
        if row["order_id"] == order.order_id and row["outcome"] == "rejected"
    ]
    assert len(decisions) == 1
    assert "kill-switch tripped" in decisions[0]["reason"]
    assert _halt_state(oms.kill_switch) == before


@pytest.mark.asyncio
async def test_selected_protective_cancellation_preserves_unverified_hold(tmp_path):
    """P4-07, path D: a confirmed selected cancellation leaves the execution hold intact."""
    oms, broker = duplicate_fixtures.make_oms(tmp_path)
    alert = await duplicate_fixtures.alert_for(oms)
    _latch_unverified_hold(oms, alert.symbol)
    before = _halt_state(oms.kill_switch)
    broker.events.clear()

    message = await oms.resolve_duplicate_stop(
        alert, operator="DS", cancel_perm_id=22, keep_perm_id=11
    )

    assert broker.events[:3] == ["orders", "positions", "cancel"]
    assert broker.sent == [22]
    assert [order.perm_id for order in broker.orders] == [11]
    assert "confirmed" in message.lower()
    assert duplicate_fixtures.audit(tmp_path)[-1]["result"] == "confirmed"
    assert _halt_state(oms.kill_switch) == before


@pytest.mark.asyncio
async def test_generic_transmitted_order_cancel_calls_broker_while_halted(tmp_path):
    """P4-07, path B: generic OMS.cancel_order has no production caller.

    Its removal or guarding is Phase 5.
    """
    broker = exit_fixtures.ExitBroker()
    broker.legs.clear()
    oms = exit_fixtures.make_oms(broker, tmp_path)
    order = await oms.submit_protective_stop("AAA", 100, 90)
    transmitted = await oms.sign_off(order.order_id, "DS")
    assert transmitted.status == "transmitted"
    assert broker.cancelled == []
    oms.kill_switch.trip("DS halt")
    before = _halt_state(oms.kill_switch)

    cancelled = await oms.cancel_order(order.order_id)

    assert broker.cancelled == [order.order_id]
    assert cancelled.status == "cancelled"
    assert _halt_state(oms.kill_switch) == before
