"""Offline closed-recovery proof and operator decision tests."""

from datetime import UTC, datetime, timedelta

import pytest

from qat.data.broker.adapter import Position, RestingOrder
from qat.domain.oms.exit_recovery import ExitRecovery, ExitRecoveryStore

NOW = datetime(2026, 12, 13, 7, tzinfo=UTC)
ACCOUNT = "DU000000"
CON_ID = 120
SYMBOL = "AAA.AX"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["verified", "older", "working", "reopened", "changed-session", "unrelated", "decline"],
)
async def test_closed_exit_requires_fresh_attributed_proof(tmp_path, case):
    from qat.domain.oms.closed_recovery import ClosedRecoveryReview, ClosingExecution

    record = ExitRecovery(
        SYMBOL,
        10,
        9,
        stage="uncertain",
        capture_account=ACCOUNT,
        capture_con_id=CON_ID,
        captured_at=(
            NOW - (timedelta(days=3) if case == "older" else timedelta(hours=1))
        ).isoformat(),
    )
    store = ExitRecoveryStore(tmp_path / "exit_recovery.json")
    store.put(record)
    order = RestingOrder(
        SYMBOL,
        "81",
        "sell",
        "MKT",
        0,
        "Filled",
        account=ACCOUNT,
        con_id=CON_ID,
        perm_id=81,
        filled_quantity=10,
    )
    receipt = ClosingExecution(
        "execution-81",
        81,
        ACCOUNT,
        CON_ID,
        "sell",
        10,
        NOW - timedelta(minutes=5),
    )

    class Broker:
        session = 7

        def open_order_session(self):
            return self.session

        async def open_orders(self):
            return (
                [
                    RestingOrder(
                        SYMBOL,
                        "82",
                        "sell",
                        "LMT",
                        1,
                        "Submitted",
                        account=ACCOUNT,
                        con_id=CON_ID,
                    )
                ]
                if case == "working"
                else []
            )

        async def execution_positions(self):
            if case == "changed-session":
                self.session += 1
            return (
                [Position(SYMBOL, 10, 10, account=ACCOUNT, con_id=CON_ID)]
                if case == "reopened"
                else []
            )

        async def completed_orders(self):
            return [] if case == "older" else [order]

        async def closing_executions(self, plan):
            if case == "older":
                return []
            if case == "unrelated":
                from dataclasses import replace

                return [replace(receipt, account="DU111111")]
            return [receipt]

    async def flex(plan, now):
        assert case == "older"
        return [receipt]

    review = ClosedRecoveryReview(Broker(), store, flex=flex, clock=lambda: NOW)
    if case in {"verified", "older", "decline"}:
        proof = await review.collect(SYMBOL)
        assert proof.source == ("Flex and TWS API" if case == "older" else "TWS API")
        assert SYMBOL in store.plans
        if case == "decline":
            return
        await review.clear(proof, operator="DS")
        assert ExitRecoveryStore(store.path).plans == {}
        assert "execution-81" in (tmp_path / "exit_recovery_reviews.jsonl").read_text()
    else:
        with pytest.raises(ValueError):
            await review.collect(SYMBOL)
        assert SYMBOL in store.plans


def test_flex_refuses_incomplete_coverage_and_preserves_exact_execution():
    from xml.etree import ElementTree
    from zoneinfo import ZoneInfo

    from qat.data.broker.flex_recovery import _executions

    plan = ExitRecovery(SYMBOL, 10, 9, capture_account=ACCOUNT, capture_con_id=CON_ID)
    report = ElementTree.fromstring(
        '<FlexQueryResponse><FlexStatements><FlexStatement accountId="DU000000" '
        'fromDate="20261210" toDate="20261212"><Trades>'
        '<Trade accountId="DU000000" conid="120" ibExecID="execution-81" buySell="SELL" '
        'quantity="-10" dateTime="20261212;100000" />'
        "</Trades></FlexStatement></FlexStatements></FlexQueryResponse>"
    )
    rows = _executions(report, plan, ZoneInfo("Australia/Sydney"), "2026-12-10", "2026-12-12")
    assert [(row.execution_id, row.quantity, row.side) for row in rows] == [
        ("execution-81", 10, "sell")
    ]
    with pytest.raises(ValueError, match="does not cover"):
        _executions(report, plan, ZoneInfo("Australia/Sydney"), "2026-12-09", "2026-12-12")
