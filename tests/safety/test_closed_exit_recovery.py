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
        "older-api-only",
        "terminal-aged-out",
        "legacy",
        "legacy-snapshot",
        "working",
        "reopened",
        "changed-session",
        "working-after-executions",
        "unrelated",
        "decline",
    ],
)
async def test_closed_exit_requires_fresh_attributed_proof(tmp_path, case):
    from qat.domain.oms.closed_recovery import (
        ClosedRecoveryReview,
        ClosingExecution,
        FlexExecutionHistory,
    )

    record = ExitRecovery(
        SYMBOL,
        10,
        9,
        stage="uncertain",
        capture_account=ACCOUNT,
        capture_con_id=CON_ID,
        captured_at=(
            NOW
            - (
                timedelta(days=3)
                if case.startswith("older")
                else timedelta(hours=4) if case == "terminal-aged-out" else timedelta(hours=1)
            )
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
        NOW - (timedelta(hours=3) if case == "terminal-aged-out" else timedelta(minutes=5)),
    )

    class Broker:
        session = 7
        execution_reads = 0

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
                or (case == "working-after-executions" and self.execution_reads >= 2)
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
            self.execution_reads += 1
            assert (plan.capture_account, plan.capture_con_id) == (ACCOUNT, CON_ID)
            if case == "older":
                return []
            if case == "unrelated":
                from dataclasses import replace

                return [replace(receipt, account="DU111111")]
            if case == "older-api-only":
                from dataclasses import replace

                return [replace(receipt, executed_at=receipt.executed_at - timedelta(days=1))]
            return [receipt]

    async def flex(plan, now):
        from dataclasses import replace

        assert case in {"older", "older-complete", "older-api-only", "terminal-aged-out"}
        rows = ()
        until = datetime(2026, 12, 12, 13, tzinfo=UTC)
        if case == "older":
            rows = (
                replace(receipt, perm_id=0, executed_at=receipt.executed_at - timedelta(days=1)),
            )
        if case == "terminal-aged-out":
            rows = (replace(receipt, perm_id=0),)
            until = NOW.replace(hour=5)
        return FlexExecutionHistory(NOW - timedelta(days=4), until, rows)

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
            "Flex and TWS API"
            if case in {"older", "older-complete", "terminal-aged-out"}
            else "TWS API"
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
    assert [(row.execution_id, row.quantity, row.side) for row in rows.executions] == [
        ("execution-81", 10, "sell")
    ]
    with pytest.raises(ValueError, match="does not cover"):
        _executions(report, plan, ZoneInfo("Australia/Sydney"), "2026-12-09", "2026-12-12")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["aged", "aged-short-statement", "aged-sydney-gap", "zero-perm"])
async def test_closed_exit_requires_complete_history_and_specific_flex_match(tmp_path, case):
    from unittest.mock import AsyncMock

    from qat.domain.oms.closed_recovery import (
        ClosedRecoveryReview,
        ClosingExecution,
        FlexExecutionHistory,
    )

    perm_id = 81 if case.startswith("aged") else 0
    record = ExitRecovery(
        SYMBOL,
        10,
        9,
        capture_account=ACCOUNT,
        capture_con_id=CON_ID,
        captured_at=(
            NOW - (timedelta(days=3) if case.startswith("aged") else timedelta(hours=1))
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
        perm_id,
        ACCOUNT,
        CON_ID,
        "sell",
        10,
        NOW - timedelta(minutes=5),
    )

    class Broker:
        open_orders = AsyncMock(return_value=[])
        execution_positions = AsyncMock(return_value=[])
        completed_orders = AsyncMock(return_value=[order])
        closing_executions = AsyncMock(return_value=[receipt])

        def open_order_session(self):
            return 7

    async def flex(_plan, _now):
        if case == "aged":
            raise ValueError("The Activity Flex statement could not be retrieved.")
        return FlexExecutionHistory(
            NOW - timedelta(days=4 if case == "aged-sydney-gap" else 1),
            datetime(2026, 12, 12, 11 if case == "aged-sydney-gap" else 13, tzinfo=UTC),
            (),
        )

    review = ClosedRecoveryReview(Broker(), store, flex=flex, clock=lambda: NOW)
    with pytest.raises(ValueError, match="earlier Sydney dates|matching Flex execution"):
        proof = await review.collect(SYMBOL)
        await review.clear(proof, operator="DS")
    assert ExitRecoveryStore(store.path).plans == {SYMBOL: record}
    assert not (tmp_path / "exit_recovery_reviews.jsonl").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["id", "side", "quantity", "time", "lost-on-recheck", "matched"])
async def test_zero_perm_receipt_requires_exact_flex_match_at_each_review(tmp_path, fault):
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from qat.domain.oms import closed_recovery

    # This Sydney-afternoon trade falls before the prior New York reporting
    # day's midnight. An Activity report can overlap the current Sydney day.
    stamp = NOW.replace(hour=4)
    since = (stamp - timedelta(hours=1)).isoformat()
    record = ExitRecovery(
        SYMBOL,
        10,
        9,
        capture_account=ACCOUNT,
        capture_con_id=CON_ID,
        captured_at=since,
    )
    store = ExitRecoveryStore(tmp_path / "exit_recovery.json")
    store.put(record)
    receipt = closed_recovery.ClosingExecution(
        "execution-81",
        0,
        ACCOUNT,
        CON_ID,
        "sell",
        10,
        stamp,
    )

    class Broker:
        open_orders = AsyncMock(return_value=[])
        execution_positions = AsyncMock(return_value=[])
        completed_orders = AsyncMock(return_value=[])
        closing_executions = AsyncMock(return_value=[receipt])

        def open_order_session(self):
            return 7

    def history(rows):
        return closed_recovery.FlexExecutionHistory(
            covered_from=NOW - timedelta(days=1),
            covered_until=NOW.replace(hour=5),
            executions=tuple(rows),
        )

    mismatches = {
        "id": {"execution_id": "execution-82"},
        "side": {"side": "buy"},
        "quantity": {"quantity": 9},
        "time": {"executed_at": stamp - timedelta(seconds=1)},
    }
    flex_read = AsyncMock(
        side_effect=[
            history([replace(receipt, **mismatches.get(fault, {}))]),
            history([] if fault == "lost-on-recheck" else [receipt]),
        ]
    )
    review = closed_recovery.ClosedRecoveryReview(
        Broker(), store, flex=flex_read, clock=lambda: NOW
    )
    if fault in mismatches:
        with pytest.raises(ValueError):
            await review.collect(SYMBOL)
    else:
        proof = await review.collect(SYMBOL)
        if fault == "matched":
            await review.clear(proof, operator="DS")
            assert ExitRecoveryStore(store.path).plans == {}
            assert flex_read.await_count == 2
            return
        with pytest.raises(ValueError, match="matching Flex execution"):
            await review.clear(proof, operator="DS")
        assert flex_read.await_count == 2
    assert ExitRecoveryStore(store.path).plans == {SYMBOL: record}
    assert not (tmp_path / "exit_recovery_reviews.jsonl").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("dtd_response", [0, 1])
async def test_flex_query_refuses_doctype_in_either_response(monkeypatch, dtd_response):
    from unittest.mock import Mock

    from qat.data import flex_reporting as flex

    roots = ["FlexStatementResponse", "FlexQueryResponse"]
    payloads = [
        b"<FlexStatementResponse><Status>Success</Status>"
        b"<ReferenceCode>123</ReferenceCode></FlexStatementResponse>",
        b'<FlexQueryResponse><FlexStatement accountId="DU000000">'
        b"<Trades/></FlexStatement></FlexQueryResponse>",
    ]
    root = roots[dtd_response]
    payloads[dtd_response] = (
        f"<!DOCTYPE {root} [<!ELEMENT {root} ANY>]>".encode() + payloads[dtd_response]
    )
    responses = [Mock(status=200, **{"read.return_value": payload}) for payload in payloads]
    connection = Mock()
    connection.getresponse.side_effect = responses
    monkeypatch.setattr(flex, "HTTPSConnection", Mock(return_value=connection))

    config = flex.FlexConfiguration("fixture-token", "42", "Australia/Sydney")
    with pytest.raises(ValueError, match="IBKR Flex report could not be retrieved or parsed"):
        await flex.test_flex_query(config, "DU000000")

    assert connection.request.call_count == dtd_response + 1
    assert connection.close.call_count == dtd_response + 1


def test_flex_activity_requests_only_prior_reporting_dates(monkeypatch):
    from xml.etree import ElementTree

    from qat.data import flex_reporting
    from qat.data.broker import flex_recovery

    record = ExitRecovery(
        SYMBOL,
        10,
        9,
        capture_account=ACCOUNT,
        capture_con_id=CON_ID,
        captured_at=(NOW - timedelta(days=3)).isoformat(),
    )
    config = flex_reporting.FlexConfiguration("token", "42", "Australia/Sydney")
    monkeypatch.setattr(flex_recovery, "load_flex_configuration", lambda: config)

    def report(_config, **dates):
        assert dates == {"fd": "20261210", "td": "20261212"}
        return ElementTree.fromstring(
            '<FlexQueryResponse><FlexStatement accountId="DU000000" '
            'fromDate="20261210" toDate="20261212"><Trades/></FlexStatement></FlexQueryResponse>'
        )

    monkeypatch.setattr(flex_recovery, "fetch_activity_report", report)
    history = flex_recovery._request(record, NOW)
    assert history.covered_until == datetime(2026, 12, 12, 13, tzinfo=UTC)
    assert history.executions == ()
