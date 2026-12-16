"""Read-only IBKR Flex reporting and credentials, independent of trading."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass, field
from http.client import HTTPException, HTTPSConnection
from threading import Event
from urllib.parse import urlencode
from xml import etree
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from defusedxml import DefusedXmlException, ElementTree

from qat.security import get_secret, set_secret

_HOST = "ndcdyn.interactivebrokers.com"
_PATH = "/AccountManagement/FlexWebService"
_KEY = "IBKR_FLEX_CONFIG"
_MAX_BYTES = 10_000_000


class FlexReportCancelled(Exception):
    """The operator closed the test before another report request was sent."""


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


async def test_flex_query(
    config: FlexConfiguration, account: str, *, stop: Event | None = None
) -> None:
    if not account:
        raise ValueError("Configure the IBKR account before testing its Flex query.")
    config.validate()
    report = await asyncio.to_thread(fetch_activity_report, config, stop=stop)
    activity_statement(report, account)


def _document(
    endpoint: str, token: str, params: dict[str, str], stop: Event | None
) -> etree.ElementTree.Element:
    # Use a fixed TLS origin and no redirects or HTTP debug logging. The token is
    # required in IBKR's query string and must never appear in a surfaced error.
    connection = HTTPSConnection(_HOST, timeout=8)
    try:
        query = urlencode({**params, "t": token, "v": "3"})
        if stop is not None and stop.is_set():
            raise FlexReportCancelled()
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


def fetch_activity_report(
    config: FlexConfiguration, *, stop: Event | None = None, **dates: str
) -> etree.ElementTree.Element:
    from time import sleep

    start = _document("SendRequest", config.token, {"q": config.query_id, **dates}, stop)
    ref = start.findtext("ReferenceCode") or ""
    if start.findtext("Status") != "Success" or not ref.isdecimal():
        code = start.findtext("ErrorCode") or ""
        suffix = f" (IBKR code {code})" if code.isascii() and code.isdecimal() else ""
        raise ValueError(f"IBKR Flex did not accept the activity report request{suffix}.")
    for attempt in range(3):
        report = _document("GetStatement", config.token, {"q": ref}, stop)
        if report.tag == "FlexQueryResponse":
            return report
        if report.findtext("ErrorCode") != "1019" or attempt == 2:
            break
        if stop is None:
            sleep(2)
        elif stop.wait(2):
            raise FlexReportCancelled()
    raise ValueError("The requested Flex activity report was unavailable.")


def activity_statement(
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
