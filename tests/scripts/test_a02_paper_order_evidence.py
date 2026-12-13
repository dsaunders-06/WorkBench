"""Decision-only scripted paper requests, tested without a client transport."""

from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_request_b_places_both_orders_and_recaptures_after_reconnect():
    from scripts.a02_paper_order_evidence import run_explicit_zero

    actions = []

    class Fixture:
        async def snapshot(self, label, quantity):
            actions.append(("snapshot", label, quantity))

        async def market(self, side):
            actions.append(("market", side))

        async def reopen(self):
            actions.append(("reopen",))

    await run_explicit_zero(Fixture())
    assert actions == [
        ("snapshot", "before", 0),
        ("market", "BUY"),
        ("snapshot", "bought", 20),
        ("market", "SELL"),
        ("snapshot", "flat", 0),
        ("reopen",),
        ("snapshot", "flat_after_reconnect", 0),
    ]


@pytest.mark.asyncio
async def test_request_c_uses_owner_fixture_and_resolves_only_the_two_selected_legs():
    from scripts.a02_paper_order_evidence import run_linked

    class Fixture:
        snapshot = AsyncMock()
        linked_preflight = AsyncMock()
        market = AsyncMock()
        keeper = AsyncMock(return_value=11)
        extra_group = AsyncMock(return_value=(22, 33))
        resolve = AsyncMock()
        snapshot_linked = AsyncMock()

    fixture = Fixture()
    await run_linked(fixture, 35.0, 34.0, 50.0)
    fixture.linked_preflight.assert_awaited_once_with(35.0, 34.0, 50.0)
    fixture.keeper.assert_awaited_once_with(35.0)
    fixture.extra_group.assert_awaited_once_with(34.0, 50.0)
    fixture.resolve.assert_awaited_once_with((22, 33), 11)
    fixture.snapshot_linked.assert_awaited_once_with(11)


@pytest.mark.parametrize("fault", ["wrong-name", "dirty", "wrong-commit"])
def test_script_refuses_unapproved_or_unpinned_request_before_creating_a_client(
    monkeypatch, tmp_path, fault
):
    import sys

    from scripts import a02_paper_order_evidence as script

    approved = "a" * 40
    output = tmp_path / "private.jsonl"
    approval = "different request" if fault == "wrong-name" else script.APPROVALS["linked"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "a02",
            "linked",
            "--approval",
            approval,
            "--approved-commit",
            approved,
            "--output",
            str(output),
            "--keeper",
            "35",
            "--extra-stop",
            "34",
            "--target",
            "50",
        ],
    )
    monkeypatch.setattr(
        script.subprocess,
        "check_output",
        lambda args, **_kw: (
            ("b" * 40 if fault == "wrong-commit" else approved)
            if "rev-parse" in args
            else " M evidence.py"
        ),
    )
    monkeypatch.setattr(
        script, "PaperOrders", lambda *_args: pytest.fail("paper client constructed")
    )
    with pytest.raises(SystemExit) as result:
        script.main()
    assert result.value.code == 2
    assert not output.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("linked", "holding", "invisible"),
    [(False, 0, False), (False, 0, True), (True, 20, False), (True, 10, False)],
)
async def test_failure_cleans_fixture_orders_through_their_owners(
    tmp_path, monkeypatch, linked, holding, invisible
):
    from copy import deepcopy
    from types import SimpleNamespace

    from ib_async import LimitOrder, MarketOrder, OrderStatus, StopOrder, Trade

    from scripts import a02_paper_order_evidence as script

    rows = []
    fixture = script.PaperOrders(lambda step, evidence: rows.append((step, evidence)), tmp_path)
    fixture.contract.conId = 17
    active = {}
    cancelled = []
    terminal = []

    def owner(client_id):
        def place(contract, order):
            order.permId = order.orderId + client_id * 100
            trade = Trade(contract, order, OrderStatus(status="Submitted", filled=0))
            active[order.permId] = trade
            return trade

        def cancel(order):
            cancelled.append((client_id, order.orderType))
            trade = active.pop(order.permId)
            trade.orderStatus.status = "Cancelled"
            broker_terminal = deepcopy(trade)
            broker_terminal.order.clientId = 0
            broker_terminal.order.orderId = 0
            terminal.append(broker_terminal)

        return SimpleNamespace(
            client=SimpleNamespace(clientId=client_id, getReqId=iter(range(1, 20)).__next__),
            isConnected=lambda: True,
            managedAccounts=lambda: [script.ACCOUNT],
            placeOrder=place,
            cancelOrder=cancel,
            reqAllOpenOrdersAsync=AsyncMock(
                side_effect=lambda: [] if invisible else list(active.values())
            ),
            reqCompletedOrdersAsync=AsyncMock(side_effect=lambda _api: list(terminal)),
        )

    fixture.client = owner(script.CONTROLLER)
    fixture.origin = owner(script.ORIGIN) if linked else None
    monkeypatch.setattr(
        script,
        "session_for",
        lambda _market: SimpleNamespace(trading_state="continuous", seconds_to_close=900),
    )
    fixture._read = AsyncMock(
        return_value={
            "positions_callbacks": (
                [{"account": script.ACCOUNT, "quantity": holding}] if linked else []
            ),
            "positions_cache": [],
        }
    )
    offer = AsyncMock()
    monkeypatch.setattr(fixture, "offer_close", offer, raising=False)
    if linked:
        keeper = fixture._place(
            fixture.client, StopOrder("SELL", 20, 35, account=script.ACCOUNT, orderRef="keeper")
        )
        fixture.keeper_order = keeper.order
        fixture.keeper_id = keeper.order.permId
        fixture.keeper_price = 35
        fixture._place(
            fixture.origin, StopOrder("SELL", 20, 34, account=script.ACCOUNT, orderRef="extra")
        )
        fixture._place(
            fixture.origin, LimitOrder("SELL", 20, 50, account=script.ACCOUNT, orderRef="target")
        )
    else:
        fixture._place(
            fixture.client, MarketOrder("BUY", 20, account=script.ACCOUNT, orderRef="market")
        )

    async def fail(*_args):
        raise TimeoutError("unacknowledged fixture state")

    fixture.start = AsyncMock()
    fixture.client.disconnect = lambda: None
    if linked:
        fixture.origin.disconnect = lambda: None
    monkeypatch.setattr(script, "run_linked" if linked else "run_explicit_zero", fail)
    with pytest.raises(TimeoutError, match="unacknowledged fixture state"):
        await script.execute_fixture(fixture, "linked" if linked else "explicit-zero", (35, 34, 50))

    if linked:
        assert cancelled[:2] == [(script.ORIGIN, "STP"), (script.ORIGIN, "LMT")]
        keeper = fixture.keeper_id if holding == 20 else 0
        assert list(active) == ([keeper] if keeper else [])
        assert cancelled[2:] == ([] if keeper else [(script.CONTROLLER, "STP")])
        offer.assert_awaited_once_with(holding, keeper)
    else:
        assert cancelled == [(script.CONTROLLER, "MKT")]
        assert not active
        offer.assert_not_awaited()
    assert any(step == "final-book" for step, _ in rows) or any(
        call.args == ("final-book",) for call in fixture._read.call_args_list
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["CLOSE", "CLOSE 81"])
async def test_close_requires_the_ds_decision_for_the_displayed_keeper(
    tmp_path, monkeypatch, decision
):
    from datetime import datetime

    from ib_async import StopOrder

    from scripts import a02_paper_order_evidence as script

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 14, 14, tzinfo=tz)

    rows = []
    fixture = script.PaperOrders(lambda step, evidence: rows.append((step, evidence)), tmp_path)
    fixture.keeper_order = StopOrder("SELL", 20, 35, orderId=8, permId=81)
    monkeypatch.setattr(script, "datetime", Clock)
    monkeypatch.setattr("builtins.input", lambda prompt: decision)
    book = {"positions_callbacks": [{"account": script.ACCOUNT, "quantity": 20}]}
    fixture._read = AsyncMock(
        side_effect=[
            {**book, "orders": [{"perm_id": 81}]},
            {**book, "orders": []},
            {
                "positions_callbacks": [],
                "orders": [],
                "executions": [{"perm_id": 130, "side": "SELL", "quantity": 20}],
            },
        ]
    )
    fixture._remaining_keeper = AsyncMock(return_value=81)
    fixture._cancel_fixture_order = AsyncMock(return_value=True)
    fixture._wait = AsyncMock(return_value=130)
    sent = []
    monkeypatch.setattr(
        fixture,
        "_place",
        lambda _client, order, **_kw: sent.append((order.action, order.totalQuantity)),
    )

    await fixture.offer_close(20, 81)
    assert any(name == "close-decision" for name, _ in rows)
    if decision == "CLOSE 81":
        fixture._cancel_fixture_order.assert_awaited_once_with(
            fixture.client, script.CONTROLLER, fixture.keeper_order
        )
        assert sent == [("SELL", 20)]
    else:
        fixture._read.assert_not_awaited()
        fixture._cancel_fixture_order.assert_not_awaited()
        assert sent == []


@pytest.mark.asyncio
async def test_parentless_oca_orders_transmit_independently(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from scripts import a02_paper_order_evidence as script

    fixture = script.PaperOrders(lambda *_args: None, tmp_path)
    fixture.reference = 40
    fixture._verify_stops = AsyncMock()
    fixture._connect = AsyncMock()
    fixture._current_quote = AsyncMock(return_value=(40, 41))
    fixture._wait = AsyncMock(side_effect=[123, 456])
    monkeypatch.setattr(script, "IB", lambda: SimpleNamespace(disconnect=lambda: None))
    sent = []

    def place(_client, order):
        sent.append(order)
        return order

    monkeypatch.setattr(fixture, "_place", place)
    assert await fixture.extra_group(35, 50) == (123, 456)
    assert [order.orderType for order in sent] == ["STP", "LMT"]
    assert all(order.transmit and not order.parentId for order in sent)
    assert sent[0].ocaGroup and sent[0].ocaGroup == sent[1].ocaGroup
