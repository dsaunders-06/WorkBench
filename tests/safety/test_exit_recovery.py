"""Failure injection for the protective-stop handoff, using the real OMS."""

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import date

import pytest
from ib_async import StartupFetch, StartupFetchALL

from qat.config import Settings
from qat.data.broker.adapter import Order, Position, RestingOrder
from qat.data.broker.ib_adapter import IBAdapter
from qat.data.broker.mock_broker import MockBroker
from qat.data.broker.pending_legs import leg_order_ref
from qat.domain.bus import EventBus
from qat.domain.decision_journal import DecisionJournal, JournalEntry
from qat.domain.oms.exit_recovery import ExitRecovery, ExitRecoveryStore
from qat.domain.oms.oms import OMS
from qat.domain.risk_engine.engine import RiskEngine
from qat.domain.risk_engine.kill_switch import ExecutionReconciliationHold, KillSwitch


class ExitBroker(MockBroker):
    def __init__(self):
        super().__init__(seed=1)
        self._positions["AAA"] = Position("AAA", 100.0, 100.0)
        self.legs = [
            RestingOrder(
                "AAA", "stop", "sell", "STP", 100.0, "Submitted", stop_price=90.0, tif="GTC"
            ),
            RestingOrder(
                "AAA", "target", "sell", "LMT", 100.0, "Submitted", limit_price=120.0, tif="GTC"
            ),
        ]
        self.cancelled = []
        self.sent = []
        self.market_result = "rejected"
        self.pending_target = False
        self.halt_on_cancel = None
        self.on_cancel = None
        self.completed = []

    async def open_orders(self):
        return list(self.legs)

    async def completed_orders(self):
        return list(self.completed)

    async def cancel_order(self, order_id):
        if self.on_cancel:
            self.on_cancel()
        self.cancelled.append(order_id)
        if self.pending_target and order_id == "target":
            self.legs = [
                replace(leg, status="PendingCancel") if leg.order_id == order_id else leg
                for leg in self.legs
            ]
        else:
            self.completed.extend(
                replace(leg, status="Cancelled") for leg in self.legs if leg.order_id == order_id
            )
            self.legs = [leg for leg in self.legs if leg.order_id != order_id]
        if self.halt_on_cancel:
            self.halt_on_cancel.trip("halt during cancellation")
        return Order("AAA", "sell", 100.0, order_id, status="cancelled")

    async def place_order(self, order):
        self.sent.append(order)
        if order.is_protective_stop:
            order.status = "transmitted"
            self.legs.append(
                RestingOrder(
                    order.symbol,
                    order.order_id,
                    "sell",
                    "STP",
                    order.quantity,
                    "Submitted",
                    stop_price=order.stop_price,
                    tif="GTC",
                )
            )
            return order
        if self.market_result == "uncertain":
            raise TimeoutError("acknowledgement lost")
        order.status = self.market_result
        if self.market_result == "transmitted":
            self.legs.append(
                RestingOrder("AAA", order.order_id, "sell", "MKT", order.quantity, "Submitted")
            )
        return order


def make_oms(broker, tmp_path, switch=None):
    settings = Settings(_env_file=None, data_dir=str(tmp_path))
    bus = EventBus()
    switch = switch or KillSwitch()
    return OMS(
        broker,
        RiskEngine(bus, switch, settings=settings),
        switch,
        bus=bus,
        settings=settings,
    )


def latch_execution_hold(oms):
    now = oms._now().isoformat()
    oms.kill_switch.require_execution_reconciliation(
        ExecutionReconciliationHold(
            symbol="AAA",
            acknowledged_buys={"acknowledged-order": (5, 5)},
            known_quantities={},
            since=now,
            rebased_at=now,
            observed_at=now,
            difference=5,
        )
    )


def make_watchdog_oms(broker, tmp_path, *, allow_restoration=True):
    settings = Settings(_env_file=None, data_dir=str(tmp_path), operator_name="DS")
    bus = EventBus()
    switch = KillSwitch()
    journal = DecisionJournal(tmp_path)
    journal.record(JournalEntry("entry-1", "AAA", "buy", "signed_off", "entry", entity_name="DS"))
    (tmp_path / "open_position_entries.json").write_text(
        json.dumps(
            {
                "AAA": {
                    "order_id": "entry-1",
                    "quantity": 100,
                    "stop_price": 90.0,
                    "opened_at": "2026-10-20T10:30:00+11:00",
                }
            }
        ),
        encoding="utf-8",
    )
    broker.owns_resting_order = lambda order: bool(order.order_ref and order.perm_id)

    async def no_pending(symbol):
        return None

    broker.pending_identity_reason = no_pending
    broker.last_owned_protection = lambda symbol: {
        "order_id": "999",
        "order_ref": "qat-stop-ref",
        "stop_price": 90.0,
        "seen_at": "2026-10-20T10:31:00+11:00",
    }
    broker.completed = [RestingOrder("AAA", "0", "sell", "STP", 100, "Cancelled", perm_id=999)]
    return OMS(
        broker,
        RiskEngine(bus, switch, settings=settings),
        switch,
        bus=bus,
        settings=settings,
        journal=journal,
        **({"allow_watchdog_restoration": True} if allow_restoration else {}),
    )


def write_approved_card_legs(tmp_path, legs):
    (tmp_path / "approved_protection_legs.json").write_text(
        json.dumps({"AAA": {"entry_order_id": "entry-1", "legs": legs}}), encoding="utf-8"
    )


@pytest.mark.asyncio
async def test_watchdog_restores_once_after_two_empty_broker_reads(tmp_path):
    broker = ExitBroker()
    broker.legs = []
    oms = make_watchdog_oms(broker, tmp_path)

    await oms.watch_protection()

    assert len(broker.sent) == 1
    assert broker.sent[0].is_protective_stop
    assert broker.sent[0].quantity == 100
    assert broker.sent[0].stop_price == 90.0
    assert oms._exit_recovery is not None
    plan = oms._exit_recovery.plans["AAA"]
    assert (plan.approval_order_id, plan.approval_operator) == ("entry-1", "DS")
    assert any(
        "DS restoration under entry approval entry-1" in row["entity_name"]
        for row in oms.journal.entries()
        if row["outcome"] == "signed_off"
    )
    await oms.watch_protection()
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_watchdog_pending_cancel_alerts_and_never_rearms(tmp_path):
    broker = ExitBroker()
    broker.legs = [replace(broker.legs[0], status="PendingCancel")]
    oms = make_watchdog_oms(broker, tmp_path)

    await oms.watch_protection()

    assert broker.sent == []
    assert oms.kill_switch.tripped
    assert "AAA" in oms.protection_warnings()[0]


@pytest.mark.asyncio
async def test_watchdog_never_restores_a_looser_entry_stop_after_tightening(tmp_path):
    broker = ExitBroker()
    broker.legs = []
    oms = make_watchdog_oms(broker, tmp_path)
    broker.last_owned_protection = lambda symbol: {
        "order_id": "999",
        "order_ref": "qat-stop-ref",
        "stop_price": 95.0,
        "seen_at": "2026-10-20T10:31:00+11:00",
    }

    await oms.watch_protection()

    assert broker.sent == []
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_watchdog_waits_when_missing_stop_has_no_terminal_broker_evidence(tmp_path):
    broker = ExitBroker()
    broker.legs = []
    oms = make_watchdog_oms(broker, tmp_path)
    broker.completed = []

    await oms.watch_protection()

    assert broker.sent == []
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_watchdog_second_read_catches_new_pending_cancel_before_transmission(tmp_path):
    class ChangingBook(ExitBroker):
        def __init__(self):
            super().__init__()
            self.legs = []
            self.reads = 0

        async def open_orders(self):
            self.reads += 1
            if self.reads >= 2:
                return [
                    RestingOrder(
                        "AAA",
                        "999",
                        "sell",
                        "STP",
                        100,
                        "PendingCancel",
                        stop_price=90.0,
                        perm_id=999,
                    )
                ]
            return []

    broker = ChangingBook()
    oms = make_watchdog_oms(broker, tmp_path)
    await oms.watch_protection()

    assert broker.reads >= 2
    assert broker.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_role", ["runner", "banked"])
async def test_watchdog_restores_only_the_missing_card_leg(tmp_path, missing_role):
    class TwoLegBroker(ExitBroker):
        async def place_order(self, order):
            self.sent.append(order)
            order.status = "transmitted"
            self.legs.append(
                RestingOrder(
                    "AAA",
                    "new-stop",
                    "sell",
                    "STP",
                    order.quantity,
                    "Submitted",
                    stop_price=order.stop_price,
                    perm_id=2002,
                    order_ref=leg_order_ref(order.order_id, "primary"),
                    oca_group=order.oca_group,
                    tif="GTC",
                    oca_type=1 if order.oca_group else 0,
                )
            )
            return order

    broker = TwoLegBroker()
    original_banked = RestingOrder(
        "AAA",
        "banked",
        "sell",
        "STP",
        50,
        "Submitted",
        stop_price=90,
        perm_id=1000,
        order_ref="banked-ref",
        oca_group="BANKED",
        tif="GTC",
        oca_type=1,
    )
    original_runner = RestingOrder(
        "AAA",
        "runner",
        "sell",
        "STP",
        50,
        "Submitted",
        stop_price=90,
        perm_id=1001,
        order_ref="runner-ref",
        tif="GTC",
    )
    target = RestingOrder(
        "AAA",
        "target",
        "sell",
        "LMT",
        50,
        "Submitted",
        limit_price=120,
        perm_id=1003,
        order_ref="target-ref",
        oca_group="BANKED",
        tif="GTC",
        oca_type=1,
    )
    broker.legs = [original_banked if missing_role == "runner" else original_runner, target]
    oms = make_watchdog_oms(broker, tmp_path)
    prior_perm = 1001 if missing_role == "runner" else 1000
    broker.completed = [
        RestingOrder("AAA", "0", "sell", "STP", 50, "Cancelled", perm_id=prior_perm)
    ]
    broker.last_owned_protection = lambda symbol, ref: {
        "order_id": str(prior_perm),
        "order_ref": ref,
        "stop_price": 90,
        "seen_at": "2026-10-20T10:31:00+11:00",
    }
    write_approved_card_legs(
        tmp_path,
        [
            {
                "role": "banked",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "banked-ref",
                "perm_id": 1000,
                "oca_group": "BANKED",
                "target_order_ref": "target-ref",
                "target_perm_id": 1003,
                "target_price": 120,
            },
            {
                "role": "runner",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "runner-ref",
                "perm_id": 1001,
            },
        ],
    )

    await oms.watch_protection()

    assert len(broker.sent) == 1
    assert broker.sent[0].quantity == 50
    assert broker.sent[0].stop_price == 90
    assert broker.sent[0].oca_group == ("BANKED" if missing_role == "banked" else None)
    expected_sibling = "banked-ref" if missing_role == "runner" else "runner-ref"
    assert [order.order_ref for order in broker.legs[:2]] == [expected_sibling, "target-ref"]
    assert oms._exit_recovery is not None and "AAA" not in oms._exit_recovery.plans
    lineage = json.loads((tmp_path / "protection_leg_lineage.json").read_text())
    assert lineage[f"AAA:{missing_role}"]["current_perm_id"] == 2002
    await oms.watch_protection()
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_watchdog_restores_two_confirmed_missing_card_legs_one_at_a_time(tmp_path):
    class TwoLegBroker(ExitBroker):
        async def place_order(self, order):
            self.sent.append(order)
            order.status = "transmitted"
            self.legs.append(
                RestingOrder(
                    "AAA",
                    order.order_id,
                    "sell",
                    "STP",
                    order.quantity,
                    "Submitted",
                    stop_price=order.stop_price,
                    perm_id=2000 + len(self.sent),
                    order_ref=leg_order_ref(order.order_id, "primary"),
                    oca_group=order.oca_group,
                    tif="GTC",
                    oca_type=1 if order.oca_group else 0,
                )
            )
            return order

    broker = TwoLegBroker()
    broker.legs = []
    oms = make_watchdog_oms(broker, tmp_path)
    broker.completed = [
        RestingOrder("AAA", "0", "sell", "STP", 50, "Cancelled", perm_id=1000),
        RestingOrder("AAA", "0", "sell", "STP", 50, "Cancelled", perm_id=1001),
    ]
    broker.last_owned_protection = lambda symbol, ref: {
        "order_id": "1000" if ref == "banked-ref" else "1001",
        "order_ref": ref,
        "stop_price": 90,
        "seen_at": "2026-10-20T10:31:00+11:00",
    }
    write_approved_card_legs(
        tmp_path,
        [
            {
                "role": "banked",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "banked-ref",
                "perm_id": 1000,
            },
            {
                "role": "runner",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "runner-ref",
                "perm_id": 1001,
            },
        ],
    )

    await oms.watch_protection()
    assert len(broker.sent) == 1
    assert len(broker.legs) == 1
    assert broker.sent[0].quantity == 50
    assert oms._exit_recovery is not None and "AAA" not in oms._exit_recovery.plans
    await oms.watch_protection()
    assert len(broker.sent) == 2
    assert len(broker.legs) == 2
    assert sum(order.quantity for order in broker.legs) == 100
    assert "AAA" not in oms._exit_recovery.plans
    lineage = json.loads((tmp_path / "protection_leg_lineage.json").read_text())
    assert set(lineage) == {"AAA:banked", "AAA:runner"}


@pytest.mark.asyncio
async def test_watchdog_waits_if_missing_banked_leg_has_pending_cancel_target(tmp_path):
    broker = ExitBroker()
    broker.legs = [
        RestingOrder(
            "AAA",
            "runner",
            "sell",
            "STP",
            50,
            "Submitted",
            stop_price=90,
            perm_id=1001,
            order_ref="runner-ref",
            tif="GTC",
        ),
        RestingOrder(
            "AAA",
            "target",
            "sell",
            "LMT",
            50,
            "PendingCancel",
            limit_price=120,
            perm_id=1003,
            order_ref="target-ref",
            oca_group="BANKED",
            tif="GTC",
            oca_type=1,
        ),
    ]
    oms = make_watchdog_oms(broker, tmp_path)
    write_approved_card_legs(
        tmp_path,
        [
            {
                "role": "banked",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "banked-ref",
                "perm_id": 1000,
                "oca_group": "BANKED",
                "target_order_ref": "target-ref",
                "target_perm_id": 1003,
                "target_price": 120,
            },
            {
                "role": "runner",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "runner-ref",
                "perm_id": 1001,
            },
        ],
    )
    await oms.watch_protection()
    assert broker.sent == []
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_unacknowledged_card_leg_stays_durable_and_is_never_sent_twice(tmp_path):
    class NoAcknowledgement(ExitBroker):
        async def place_order(self, order):
            self.sent.append(order)
            order.status = "transmitted"
            return order

    broker = NoAcknowledgement()
    broker.legs = [
        RestingOrder(
            "AAA",
            "banked",
            "sell",
            "STP",
            50,
            "Submitted",
            stop_price=90,
            perm_id=1000,
            order_ref="banked-ref",
            tif="GTC",
        )
    ]
    oms = make_watchdog_oms(broker, tmp_path)
    broker.completed = [RestingOrder("AAA", "0", "sell", "STP", 50, "Cancelled", perm_id=1001)]
    broker.last_owned_protection = lambda symbol, ref: {
        "order_id": "1001",
        "order_ref": ref,
        "stop_price": 90,
        "seen_at": "2026-10-20T10:31:00+11:00",
    }
    write_approved_card_legs(
        tmp_path,
        [
            {
                "role": "banked",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "banked-ref",
                "perm_id": 1000,
            },
            {
                "role": "runner",
                "quantity": 50,
                "stop_price": 90,
                "order_ref": "runner-ref",
                "perm_id": 1001,
            },
        ],
    )

    await oms.watch_protection()
    assert len(broker.sent) == 1
    assert oms._exit_recovery is not None
    assert oms._exit_recovery.plans["AAA"].stage == "working"
    assert oms._exit_recovery.plans["AAA"].replacement_order_ref
    await oms.recover_exit_protection()
    await oms.watch_protection()
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_corporate_warning_uses_only_ds_pinned_nonfixture_authority(tmp_path):
    broker = ExitBroker()
    broker._positions = {"BHP.AX": Position("BHP.AX", 10, 60, qat_holding=False)}
    authority = {
        "schema": "asx-corporate-actions-v1",
        "version": 1,
        "published_on": "2026-10-22",
        "coverage_start": "2026-10-22",
        "coverage_end": "2026-10-23",
        "valid_through": "2026-10-23",
        "source": "https://www.asx.com.au/connectivity-and-data/information-services/reference-data",
        "fixture": False,
        "events": [
            {
                "symbol": "BHP.AX",
                "ex_session": "2026-10-23",
                "split_ratio": [1, 1],
                "dividend": "0.50",
                "evidence_reference": "https://www.asx.com.au/markets/BHP",
            }
        ],
    }
    path = tmp_path / "actions.json"
    path.write_text(json.dumps(authority), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        protection_actions_authority_path=str(path),
        protection_actions_authority_sha256=digest,
    )
    bus = EventBus()
    switch = KillSwitch()
    oms = OMS(
        broker, RiskEngine(bus, switch, settings=settings), switch, bus=bus, settings=settings
    )

    await oms.watch_corporate_stop_risk(today=date(2026, 10, 22))
    assert "BHP.AX" in oms.corporate_stop_warnings()[0]
    assert broker.sent == []

    authority["fixture"] = True
    path.write_text(json.dumps(authority), encoding="utf-8")
    await oms.watch_corporate_stop_risk(today=date(2026, 10, 22))
    assert "unreadable" in oms.corporate_stop_warnings()[0]
    path.unlink()
    await oms.watch_corporate_stop_risk(today=date(2026, 10, 22))
    assert oms.corporate_stop_warnings() == ()


@pytest.mark.asyncio
async def test_a_rejected_exit_restores_the_original_stop(tmp_path):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    stops = [leg for leg in broker.legs if leg.order_type == "STP"]
    assert len(stops) == 1
    assert stops[0].quantity == 100.0
    assert stops[0].stop_price == 90.0


@pytest.mark.asyncio
async def test_recovery_intent_is_durable_before_any_cancel(tmp_path):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)

    def check_intent():
        assert (tmp_path / "exit_recovery.json").is_file()
        assert "AAA" in (tmp_path / "exit_recovery.json").read_text()

    broker.on_cancel = check_intent
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    assert broker.cancelled


@pytest.mark.asyncio
async def test_pending_target_cancel_leaves_the_stop_in_place(tmp_path):
    broker = ExitBroker()
    broker.pending_target = True
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    signed = await oms.sign_off(order.order_id, "operator")
    assert signed.status == "rejected"
    assert broker.cancelled == ["target"]
    assert any(leg.order_id == "stop" for leg in broker.legs)
    assert broker.sent == []


@pytest.mark.asyncio
async def test_oca_partner_disappears_with_target_and_is_not_cancelled_again(tmp_path):
    class OcaBroker(ExitBroker):
        async def cancel_order(self, order_id):
            result = await super().cancel_order(order_id)
            if order_id == "target":
                self.completed.extend(replace(leg, status="Cancelled") for leg in self.legs)
                self.legs = []
            return result

    broker = OcaBroker()
    broker.legs = [replace(leg, oca_group="BOQ-OCA") for leg in broker.legs]
    oms = make_oms(broker, tmp_path)
    released = await oms._release_protective_legs("AAA", 100.0, "manual_close")
    assert released is True
    assert broker.cancelled == ["target"]


@pytest.mark.asyncio
async def test_oca_partner_without_completed_order_source_halts_close(tmp_path):
    class OcaBroker(ExitBroker):
        async def cancel_order(self, order_id):
            target = next(leg for leg in self.legs if leg.order_id == order_id)
            result = await super().cancel_order(order_id)
            if order_id == "target":
                # The requested leg is explicitly terminal; only the OCA
                # partner's disappearance lacks a completed-order source.
                self.legs = [replace(target, status="Cancelled")]
            return result

    broker = OcaBroker()
    broker.legs = [replace(leg, oca_group="BOQ-OCA") for leg in broker.legs]
    broker.completed_orders = None
    oms = make_oms(broker, tmp_path)

    assert await oms._release_protective_legs("AAA", 100.0, "manual_close") is False
    assert broker.cancelled == ["target"]
    assert oms._exit_recovery is not None
    assert "AAA" in oms._exit_recovery.plans


@pytest.mark.asyncio
async def test_pending_target_settles_with_oca_partner_before_sell(tmp_path):
    class DelayedOcaBroker(ExitBroker):
        def __init__(self):
            super().__init__()
            self.after_cancel_reads = 0

        async def cancel_order(self, order_id):
            result = await super().cancel_order(order_id)
            if order_id == "target":
                self.legs = [
                    replace(leg, status="PendingCancel") if leg.order_id == "target" else leg
                    for leg in self.legs
                ]
            return result

        async def open_orders(self):
            if "target" in self.cancelled:
                self.after_cancel_reads += 1
                if self.after_cancel_reads >= 2:
                    self.completed.extend(replace(leg, status="Cancelled") for leg in self.legs)
                    self.legs = []
            return await super().open_orders()

    broker = DelayedOcaBroker()
    broker.pending_target = True
    broker.legs = [replace(leg, oca_group="BOQ-OCA") for leg in broker.legs]
    oms = make_oms(broker, tmp_path)
    released = await oms._release_protective_legs("AAA", 100.0, "manual_close")
    assert released is True
    assert broker.cancelled == ["target"]


@pytest.mark.asyncio
async def test_oca_partner_pending_cancel_is_not_cancelled_twice(tmp_path):
    class PendingPartnerBroker(ExitBroker):
        def __init__(self):
            super().__init__()
            self.legs = [replace(leg, oca_group="OCA-1") for leg in self.legs]
            self.after_cancel_reads = 0

        async def cancel_order(self, order_id):
            assert order_id == "target"
            self.cancelled.append(order_id)
            self.legs = [
                replace(leg, status="PendingCancel") for leg in self.legs if leg.order_id == "stop"
            ]
            return Order("AAA", "sell", 100, order_id, status="cancelled")

        async def open_orders(self):
            if self.cancelled:
                self.after_cancel_reads += 1
                if self.after_cancel_reads >= 2:
                    return []
            return list(self.legs)

        async def completed_orders(self):
            completed = [
                RestingOrder("AAA", "target", "sell", "LMT", 100, "Cancelled", oca_group="OCA-1")
            ]
            if self.after_cancel_reads >= 2:
                completed.append(
                    RestingOrder("AAA", "stop", "sell", "STP", 100, "Cancelled", oca_group="OCA-1")
                )
            return completed

    broker = PendingPartnerBroker()
    oms = make_oms(broker, tmp_path)
    assert await oms._release_protective_legs("AAA", 100, "manual_close")
    assert broker.cancelled == ["target"]
    assert broker.after_cancel_reads >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop_terminal", "expected_release"),
    [("Cancelled", True), ("Filled", False)],
)
async def test_boq_replay_matches_order_id_zero_rows_by_perm_id(
    tmp_path, stop_terminal, expected_release
):
    class BoqReplayBroker(ExitBroker):
        def __init__(self):
            super().__init__()
            self.legs = [
                replace(
                    self.legs[0],
                    order_id="1216552513",
                    broker_order_id=153,
                    perm_id=1216552513,
                    oca_group="1216552511",
                ),
                replace(
                    self.legs[1],
                    order_id="1216552512",
                    broker_order_id=152,
                    perm_id=1216552512,
                    oca_group="1216552511",
                ),
            ]
            self.read_after_cancel = 0
            self.completed_reads = 0

        async def cancel_order(self, order_id):
            assert order_id == "1216552512"
            self.cancelled.append(order_id)
            return Order("AAA", "sell", 100, order_id, status="cancelled")

        async def open_orders(self):
            if not self.cancelled:
                return list(self.legs)
            self.read_after_cancel += 1
            if self.read_after_cancel == 1:
                return [
                    (
                        replace(leg, order_id="0", status="PendingCancel")
                        if leg.perm_id == 1216552512
                        else leg
                    )
                    for leg in self.legs
                ]
            return []

        async def completed_orders(self):
            self.completed_reads += 1
            return [
                replace(
                    leg,
                    order_id="0",
                    status=stop_terminal if leg.perm_id == 1216552513 else "Cancelled",
                )
                for leg in self.legs
            ]

    broker = BoqReplayBroker()
    oms = make_oms(broker, tmp_path)
    assert await oms._release_protective_legs("AAA", 100, "manual_close") is expected_release
    assert broker.cancelled == ["1216552512"]
    assert broker.read_after_cancel == 2
    assert broker.completed_reads >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("execution_hold", [False, True], ids=["manual", "execution-evidence"])
async def test_halt_after_cancellation_allows_only_captured_stop_restoration(
    tmp_path, execution_hold
):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)
    # Trip only after the final stop cancellation, not after the target.
    original = broker.cancel_order

    async def cancel_and_halt(order_id):
        result = await original(order_id)
        if order_id == "stop":
            if execution_hold:
                latch_execution_hold(oms)
            else:
                oms.kill_switch.trip("halt after final cancel")
        return result

    broker.cancel_order = cancel_and_halt
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    signed = await oms.sign_off(order.order_id, "operator")
    assert signed.status == "rejected"
    assert oms.kill_switch.tripped
    assert len(broker.sent) == 1
    assert broker.sent[0].is_protective_stop
    assert broker.sent[0].stop_price == 90.0
    assert broker.sent[0].quantity == 100.0


@pytest.mark.asyncio
async def test_execution_hold_during_account_read_blocks_entry_transmission(tmp_path, monkeypatch):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)
    original = broker.account

    async def account_and_halt():
        account = await original()
        latch_execution_hold(oms)
        return account

    monkeypatch.setattr(broker, "account", account_and_halt)
    order = oms._new_pending_order("BBB", "buy", 1, limit_price=10)
    signed = await oms.sign_off(order.order_id, "operator")
    assert signed.status == "rejected"
    assert not broker.sent
    assert not oms.kill_switch.reset("operator")


@pytest.mark.asyncio
async def test_uncertain_market_transmission_does_not_add_another_sell(tmp_path):
    broker = ExitBroker()
    broker.market_result = "uncertain"
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    await oms.recover_exit_protection()
    assert len(broker.sent) == 1
    assert not broker.sent[0].is_protective_stop
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_restart_does_not_restore_over_a_working_exit(tmp_path):
    broker = ExitBroker()
    broker.market_result = "transmitted"
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 40.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    restarted = make_oms(broker, tmp_path)
    restarted.kill_switch.trip("restart under halt")
    await restarted.recover_exit_protection()
    assert len(broker.sent) == 1
    # Broker confirms the exit has finished, leaving a 60-share holding.
    broker.legs = []
    broker._positions["AAA"] = Position("AAA", 60.0, 100.0)
    await restarted.recover_exit_protection()
    assert len(broker.sent) == 2
    assert broker.sent[-1].is_protective_stop
    assert broker.sent[-1].quantity == 60.0
    # Another sweep must not duplicate the stop.
    await restarted.recover_exit_protection()
    assert len(broker.sent) == 2


@pytest.mark.asyncio
async def test_failed_journal_update_cannot_retransmit_an_accepted_exit(tmp_path, monkeypatch):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)

    async def accept_as_new_object(order):
        broker.sent.append(order)
        return replace(order, status="transmitted")

    monkeypatch.setattr(broker, "place_order", accept_as_new_object)
    original_stage = oms._exit_recovery.stage

    def fail_after_acceptance(symbol, stage):
        if stage == "working":
            raise OSError("disk full after broker acknowledgement")
        original_stage(symbol, stage)

    monkeypatch.setattr(oms._exit_recovery, "stage", fail_after_acceptance)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    try:
        await oms.sign_off(order.order_id, "operator")
    except OSError:
        pass
    assert order.order_id in oms._transmitted
    with pytest.raises(ValueError):
        await oms.sign_off(order.order_id, "operator")
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_unprotected_exit_with_unknown_outcome_is_durable(tmp_path):
    broker = ExitBroker()
    broker.legs = []
    broker.market_result = "uncertain"
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    assert oms.kill_switch.tripped
    restarted = make_oms(broker, tmp_path)
    assert restarted.kill_switch.tripped
    await restarted.recover_exit_protection()
    second = await restarted.submit_exit_order("AAA", 100.0, 100.0)
    assert second.status == "rejected"
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_failed_recovery_journal_write_leaves_original_bracket(tmp_path, monkeypatch):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)

    def unavailable(plan):
        raise OSError("journal cannot be written")

    monkeypatch.setattr(oms._exit_recovery, "put", unavailable)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    assert (await oms.sign_off(order.order_id, "operator")).status == "rejected"
    assert broker.cancelled == []
    assert broker.sent == []
    assert {leg.order_id for leg in broker.legs} == {"stop", "target"}


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [-5.0, 101.0])
async def test_recovery_never_sells_against_short_or_enlarged_holding(tmp_path, remaining):
    broker = ExitBroker()
    broker.market_result = "transmitted"
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 40.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    broker.legs = []
    broker._positions["AAA"] = Position("AAA", remaining, 100.0)
    await oms.recover_exit_protection()
    assert len(broker.sent) == 1
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_preexisting_pending_stop_cannot_race_a_working_exit(tmp_path):
    broker = ExitBroker()
    broker.market_result = "transmitted"
    oms = make_oms(broker, tmp_path)
    old_stop = await oms.submit_protective_stop("AAA", 100.0, 90.0)
    order = await oms.submit_exit_order("AAA", 40.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    assert (await oms.sign_off(old_stop.order_id, "operator")).status == "rejected"
    assert (await oms.submit_protective_stop("AAA", 100.0, 90.0)).status == "rejected"
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_a_working_sell_arriving_during_recovery_preflight_blocks_restoration(tmp_path):
    broker = ExitBroker()
    broker.market_result = "transmitted"
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 40.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    broker.legs = []
    original_positions = broker.positions

    async def positions_with_competing_sell():
        broker.legs = [RestingOrder("AAA", "other", "sell", "MKT", 100.0, "Submitted")]
        return await original_positions()

    broker.positions = positions_with_competing_sell
    await oms.recover_exit_protection()
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_halt_does_not_authorise_an_unrelated_protective_order(tmp_path):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_protective_stop("AAA", 100.0, 90.0)
    oms.kill_switch.trip("ordinary halt")
    assert (await oms.sign_off(order.order_id, "operator")).status == "rejected"
    assert broker.sent == []


@pytest.mark.asyncio
async def test_holding_shrinking_during_final_recovery_check_blocks_stop(tmp_path):
    broker = ExitBroker()
    broker.market_result = "transmitted"
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 40.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    broker.legs = []
    reads = 0

    async def shrinking_book():
        nonlocal reads
        reads += 1
        if reads == 2:
            broker._positions["AAA"] = Position("AAA", 60.0, 100.0)
        return []

    broker.open_orders = shrinking_book
    await oms.recover_exit_protection()
    assert len(broker.sent) == 1
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
async def test_replacement_stop_during_cancel_blocks_market_exit(tmp_path):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)
    original = broker.cancel_order

    async def replace_stop(order_id):
        result = await original(order_id)
        if order_id == "stop":
            broker.legs.append(
                RestingOrder(
                    "AAA", "replacement", "sell", "STP", 100.0, "Submitted", stop_price=90.0
                )
            )
        return result

    broker.cancel_order = replace_stop
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    assert (await oms.sign_off(order.order_id, "operator")).status == "rejected"
    assert broker.sent == []


@pytest.mark.asyncio
async def test_old_pending_stop_stays_invalid_after_recovery_finishes(tmp_path):
    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)
    old_stop = await oms.submit_protective_stop("AAA", 100.0, 90.0)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    await oms.sign_off(order.order_id, "operator")
    await oms.recover_exit_protection()
    assert not oms.exit_protection_pending("AAA")
    if old_stop.status == "pending_signoff":
        await oms.sign_off(old_stop.order_id, "operator")
    assert old_stop.status == "rejected"
    assert len([o for o in broker.sent if o.is_protective_stop]) == 1


@pytest.mark.asyncio
async def test_watchdog_review_gate_preserves_a02_captured_stop_recovery(tmp_path):
    broker = ExitBroker()
    broker.legs = []
    oms = make_watchdog_oms(broker, tmp_path, allow_restoration=False)
    await oms.adopt_broker_positions()

    await oms.check_reconciliation()

    assert broker.sent == []
    assert broker.cancelled == []
    assert oms._exit_recovery.plans == {}

    store = oms._exit_recovery
    assert store is not None
    store.put(ExitRecovery("AAA", 100, 90, approval_order_id="entry-1", approval_operator="DS"))
    restarted = make_watchdog_oms(broker, tmp_path, allow_restoration=False)
    latch_execution_hold(restarted)

    await restarted.recover_exit_protection()

    assert broker.sent == []
    assert restarted.kill_switch.tripped
    assert ExitRecoveryStore(store.path).plans["AAA"].approval_order_id == "entry-1"

    # On the same gate, a genuine A02 handoff restores only its captured stop.
    ExitRecoveryStore(store.path).put(ExitRecovery("AAA", 100, 90))
    restarted = make_watchdog_oms(broker, tmp_path, allow_restoration=False)
    latch_execution_hold(restarted)
    await restarted.recover_exit_protection()

    [restored] = broker.sent
    assert restored.is_protective_stop
    assert (restored.quantity, restored.stop_price) == (100, 90)
    assert broker.cancelled == []
    assert restarted.kill_switch.tripped


@pytest.mark.asyncio
async def test_a02_recovery_does_not_use_late_open_order_completion(tmp_path, monkeypatch):
    broker = ExitBroker()
    broker.legs = broker.legs[:1]

    class SharedOpenOrderClient:
        def __init__(self):
            self.requests = 0
            self.pending = None
            self.late_ends = True

        def reqAllOpenOrdersAsync(self):
            self.requests += 1
            loop = asyncio.get_running_loop()
            future = loop.create_future()
            self.pending = future
            if self.requests > 1:
                # With no retained request, an older End can complete the current
                # request empty instead of delivering its genuine working stop.
                rows = [] if self.late_ends else list(broker.legs)
                loop.call_soon(self.finish, rows)
            return future

        def finish(self, rows):
            pending, self.pending = self.pending, None
            if pending is not None and not pending.done():
                pending.set_result(rows)

    client = SharedOpenOrderClient()
    settings = Settings(_env_file=None, data_dir=str(tmp_path), ibkr_call_timeout_seconds=0.01)
    adapter = IBAdapter(client, EventBus(), settings=settings)
    monkeypatch.setattr(broker, "open_orders", adapter._all_open_orders)
    oms = make_oms(broker, tmp_path)
    latch_execution_hold(oms)
    store = oms._exit_recovery
    assert store is not None
    store.put(ExitRecovery("AAA", 100, 90))

    with pytest.raises(TimeoutError):
        await adapter._all_open_orders()
    settings.ibkr_call_timeout_seconds = 1.0
    await oms.recover_exit_protection()

    assert broker.sent == []
    assert client.requests == 1
    assert "AAA" in store.plans
    assert oms.kill_switch.tripped

    client.finish([])
    client.late_ends = False
    await oms.recover_exit_protection()

    assert client.requests == 2
    assert broker.sent == []
    assert len(broker.legs) == 1
    assert "AAA" not in store.plans


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [False, True], ids=["startup", "reconnect"])
async def test_a02_client_startup_sync_cannot_trigger_duplicate_stop(
    tmp_path, monkeypatch, reconnect
):
    broker = ExitBroker()
    broker.legs = broker.legs[:1]

    class StartupClient:
        def __init__(self):
            self.connected = reconnect
            self.pending = None
            self.older_ends = 0
            self.startup_open_requests = 0
            self.requests = 0

        def isConnected(self):
            return self.connected

        def managedAccounts(self):
            return ["DU_TEST"]

        def disconnect(self):
            self.connected = False
            self.pending = None
            self.older_ends = 0

        def start_open_request(self):
            self.pending = asyncio.get_running_loop().create_future()
            return self.pending

        async def connectAsync(
            self, *_args, readonly=False, raiseSyncErrors=False, fetchFields=StartupFetchALL
        ):
            self.connected = True
            if not readonly and fetchFields & StartupFetch.ORDERS_OPEN:
                self.startup_open_requests += 1
                try:
                    await asyncio.wait_for(self.start_open_request(), timeout=0.01)
                except TimeoutError:
                    if raiseSyncErrors:
                        self.disconnect()
                        raise ConnectionError("open orders request timed out") from None
                    # The old End completes the first recovery read before its
                    # own rows arrive. That read's End then hits the next one.
                    self.older_ends = 2

        def reqAllOpenOrdersAsync(self):
            self.requests += 1
            future = self.start_open_request()
            if self.older_ends:
                self.older_ends -= 1
                rows = []
            else:
                rows = list(broker.legs)
            asyncio.get_running_loop().call_soon(self.end, rows)
            return future

        def end(self, rows):
            pending, self.pending = self.pending, None
            if pending is not None and not pending.done():
                pending.set_result(rows)

    client = StartupClient()
    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        ibkr_account_id="DU_TEST",
        ibkr_call_timeout_seconds=1.0,
    )
    adapter = IBAdapter(
        client,
        EventBus(),
        settings=settings,
        initial_backoff_seconds=0,
        max_connect_attempts=1,
        max_reconnect_attempts=1,
    )
    monkeypatch.setattr(broker, "open_orders", adapter._all_open_orders)
    oms = make_oms(broker, tmp_path)
    latch_execution_hold(oms)
    store = oms._exit_recovery
    assert store is not None
    store.put(ExitRecovery("AAA", 100, 90))

    try:
        if reconnect:
            await adapter._reconnect_with_backoff()
        else:
            await adapter.connect()

        await oms.recover_exit_protection()

        assert broker.sent == []
        assert len(broker.legs) == 1
        assert "AAA" not in store.plans
        assert oms.kill_switch.tripped
        assert client.startup_open_requests == 0
        assert client.requests == 1
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_recovery_rechecks_inventory_if_reconnect_crosses_final_holding_read(
    tmp_path, monkeypatch
):
    broker = ExitBroker()
    original_stop = broker.legs[0]
    broker.legs = []

    class SessionClient:
        def __init__(self):
            self.connected = False
            self.reads = 0

        async def connectAsync(self, *_args, **_kwargs):
            self.connected = True

        def isConnected(self):
            return self.connected

        def managedAccounts(self):
            return ["DU_TEST"]

        def disconnect(self):
            self.connected = False

        async def reqAllOpenOrdersAsync(self):
            self.reads += 1
            return list(broker.legs)

    client = SessionClient()
    settings = Settings(_env_file=None, data_dir=str(tmp_path), ibkr_account_id="DU_TEST")
    adapter = IBAdapter(client, EventBus(), settings=settings, initial_backoff_seconds=0)
    monkeypatch.setattr(broker, "open_orders", adapter._all_open_orders)
    monkeypatch.setattr(broker, "open_order_session", adapter.open_order_session, raising=False)
    read_positions = broker.positions

    async def positions():
        if client.reads == 2 and not broker.legs:
            await adapter._reconnect_with_backoff()
            broker.legs = [original_stop]
        return await read_positions()

    monkeypatch.setattr(broker, "positions", positions)
    oms = make_oms(broker, tmp_path)
    latch_execution_hold(oms)
    store = oms._exit_recovery
    assert store is not None
    store.put(ExitRecovery("AAA", 100, 90))
    await adapter.connect()
    try:
        await oms.recover_exit_protection()
        assert broker.sent == []
        assert store.plans["AAA"].stage == "prepared"

        await oms.recover_exit_protection()
        assert "AAA" not in store.plans
        assert broker.legs == [original_stop]
        assert broker.sent == []
        assert oms.kill_switch.tripped
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("after_cancel", [False, True], ids=["before-cancel", "before-exit"])
async def test_exit_will_not_use_protection_evidence_from_before_reconnect(
    tmp_path, monkeypatch, after_cancel
):
    broker = ExitBroker()
    original = broker.legs[0]
    oms = make_oms(broker, tmp_path)
    exit_order = await oms.submit_exit_order("AAA", 100, 100)
    session = 0
    read_positions = broker.positions

    async def positions():
        nonlocal session
        if session == 0 and (not after_cancel or broker.cancelled == ["target", "stop"]):
            session = 1
            if after_cancel:
                broker.legs = [original]
        return await read_positions()

    monkeypatch.setattr(broker, "positions", positions)
    monkeypatch.setattr(broker, "open_order_session", lambda: session, raising=False)
    result = await oms.sign_off(exit_order.order_id, "operator")

    assert result.status == "rejected"
    assert session == 1
    assert broker.sent == []
    assert broker.cancelled == (["target", "stop"] if after_cancel else [])
    assert original in broker.legs


@pytest.mark.asyncio
@pytest.mark.parametrize("cache", ["missing", "foreign", "cached-zero"])
async def test_a02_recovery_retains_plan_without_completed_flat_evidence(tmp_path, cache):
    broker = ExitBroker()
    broker.legs = []
    broker._positions = {}
    if cache == "foreign":
        broker._positions["AAA"] = Position("AAA", 100, 90, qat_holding=False)
    elif cache == "cached-zero":
        broker._positions["AAA"] = Position("AAA", 0, 0)
    oms = make_oms(broker, tmp_path)
    store = oms._exit_recovery
    assert store is not None
    captured = ExitRecovery("AAA", 100, 90)
    store.put(captured)

    await oms.recover_exit_protection()

    assert ExitRecoveryStore(store.path).plans == {"AAA": captured}
    assert broker.sent == []
    assert broker.cancelled == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "proof",
    ["flat", "missing", "foreign", "ambiguous", "timeout", "changed-session", "no-session"],
)
async def test_a02_flat_clearance_requires_same_session_completed_position(
    tmp_path, monkeypatch, proof
):
    broker = ExitBroker()
    broker.legs = []
    broker._positions = {}
    session = 10
    requested = 0

    async def execution_positions():
        nonlocal session, requested
        requested += 1
        if proof == "timeout":
            raise TimeoutError("position snapshot did not complete")
        if proof == "changed-session":
            session += 1
        if proof == "missing":
            return []
        if proof == "ambiguous":
            return [Position("AAA", 0, 0), Position("AAA", 15, 90, qat_holding=False)]
        return [Position("AAA", 0, 0, qat_holding=proof != "foreign")]

    monkeypatch.setattr(broker, "execution_positions", execution_positions, raising=False)
    if proof != "no-session":
        monkeypatch.setattr(broker, "open_order_session", lambda: session, raising=False)
    oms = make_oms(broker, tmp_path)
    store = oms._exit_recovery
    assert store is not None
    captured = ExitRecovery("AAA", 100, 90)
    store.put(captured)
    latch_execution_hold(oms)

    await oms.recover_exit_protection()

    assert ExitRecoveryStore(store.path).plans == ({} if proof == "flat" else {"AAA": captured})
    assert requested == 1
    assert broker.sent == []
    assert broker.cancelled == []
    assert oms.kill_switch.tripped


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [ValueError("holding changed"), TimeoutError("capture timed out")]
)
async def test_sign_off_rejects_and_runs_protection_recovery_when_capture_fails(
    tmp_path, monkeypatch, failure
):
    from unittest.mock import AsyncMock

    broker = ExitBroker()
    oms = make_oms(broker, tmp_path)
    order = await oms.submit_exit_order("AAA", 100.0, 100.0)
    monkeypatch.setattr(oms, "_release_protective_legs", AsyncMock(return_value=True))
    monkeypatch.setattr(oms, "_capture_exit_plan", AsyncMock(side_effect=failure))
    recover = AsyncMock()
    monkeypatch.setattr(oms, "_recover_exit_protection_locked", recover)

    result = await oms.sign_off(order.order_id, "DS")
    assert result.status == "rejected"
    recover.assert_awaited_once_with("AAA")
    assert broker.sent == []


@pytest.mark.asyncio
async def test_capture_qualifies_an_omitted_position_row_before_saving_intent(tmp_path):
    from unittest.mock import AsyncMock

    broker = ExitBroker()
    broker.requires_execution_history = True
    broker.legs = []
    broker.positions = AsyncMock(side_effect=[[Position("AAA", 100.0, 100.0)], []])
    broker.recovery_identity = AsyncMock(return_value=("DU123", 800))
    oms = make_oms(broker, tmp_path)

    assert await oms._release_protective_legs("AAA", 100.0, "manual_close")
    plan = ExitRecoveryStore(tmp_path / "exit_recovery.json").plans["AAA"]
    assert (plan.capture_account, plan.capture_con_id) == ("DU123", 800)
    assert plan.captured_at
    broker.recovery_identity.assert_awaited_once_with("AAA")
