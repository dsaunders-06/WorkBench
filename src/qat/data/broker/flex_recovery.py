"""Bounded retrieval of an already configured IBKR activity Flex query."""

from __future__ import annotations

import asyncio
from datetime import datetime
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import requests

from qat.domain.oms.closed_recovery import ClosingExecution
from qat.domain.oms.exit_recovery import ExitRecovery
from qat.security import get_secret

_BASE = "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService"


async def closing_flex_executions(plan: ExitRecovery, now: datetime) -> list[ClosingExecution]:
    return await asyncio.to_thread(_request, plan, now)


def _request(plan: ExitRecovery, now: datetime) -> list[ClosingExecution]:
    from time import sleep

    token = get_secret("IBKR_FLEX_TOKEN")
    query_id = get_secret("IBKR_FLEX_QUERY_ID")
    zone = get_secret("IBKR_FLEX_TIMEZONE")
    if not token or not query_id or not query_id.isdecimal() or not zone:
        raise ValueError(
            "No pre-authorized IBKR Flex activity query is available for this recovery."
        )
    timezone = ZoneInfo(zone)
    since = datetime.fromisoformat(plan.captured_at)
    day_from, day_to = since.astimezone(timezone).date(), now.astimezone(timezone).date()

    def document(endpoint: str, params: dict[str, str]) -> ElementTree.Element:
        try:
            with requests.get(
                f"{_BASE}/{endpoint}",
                params={**params, "t": token or "", "v": "3"},
                timeout=(5, 8),
                allow_redirects=False,
                stream=True,
            ) as response:
                if response.status_code != 200:
                    raise ValueError("IBKR Flex did not return a successful report response.")
                body = bytearray()
                for chunk in response.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > 10_000_000:
                        raise ValueError("IBKR Flex report exceeded the recovery size limit.")
            return ElementTree.fromstring(body)
        except (requests.RequestException, ElementTree.ParseError):
            raise ValueError("The IBKR Flex report could not be retrieved or parsed.") from None

    start = document(
        "SendRequest",
        {
            "q": query_id,
            "fd": day_from.strftime("%Y%m%d"),
            "td": day_to.strftime("%Y%m%d"),
        },
    )
    ref = start.findtext("ReferenceCode") or ""
    if start.findtext("Status") != "Success" or not ref.isdecimal():
        raise ValueError("IBKR Flex did not accept the activity report request.")
    for attempt in range(3):
        report = document("GetStatement", {"q": ref})
        if report.tag == "FlexQueryResponse":
            return _executions(report, plan, timezone, day_from.isoformat(), day_to.isoformat())
        if report.findtext("ErrorCode") != "1019" or attempt == 2:
            break
        sleep(2)
    raise ValueError("The requested Flex activity report was unavailable.")


def _executions(
    report: ElementTree.Element,
    plan: ExitRecovery,
    timezone: ZoneInfo,
    start: str,
    end: str,
) -> list[ClosingExecution]:
    statements = [
        node
        for node in report.findall(".//FlexStatement")
        if node.get("accountId") == plan.capture_account
    ]
    if len(statements) != 1:
        raise ValueError("IBKR Flex did not return one statement for the captured account.")
    statement = statements[0]
    start_day = datetime.strptime(statement.get("fromDate", ""), "%Y%m%d").date().isoformat()
    end_day = datetime.strptime(statement.get("toDate", ""), "%Y%m%d").date().isoformat()
    if start_day > start or end_day < end:
        raise ValueError("IBKR Flex report does not cover the requested plan history.")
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
    return records
