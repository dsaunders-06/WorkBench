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
