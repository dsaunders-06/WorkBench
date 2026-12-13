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
    [
        "verified",
        "older",
        "older-complete",
        "terminal-aged-out",
        "legacy",
        "legacy-snapshot",
        "working",
        "reopened",
        "changed-session",
        "unrelated",
        "decline",
    ],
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
            NOW - (timedelta(days=3) if case.startswith("older") else timedelta(hours=1))
        ).isoformat(),
    )
    store = ExitRecoveryStore(tmp_path / "exit_recovery.json")
    if case == "legacy":
        from dataclasses import replace

        record = replace(
            record,
            capture_account="",
            capture_con_id=0,
            captured_at="",
            replacement_app_order_id="legacy-stop",
        )
        (tmp_path / "decision_journal.csv").write_text(
            "timestamp,order_id,symbol,side\n"
            f"{(NOW - timedelta(hours=1)).isoformat()},legacy-stop,{SYMBOL},sell\n"
        )
    if case == "legacy-snapshot":
        from dataclasses import replace

        record = replace(record, capture_account="", capture_con_id=0, captured_at="")
    store.put(record)
    if case == "legacy-snapshot":
        from os import utime

        stamp = (NOW - timedelta(hours=1)).timestamp()
        utime(store.path, (stamp, stamp))
        store = ExitRecoveryStore(store.path)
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

        async def recovery_identity(self, symbol):
            assert symbol == SYMBOL
            return ACCOUNT, CON_ID

        async def completed_orders(self):
            return [] if case in {"older", "terminal-aged-out"} else [order]

        async def closing_executions(self, plan):
            assert (plan.capture_account, plan.capture_con_id) == (ACCOUNT, CON_ID)
            if case == "older":
                return []
            if case == "unrelated":
                from dataclasses import replace

                return [replace(receipt, account="DU111111")]
            return [receipt]

    async def flex(plan, now):
        from dataclasses import replace

        assert case in {"older", "terminal-aged-out"}
        return [replace(receipt, perm_id=0)]

    review = ClosedRecoveryReview(Broker(), store, flex=flex, clock=lambda: NOW)
    if case in {
        "verified",
        "older",
        "older-complete",
        "terminal-aged-out",
        "legacy",
        "legacy-snapshot",
        "decline",
    }:
        proof = await review.collect(SYMBOL)
        assert proof.source == (
            "Flex and TWS API" if case in {"older", "terminal-aged-out"} else "TWS API"
        )
        if case in {"legacy", "legacy-snapshot"}:
            assert proof.weaker_attribution
            assert proof.window_source == (
                "decision_journal.csv (legacy-stop)"
                if case == "legacy"
                else "exit_recovery.json snapshot last-write time"
            )
            assert proof.window_start == (NOW - timedelta(hours=1)).isoformat()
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
