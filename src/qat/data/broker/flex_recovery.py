"""Interpret IBKR Activity Flex reports as closed-recovery execution evidence."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time, timedelta
from xml import etree
from zoneinfo import ZoneInfo

from qat.data.flex_reporting import (
    activity_statement,
    fetch_activity_report,
    load_flex_configuration,
)
from qat.domain.oms.closed_recovery import SYDNEY, ClosingExecution, FlexExecutionHistory
from qat.domain.oms.exit_recovery import ExitRecovery


async def closing_flex_executions(plan: ExitRecovery, now: datetime) -> FlexExecutionHistory:
    return await asyncio.to_thread(_request, plan, now)


def _request(plan: ExitRecovery, now: datetime) -> FlexExecutionHistory:
    config = load_flex_configuration()
    config.validate()
    timezone = ZoneInfo(config.timezone)
    since = datetime.fromisoformat(plan.captured_at)
    day_from = since.astimezone(timezone).date()
    sydney_midnight = datetime.combine(now.astimezone(SYDNEY).date(), time.min, SYDNEY)
    last_prior_sydney_day = (
        (sydney_midnight - timedelta(microseconds=1)).astimezone(timezone).date()
    )
    latest_activity_date = now.astimezone(timezone).date() - timedelta(days=1)
    day_to = min(last_prior_sydney_day, latest_activity_date)
    if day_from > day_to:
        raise ValueError("The plan starts after the last usable Activity Flex reporting date.")
    report = fetch_activity_report(
        config, fd=day_from.strftime("%Y%m%d"), td=day_to.strftime("%Y%m%d")
    )
    return _executions(report, plan, timezone, day_from.isoformat(), day_to.isoformat())


def _executions(
    report: etree.ElementTree.Element,
    plan: ExitRecovery,
    timezone: ZoneInfo,
    start: str,
    end: str,
) -> FlexExecutionHistory:
    statement = activity_statement(report, plan.capture_account)
    try:
        start_day = datetime.strptime(statement.get("fromDate", ""), "%Y%m%d").date()
        end_day = datetime.strptime(statement.get("toDate", ""), "%Y%m%d").date()
        first = datetime.combine(start_day, time.min, timezone).astimezone(UTC)
        after = datetime.combine(end_day + timedelta(days=1), time.min, timezone).astimezone(UTC)
    except (ValueError, OverflowError):
        raise ValueError("IBKR Flex did not return valid statement dates.") from None
    if start_day.isoformat() > start or end_day.isoformat() < end:
        raise ValueError(
            f"IBKR Flex report does not cover the requested plan history {start} through {end}."
        )
    trades = statement.find("Trades")
    if trades is None:
        raise ValueError("The configured IBKR Flex template does not include detailed trades.")
    records = []
    for row in trades.findall("Trade"):
        if row.get("conid") != str(plan.capture_con_id):
            continue
        stamp = datetime.strptime(row.get("dateTime", ""), "%Y%m%d;%H%M%S")
        if (
            stamp.replace(tzinfo=timezone, fold=0).utcoffset()
            != stamp.replace(tzinfo=timezone, fold=1).utcoffset()
        ):
            raise ValueError(
                "A Flex execution time is ambiguous in the approved reporting timezone."
            )
        records.append(
            ClosingExecution(
                execution_id=row.get("ibExecID", ""),
                perm_id=0,
                account=row.get("accountId", ""),
                con_id=plan.capture_con_id,
                side=row.get("buySell", "").lower(),
                quantity=abs(float(row.get("quantity", "nan"))),
                executed_at=stamp.replace(tzinfo=timezone),
            )
        )
    return FlexExecutionHistory(first, after, tuple(records))
