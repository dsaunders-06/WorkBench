"""Bounded retrieval of an already configured IBKR activity Flex query."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, time, timedelta
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlencode
from xml import etree
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from defusedxml import DefusedXmlException, ElementTree

from qat.domain.oms.closed_recovery import SYDNEY, ClosingExecution, FlexExecutionHistory
from qat.domain.oms.exit_recovery import ExitRecovery
from qat.security import get_secret, set_secret

_HOST = "ndcdyn.interactivebrokers.com"
_PATH = "/AccountManagement/FlexWebService"
_KEY = "IBKR_FLEX_CONFIG"
_MAX_BYTES = 10_000_000


@dataclass(frozen=True)
class FlexConfiguration:
    token: str = field(repr=False)
    query_id: str
    timezone: str

    def validate(self) -> None:
        if not self.token or not self.query_id.isascii() or not self.query_id.isdecimal():
            raise ValueError("A Flex token and numeric query ID are required.")
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError(
                "Enter the report's IANA timezone, such as Australia/Sydney."
            ) from None


def load_flex_configuration() -> FlexConfiguration:
    raw = get_secret(_KEY)
    if raw is not None:
        try:
            return FlexConfiguration(**json.loads(raw))
        except (TypeError, ValueError):
            raise ValueError("The stored Flex configuration could not be read.") from None
    return FlexConfiguration(
        get_secret("IBKR_FLEX_TOKEN") or "",
        get_secret("IBKR_FLEX_QUERY_ID") or "",
        get_secret("IBKR_FLEX_TIMEZONE") or "",
    )


def save_flex_configuration(config: FlexConfiguration) -> None:
    config.validate()
    set_secret(_KEY, json.dumps(asdict(config)))


async def test_flex_query(config: FlexConfiguration, account: str) -> None:
    if not account:
        raise ValueError("Configure the IBKR account before testing its Flex query.")
    config.validate()
    report = await asyncio.to_thread(_report, config)
    _account_statement(report, account)


def _document(endpoint: str, token: str, params: dict[str, str]) -> etree.ElementTree.Element:
    # Use a fixed TLS origin and no redirects or HTTP debug logging. The token is
    # required in IBKR's query string and must never appear in a surfaced error.
    connection = HTTPSConnection(_HOST, timeout=8)
    try:
        query = urlencode({**params, "t": token, "v": "3"})
        connection.request("GET", f"{_PATH}/{endpoint}?{query}", headers={"User-Agent": "QAT"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("IBKR Flex did not return a successful report response.")
        body = response.read(_MAX_BYTES + 1)
        if len(body) > _MAX_BYTES:
            raise ValueError("IBKR Flex report exceeded the recovery size limit.")
        return ElementTree.fromstring(body, forbid_dtd=True)
    except (OSError, HTTPException, ElementTree.ParseError, DefusedXmlException):
        raise ValueError("The IBKR Flex report could not be retrieved or parsed.") from None
    finally:
        connection.close()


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
    report = _report(config, fd=day_from.strftime("%Y%m%d"), td=day_to.strftime("%Y%m%d"))
    return _executions(report, plan, timezone, day_from.isoformat(), day_to.isoformat())


def _report(config: FlexConfiguration, **dates: str) -> etree.ElementTree.Element:
    from time import sleep

    start = _document("SendRequest", config.token, {"q": config.query_id, **dates})
    ref = start.findtext("ReferenceCode") or ""
    if start.findtext("Status") != "Success" or not ref.isdecimal():
        code = start.findtext("ErrorCode") or ""
        suffix = f" (IBKR code {code})" if code.isascii() and code.isdecimal() else ""
        raise ValueError(f"IBKR Flex did not accept the activity report request{suffix}.")
    for attempt in range(3):
        report = _document("GetStatement", config.token, {"q": ref})
        if report.tag == "FlexQueryResponse":
            return report
        if report.findtext("ErrorCode") != "1019" or attempt == 2:
            break
        sleep(2)
    raise ValueError("The requested Flex activity report was unavailable.")


def _account_statement(
    report: etree.ElementTree.Element, account: str
) -> etree.ElementTree.Element:
    statements = [
        node for node in report.findall(".//FlexStatement") if node.get("accountId") == account
    ]
    if len(statements) != 1:
        raise ValueError("IBKR Flex did not return one statement for the configured account.")
    if statements[0].find("Trades") is None:
        raise ValueError("The configured IBKR Flex template does not include detailed trades.")
    return statements[0]


def _executions(
    report: etree.ElementTree.Element,
    plan: ExitRecovery,
    timezone: ZoneInfo,
    start: str,
    end: str,
) -> FlexExecutionHistory:
    statement = _account_statement(report, plan.capture_account)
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
