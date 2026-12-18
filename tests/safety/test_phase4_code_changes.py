"""P4-02 to P4-05 regression tests at the approved offline boundaries."""

import logging
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from qat.config import Settings
from qat.data.broker.adapter import Order, Position
from qat.data.broker.ib_adapter import IBAdapter
from qat.domain.bus import EventBus
from qat.domain.oms.oms import OMS
from qat.domain.risk_engine.engine import RiskEngine
from qat.domain.risk_engine.kill_switch import KillSwitch
from tests.domain.corporate_actions import test_monitor as corporate
from tests.domain.oms import test_resting_order_reconciliation as resting
from tests.safety import test_exit_recovery as recovery


@pytest.mark.asyncio
@pytest.mark.parametrize("halt", ["clear", "manual", "execution"])
async def test_orphan_sweep_retains_detection_but_refuses_halted_cancels(tmp_path, caplog, halt):
    broker = resting._Broker([resting._order(1)], [Position("TNE.AX", 0, 0)])
    # The existing helper always creates STP; use a limit orphan to avoid the
    # independent duplicate-stop resolution route.
    broker._orders = [replace(broker._orders[0], order_type="LMT")]
    settings = Settings(_env_file=None, data_dir=str(tmp_path), resting_order_cancel_enabled=True)
    switch = KillSwitch()
    bus = EventBus()
    oms = OMS(broker, RiskEngine(bus, switch, settings=settings), switch, settings=settings)
    if halt == "manual":
        switch.trip("DS halt")
    if halt == "execution":
        recovery.latch_execution_hold(oms)
        assert switch.reset_blocking_reason is not None
    with caplog.at_level(logging.ERROR):
        found = await oms.check_resting_orders()
    assert len(found) == 1
    assert oms.resting_order_anomalies.is_quarantined("TNE.AX")
    assert broker.cancelled == (["1"] if halt == "clear" else [])
    if halt != "clear":
        assert "trading is halted" in caplog.text
        assert "TNE.AX" in caplog.text
        assert "1" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("halted", [False, True])
async def test_corporate_stop_repricing_respects_halt(tmp_path, caplog, halted):
    broker, monitor, oms = corporate._monitor(tmp_path, "act")
    if halted:
        oms.kill_switch.trip("DS halt")
    with caplog.at_level(logging.WARNING):
        await monitor.refresh()
    assert broker.modified == ([] if halted else [("34ffd4cd", {"stop_price": 36.34})])
    if halted:
        assert "trading is halted" in caplog.text
        assert "72.68" in caplog.text and "36.34" in caplog.text


@pytest.mark.parametrize("client_id", [0, -1])
def test_normal_settings_refuse_nonpositive_client_id(client_id):
    with pytest.raises(ValidationError, match="client 0 lets IBKR bind manual TWS orders"):
        Settings(_env_file=None, ibkr_client_id=client_id)


@pytest.mark.parametrize("client_id", [1, 99])
def test_normal_settings_accept_positive_client_id(client_id):
    assert Settings(_env_file=None, ibkr_client_id=client_id).ibkr_client_id == client_id


def test_scoped_binding_can_copy_client_zero_without_validation():
    settings = Settings(_env_file=None, ibkr_client_id=1)
    assert settings.model_copy(update={"ibkr_client_id": 0}).ibkr_client_id == 0


def _cancel_adapter(tmp_path):
    settings = Settings(_env_file=None, data_dir=str(tmp_path))
    client = SimpleNamespace(cancelOrder=Mock())
    adapter = IBAdapter(client, EventBus(), settings=settings)
    order = Order("BHP.AX", "sell", 10, "exit-stop", status="transmitted")
    legs = [SimpleNamespace(orderId=11), SimpleNamespace(orderId=22)]
    adapter._orders[order.order_id] = order
    adapter._ib_groups[order.order_id] = legs
    return adapter, client, order, legs


@pytest.mark.asyncio
@pytest.mark.parametrize("after_first", [False, True])
async def test_adapter_stops_before_each_group_cancel(tmp_path, after_first):
    from qat.data.broker.ib_adapter import CancelRefusedWhileHaltedError

    adapter, client, order, legs = _cancel_adapter(tmp_path)
    adapter.set_cancel_halt_guard(
        lambda: bool(client.cancelOrder.call_count) if after_first else True
    )
    with pytest.raises(CancelRefusedWhileHaltedError) as caught:
        await adapter.cancel_order(order.order_id)
    assert client.cancelOrder.call_count == (1 if after_first else 0)
    assert caught.value.order_id == order.order_id
    assert caught.value.sent_leg_ids == (("11",) if after_first else ())
    assert order.status == "transmitted"
    if after_first:
        client.cancelOrder.assert_called_once_with(legs[0])


@pytest.mark.asyncio
async def test_adapter_refuses_survivor_retry_when_halt_arrives(tmp_path):
    from qat.data.broker.ib_adapter import CancelRefusedWhileHaltedError

    adapter, client, order, legs = _cancel_adapter(tmp_path)
    client.openTrades = lambda: []
    halted = False

    async def survivors(group, read):
        nonlocal halted
        halted = True
        return [SimpleNamespace(order=legs[0])]

    adapter._legs_still_working = survivors
    adapter.set_cancel_halt_guard(lambda: halted)
    with pytest.raises(CancelRefusedWhileHaltedError) as caught:
        await adapter.cancel_order(order.order_id)
    assert client.cancelOrder.call_count == 2
    assert caught.value.sent_leg_ids == ("11", "22")
    assert order.status == "transmitted"


@pytest.mark.asyncio
async def test_adapter_without_guard_preserves_group_cancel(tmp_path):
    adapter, client, order, legs = _cancel_adapter(tmp_path)
    result = await adapter.cancel_order(order.order_id)
    assert [call.args[0] for call in client.cancelOrder.call_args_list] == legs
    assert result.status == "cancelled"


@pytest.mark.asyncio
async def test_exit_guard_refusal_rejects_exit_and_restores_captured_stop(tmp_path):
    from qat.data.broker.ib_adapter import CancelRefusedWhileHaltedError

    broker = recovery.ExitBroker()
    oms = recovery.make_oms(broker, tmp_path)

    async def refuse(order_id):
        oms.kill_switch.trip("halt at broker boundary")
        # Simulate a target cancellation whose OCA partner has also gone.
        broker.legs.clear()
        raise CancelRefusedWhileHaltedError(order_id, ("target",))

    broker.cancel_order = refuse
    order = await oms.submit_exit_order("AAA", 100, 100)
    result = await oms.sign_off(order.order_id, "DS")
    assert result.status == "rejected"
    assert len(broker.sent) == 1
    assert broker.sent[0].is_protective_stop
    assert broker.sent[0].stop_price == 90
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_runtime_wiring_reads_current_kill_switch(tmp_path):
    from qat.data.broker.ib_adapter import CancelRefusedWhileHaltedError
    from qat.presentation.runtime import _wire_cancel_halt_guard

    adapter, client, order, legs = _cancel_adapter(tmp_path)
    switch = KillSwitch()
    _wire_cancel_halt_guard(adapter, switch)
    switch.trip("DS halt")
    with pytest.raises(CancelRefusedWhileHaltedError):
        await adapter.cancel_order(order.order_id)
    client.cancelOrder.assert_not_called()
    assert switch.reset("DS")
    assert (await adapter.cancel_order(order.order_id)).status == "cancelled"
    assert client.cancelOrder.call_count == 2
