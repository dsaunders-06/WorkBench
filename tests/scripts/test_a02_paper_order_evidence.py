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


@pytest.mark.parametrize("request_mode", ["linked", "close-only"])
@pytest.mark.parametrize("fault", ["wrong-name", "dirty", "wrong-commit"])
def test_script_refuses_unapproved_or_unpinned_request_before_creating_a_client(
    monkeypatch, tmp_path, fault, request_mode
):
    import sys

    from scripts import a02_paper_order_evidence as script

    approved = "a" * 40
    output = tmp_path / "private.jsonl"
    approval = "different request" if fault == "wrong-name" else script.APPROVALS[request_mode]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "a02",
            request_mode,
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
            trade = Trade(
                contract,
                order,
                OrderStatus(status="Submitted", filled=0, remaining=order.totalQuantity),
            )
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
            wrapper=SimpleNamespace(_futures={}),
            placeOrder=place,
            cancelOrder=cancel,
            reqAllOpenOrdersAsync=AsyncMock(
                side_effect=lambda: [] if invisible else list(active.values())
            ),
            reqCompletedOrdersAsync=AsyncMock(side_effect=lambda _api: list(terminal)),
        )

    async def fresh_orders(client):
        return await client.reqAllOpenOrdersAsync()

    monkeypatch.setattr(fixture, "_fresh_open_orders", fresh_orders)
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
            fixture.client,
            StopOrder("SELL", 20, 35, account=script.ACCOUNT, tif="DAY", orderRef="keeper"),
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
        from unittest.mock import ANY

        fixture._cancel_fixture_order.assert_awaited_once_with(
            fixture.client, script.CONTROLLER, fixture.keeper_order, permit=ANY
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "holding", "reported_price", "filled", "cancel", "covered"),
    [
        ("read failure", 20, 35.0, 0, False, False),
        ("tick rounding", 20, 35.0, 0, False, True),
        ("changed price", 20, 35.01, 0, False, False),
        ("partial fill", 15, 35.0, 5, False, False),
        ("oversized", 10, 35.0, 5, True, False),
        ("zero", 0, 35.0, 0, True, False),
        ("zero with read failure", 0, 35.0, 0, False, False),
        ("omitted holding", None, 35.0, 0, False, False),
        ("missing remaining quantity", 20, 35.0, 0, False, False),
        ("pre-cancel read failure", 10, 35.0, 0, False, False),
        ("recorded Request C keeper", 20, 54.02, 0, False, True),
        ("new OCA group", 10, 35.0, 0, False, False),
        ("new parent", 10, 35.0, 0, False, False),
        ("changed TIF", 10, 35.0, 0, False, False),
    ],
)
async def test_linked_finish_uses_verified_keeper_and_remaining_size(
    tmp_path, monkeypatch, case, holding, reported_price, filled, cancel, covered
):
    from ib_async import OrderStatus, StopOrder, Trade

    from scripts import a02_paper_order_evidence as script

    journal = {}
    fixture = script.PaperOrders(journal.__setitem__, tmp_path)
    approved_price = 34.999 if case == "tick rounding" else 35.0
    recorded = case == "recorded Request C keeper"
    if recorded:
        approved_price = 54.02
    order_id, perm_id = (28, 1692346938) if recorded else (8, 81)
    order_ref = "keeper"
    original = StopOrder(
        "SELL",
        20,
        approved_price,
        account=script.ACCOUNT,
        orderId=order_id,
        permId=perm_id,
        clientId=script.CONTROLLER,
        orderRef=order_ref,
        tif="DAY",
    )
    observed = StopOrder(
        "SELL",
        20,
        reported_price,
        account=script.ACCOUNT,
        orderId=order_id,
        permId=perm_id,
        clientId=script.CONTROLLER,
        orderRef=order_ref,
        tif="GTC" if case == "changed TIF" else "DAY",
        ocaType=3 if recorded else 0,
        parentId=12 if case == "new parent" else 0,
        ocaGroup="other-group" if case == "new OCA group" else "",
    )
    working = Trade(
        fixture.contract,
        observed,
        OrderStatus(
            status="PreSubmitted" if recorded else "Submitted",
            filled=filled,
            remaining=0 if case == "missing remaining quantity" else 20 - filled,
        ),
    )
    fixture.keeper_id = perm_id
    fixture.keeper_price = approved_price
    fixture.keeper_order = original
    fixture.issued.append((fixture.client, script.CONTROLLER, original))

    async def order_evidence(*_args):
        if case in {"read failure", "zero with read failure"}:
            raise TimeoutError("keeper read timed out")
        return working, None

    fixture._ensure_connected = AsyncMock()

    async def read_book(label):
        if label == "before-keeper-cleanup" and case == "pre-cancel read failure":
            raise TimeoutError("late holding read failed")
        return {
            "positions_callbacks": (
                [] if holding is None else [{"account": script.ACCOUNT, "quantity": holding}]
            ),
            "orders": [{"perm_id": perm_id}],
        }

    fixture._read = AsyncMock(side_effect=read_book)
    monkeypatch.setattr(fixture, "_order_evidence", order_evidence)
    cancel_keeper = AsyncMock(return_value=True)
    monkeypatch.setattr(fixture, "_cancel_fixture_order", cancel_keeper)
    offer = AsyncMock()
    monkeypatch.setattr(fixture, "offer_close", offer)

    await fixture.finish(linked=True)

    assert cancel_keeper.await_count == int(cancel)
    if holding:
        offer.assert_awaited_once_with(holding, perm_id if covered else 0)
    else:
        offer.assert_not_awaited()
    assert journal["protection-at-close"]["possibly_unprotected"] == (
        holding is None or (holding > 0 and not covered and not cancel)
    )


@pytest.mark.asyncio
async def test_close_cannot_sell_when_unverified_keeper_is_merely_absent(tmp_path, monkeypatch):
    from datetime import datetime

    from ib_async import StopOrder

    from scripts import a02_paper_order_evidence as script

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 14, 14, tzinfo=tz)

    fixture = script.PaperOrders(lambda *_args: None, tmp_path)
    fixture.keeper_order = StopOrder("SELL", 20, 35, orderId=8, permId=81)
    monkeypatch.setattr(script, "datetime", Clock)
    monkeypatch.setattr("builtins.input", lambda _prompt: "CLOSE 20")
    fixture._read = AsyncMock(
        return_value={
            "positions_callbacks": [{"account": script.ACCOUNT, "quantity": 20}],
            "orders": [],
        }
    )
    fixture._order_evidence = AsyncMock(return_value=(None, None))

    def place(*_args, **_kwargs):
        pytest.fail("market sale sent without terminal keeper evidence")

    monkeypatch.setattr(fixture, "_place", place)
    with pytest.raises(ValueError, match="keeper could not be verified terminal"):
        await fixture.offer_close(20, 0)


@pytest.mark.asyncio
async def test_keeper_evidence_uses_linkage_from_the_fresh_wire_callback(tmp_path):
    from copy import copy
    from types import SimpleNamespace

    from ib_async import OrderState, OrderStatus, StopOrder, Trade

    from scripts import a02_paper_order_evidence as script

    fixture = script.PaperOrders(lambda *_args: None, tmp_path)
    cached = StopOrder(
        "SELL",
        20,
        35,
        account=script.ACCOUNT,
        tif="DAY",
        orderRef="keeper",
        clientId=script.CONTROLLER,
        orderId=8,
        permId=81,
    )
    raw = copy(cached)
    raw.ocaGroup = "changed-on-the-wire"

    def original(*_args):
        pass

    wrapper = SimpleNamespace(openOrder=original, _futures={})

    async def read():
        wrapper.openOrder(8, fixture.contract, raw, OrderState(status="Submitted"))
        return [
            Trade(fixture.contract, cached, OrderStatus(status="Submitted", filled=0, remaining=20))
        ]

    client = SimpleNamespace(wrapper=wrapper, reqAllOpenOrdersAsync=read)
    rows = await fixture._fresh_open_orders(client)
    assert rows[0].order.ocaGroup == "changed-on-the-wire"
    assert rows[0].orderStatus.remaining == 20
    assert cached.ocaGroup == ""
    assert wrapper.openOrder is original


@pytest.mark.asyncio
async def test_keeper_rechecks_wire_terms_after_completed_orders_before_cancelling(
    tmp_path, monkeypatch
):
    from copy import copy
    from types import SimpleNamespace

    from ib_async import OrderStatus, StopOrder, Trade

    from scripts import a02_paper_order_evidence as script

    fixture = script.PaperOrders(lambda *_args: None, tmp_path)
    original = StopOrder(
        "SELL",
        20,
        35,
        account=script.ACCOUNT,
        tif="DAY",
        orderRef="keeper",
        clientId=script.CONTROLLER,
        orderId=8,
        permId=81,
    )
    observed = copy(original)
    fixture.keeper_order = original
    fixture.keeper_id = 81
    fixture.keeper_price = 35

    async def get_completed(_api_only):
        observed.ocaGroup = "linked-during-terminal-read"
        return []

    async def fresh_orders(_client):
        return [
            Trade(fixture.contract, copy(observed), OrderStatus(status="Submitted", remaining=20))
        ]

    fixture.client = SimpleNamespace(
        isConnected=lambda: True,
        managedAccounts=lambda: [script.ACCOUNT],
        client=SimpleNamespace(clientId=script.CONTROLLER),
        wrapper=SimpleNamespace(_futures={}),
        reqCompletedOrdersAsync=get_completed,
        cancelOrder=lambda _order: pytest.fail("cancel sent after keeper linkage changed"),
    )
    monkeypatch.setattr(fixture, "_fresh_open_orders", fresh_orders)
    assert not await fixture._cancel_fixture_order(
        fixture.client,
        script.CONTROLLER,
        original,
        permit=lambda row: fixture._keeper_remaining_size(row) is not None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("returned_type", [1, 3])
async def test_linked_quotes_request_delayed_data_and_log_source_times_after_reconnect(
    tmp_path, monkeypatch, returned_type
):
    from datetime import UTC, datetime, timedelta, timezone

    from ib_async import IB

    from scripts import a02_paper_order_evidence as script

    sydney = timezone(timedelta(hours=11))
    received = datetime(2026, 12, 14, 10, 46, tzinfo=sydney)
    traded = received - (timedelta(minutes=20) if returned_type == 3 else timedelta(seconds=1))
    calls = []

    class Client:
        connected = False
        tier = 1

        def __init__(self):
            self.wrapper = IB().wrapper

        async def connectAsync(self, *_args, **_kwargs):
            calls.append("connect")
            self.connected = True
            self.tier = 1

        def disconnect(self):
            self.connected = False

        def isConnected(self):
            return self.connected

        def managedAccounts(self):
            return [script.ACCOUNT]

        async def qualifyContractsAsync(self, contract):
            contract.conId = 41
            return [contract]

        def reqMarketDataType(self, value):
            calls.append(("tier", value))
            self.tier = value

        async def reqTickersAsync(self, contract):
            calls.append("quote")
            ticker = self.wrapper.tickers[hash(contract)]
            if self.tier == 3:
                ticker.bid = 40
                ticker.ask = 41
                ticker.marketDataType = returned_type
                ticker.time = received
                ticker.delayedLastTimestamp = traded if returned_type == 3 else None
                ticker.lastTimestamp = traded if returned_type == 1 else None
            return [ticker]

    monkeypatch.setattr(script, "IB", Client)
    rows = []
    fixture = script.PaperOrders(lambda step, row: rows.append((step, row)), tmp_path)
    await fixture.start()
    await fixture.linked_preflight(35, 34, 50)
    await fixture.reopen()
    await fixture.linked_preflight(35, 34, 50)

    assert calls == ["connect", ("tier", 3), "quote", "connect", ("tier", 3), "quote"]
    assert [row for step, row in rows if step == "paper-quote"] == [
        {
            "bid": 40,
            "ask": 41,
            "market_data_type_requested": 3,
            "market_data_type": returned_type,
            "quote_received_at_utc": received.astimezone(UTC).isoformat(),
            "quote_timestamp_source": "ticker_update",
            "last_trade_at_utc": traded.astimezone(UTC).isoformat(),
        }
    ] * 2


@pytest.mark.asyncio
async def test_linked_quote_allows_the_documented_snapshot_window(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from ib_async import IB

    from scripts import a02_paper_order_evidence as script

    wrapper = IB().wrapper

    async def snapshot(contract):
        ticker = wrapper.tickers[hash(contract)]
        ticker.marketDataType = 3
        ticker.bid = 40
        ticker.ask = 41
        return [ticker]

    async def wait_for(snapshot, timeout):
        quote = await snapshot
        assert timeout > 11
        return quote

    monkeypatch.setattr(script.asyncio, "wait_for", wait_for)
    evidence = {}
    fixture = script.PaperOrders(evidence.__setitem__, tmp_path)
    fixture.contract.conId = 42
    fixture.client = SimpleNamespace(
        wrapper=wrapper,
        isConnected=lambda: True,
        managedAccounts=lambda: [script.ACCOUNT],
        reqMarketDataType=lambda _tier: None,
        reqTickersAsync=snapshot,
    )
    await fixture.linked_preflight(35, 34, 50)
    quote = evidence["paper-quote"]
    assert quote["quote_timestamp_source"] == "snapshot_completed"
    assert datetime.fromisoformat(quote["quote_received_at_utc"]).tzinfo == UTC
    assert quote["last_trade_at_utc"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_followup", [False, True])
async def test_linked_quote_uses_only_evidence_from_its_snapshot(
    tmp_path, monkeypatch, empty_followup
):
    from ib_async import IB

    from scripts import a02_paper_order_evidence as script

    evidence = []
    fixture = script.PaperOrders(lambda step, row: evidence.append((step, row)), tmp_path)
    fixture.contract.conId = 41
    client = IB()
    fixture.client = client
    monkeypatch.setattr(client, "isConnected", lambda: True)
    monkeypatch.setattr(client, "managedAccounts", lambda: [script.ACCOUNT])
    monkeypatch.setattr(client, "reqMarketDataType", lambda _tier: None)
    monkeypatch.setattr(client.client, "getReqId", iter((101, 102)).__next__)

    def send(req_id, *_args):
        if req_id == 101:
            client.wrapper.tcpDataArrived()
            client.wrapper.priceSizeTick(req_id, 66, 40, 1)
            client.wrapper.priceSizeTick(req_id, 67, 41, 1)
            client.wrapper.tcpDataProcessed()
        # No marketDataType callback on either request, and no quote on #102.
        client.wrapper.tickSnapshotEnd(req_id)

    monkeypatch.setattr(client.client, "reqMktData", send)
    await fixture.linked_preflight(35, 34, 50)
    if empty_followup:
        with pytest.raises(ValueError, match="finite bid and ask"):
            await fixture.linked_preflight(35, 34, 50)
        assert len(evidence) == 1
    else:
        assert evidence[0][1]["market_data_type"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "effects"),
    [
        (None, ["cancel", "sell"]),
        ("different holding", []),
        ("other working order", []),
        ("wire terms changed", []),
        ("wrong owner", []),
        ("unconfirmed cancel", ["cancel"]),
        ("cancelled with fill", ["cancel"]),
        ("late after cancel", ["cancel"]),
        ("position changed after cancel", ["cancel"]),
        ("order appeared before sale", ["cancel"]),
        ("sale unconfirmed", ["cancel", "sell"]),
        ("omitted holding without sale evidence", ["cancel", "sell"]),
        ("not flat", ["cancel", "sell"]),
        ("order appeared during final proof", ["cancel", "sell"]),
    ],
)
async def test_close_only_uses_one_owned_cancel_and_one_sale(tmp_path, monkeypatch, fault, effects):
    from copy import copy
    from datetime import datetime
    from hashlib import sha256
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from ib_async import OrderStatus, StopOrder, Trade

    from scripts import a02_paper_order_evidence as script

    actions = []
    journal = {}
    fixture = script.PaperOrders(journal.__setitem__, tmp_path)
    fixture.contract.conId = 4036812
    keeper = StopOrder(
        "SELL",
        20,
        54.02,
        account="DUQ200898",
        clientId=100,
        orderId=28,
        permId=1692346938,
        orderRef="recorded-keeper",
        tif="DAY",
        ocaType=3,
    )
    working = Trade(
        fixture.contract, keeper, OrderStatus(status="PreSubmitted", remaining=20, filled=0)
    )
    terminal = copy(keeper)
    terminal.orderId = terminal.clientId = 0
    terminal.filledQuantity = 5 if fault == "cancelled with fill" else 0
    cancelled = Trade(fixture.contract, terminal, OrderStatus(status="Cancelled"))
    paper_position = {"account": "DUQ200898", "con_id": 4036812, "quantity": 20}
    keeper_row = {"perm_id": 1692346938, "status": "PreSubmitted"}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            minute = 45 if fault == "late after cancel" and actions else 0
            return datetime(2026, 12, 14, 14 if minute == 0 else 15, minute, tzinfo=tz)

    async def book(_label, **_kwargs):
        current = {"positions_cache": [], "positions_callbacks": [], "orders": [], "executions": []}
        if not actions:
            quantity = 19 if fault == "different holding" else 20
            current["positions_callbacks"] = [{**paper_position, "quantity": quantity}]
            current["orders"] = [keeper_row]
            if fault == "other working order":
                current["orders"].append({"perm_id": 999, "status": "Submitted"})
        elif actions == ["cancel"]:
            quantity = 15 if fault == "position changed after cancel" else 20
            current["positions_callbacks"] = [{**paper_position, "quantity": quantity}]
        else:
            if fault in {"not flat", "sale unconfirmed"}:
                current["positions_callbacks"] = [paper_position]
            if fault == "sale unconfirmed":
                current["orders"] = [{"perm_id": 202, "status": "Submitted"}]
            if fault != "omitted holding without sale evidence":
                current["executions"] = [
                    {"perm_id": 202, "side": "SLD", "quantity": 20, "execution_id": "sale"}
                ]
        return current

    def cancel(order):
        assert order is keeper
        actions.append("cancel")

    def place(contract, order):
        assert contract.conId == 4036812
        assert (order.clientId, order.account, order.action) == (100, "DUQ200898", "SELL")
        assert (order.orderType, order.totalQuantity) == ("MKT", 20)
        actions.append("sell")
        order.permId = 202
        status = (
            OrderStatus(status="Cancelled")
            if fault == "sale unconfirmed"
            else OrderStatus(status="Filled", filled=20, remaining=0)
        )
        return Trade(contract, order, status)

    async def raw_orders(_client):
        if actions == ["cancel", "sell"]:
            return [working] if fault == "order appeared during final proof" else []
        if actions:
            return [working] if fault == "order appeared before sale" else []
        if fault == "wire terms changed":
            working.order.auxPrice = 54.03
        if fault == "wrong owner":
            working.order.clientId = 101
        return [working]

    async def completed(_api_only):
        return [] if fault == "unconfirmed cancel" else [cancelled]

    fixture.client = SimpleNamespace(
        client=SimpleNamespace(clientId=100, getReqId=lambda: 29),
        isConnected=lambda: True,
        managedAccounts=lambda: ["DUQ200898"],
        cancelOrder=cancel,
        placeOrder=place,
        reqCompletedOrdersAsync=completed,
        wrapper=SimpleNamespace(_futures={}),
        disconnect=MagicMock(),
    )
    fixture.start = AsyncMock()
    fixture._read = AsyncMock(side_effect=book)
    fixture._fresh_open_orders = AsyncMock(side_effect=raw_orders)
    monkeypatch.setattr(script, "datetime", Clock)
    monkeypatch.setattr(script, "_CLOSE_KEEPER_REF", sha256(b"recorded-keeper").hexdigest())
    monkeypatch.setattr(
        script,
        "session_for",
        lambda *_args: SimpleNamespace(trading_state="continuous", seconds_to_close=2000),
    )

    if fault is None:
        await script.execute_fixture(fixture, "close-only", (None, None, None))
        assert journal["last-verified-holding"] == 0
    else:
        with pytest.raises(ValueError):
            await script.execute_fixture(fixture, "close-only", (None, None, None))
        assert "fixture-failure" in journal
        if fault == "omitted holding without sale evidence":
            assert journal["last-verified-holding"] == 20
            assert journal["final-holding-omitted"]
    assert actions == effects
    fixture.client.disconnect.assert_called_once()
