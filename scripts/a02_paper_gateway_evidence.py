"""Approval-gated paper Gateway evidence. No QAT runtime or order entry."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from typing import Any

from ib_async import IB, ExecutionFilter, StartupFetch, StartupFetchALL

HOST, PORT, CLIENT_ID = "127.0.0.1", 4002, 99
PAPER_TWS_PORT = 7497
ACCOUNT = "DUQ200898"
TIMEOUT = 4
SYMBOL, QUANTITY = "BHP", 20
APPROVALS = {
    "startup": "A02 paper Gateway startup timing",
    "explicit-zero": "A02 paper Gateway explicit-zero evidence",
}
ROOT = Path(__file__).resolve().parents[1]


def _deny_order(*args: Any, **kwargs: Any) -> None:
    raise PermissionError("This evidence probe cannot place, modify, bind or cancel orders.")


class PaperEvidenceClient(IB):
    def __init__(self) -> None:
        super().__init__()
        self.timings: list[dict[str, Any]] = []
        for name in (
            "reqPositionsAsync",
            "reqAccountUpdatesAsync",
            "reqAccountUpdatesMultiAsync",
            "reqExecutionsAsync",
            "reqCompletedOrdersAsync",
            "reqAllOpenOrdersAsync",
        ):
            setattr(self, name, self._measured(name, getattr(self, name)))
        self.reqOpenOrdersAsync = _deny_order
        self.client.reqOpenOrders = _deny_order
        for name in (
            "placeOrder",
            "cancelOrder",
            "reqGlobalCancel",
            "exerciseOptions",
            "reqAutoOpenOrders",
        ):
            setattr(self, name, _deny_order)
            setattr(self.client, name, _deny_order)

    def require_paper(self) -> None:
        if self.managedAccounts() != [ACCOUNT]:
            raise PermissionError("The Gateway did not report the approved single paper account.")

    def _measured(self, name: str, request: Any) -> Any:
        async def measure(*args: Any, **kwargs: Any) -> Any:
            clock = monotonic()
            row: dict[str, Any] = {
                "request": name,
                "started_utc": datetime.now(UTC).isoformat(),
                "outcome": "incomplete",
            }
            self.timings.append(row)
            try:
                self.require_paper()
                result = await request(*args, **kwargs)
                row["outcome"] = "completed"
                return result
            except asyncio.CancelledError:
                row["outcome"] = "deadline expired or interrupted"
                raise
            except Exception as exc:
                row["outcome"] = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                row["seconds"] = monotonic() - clock

        return measure

    async def connect_paper(self, *, port: int = PORT, full_startup: bool = False) -> None:
        if port not in {PORT, PAPER_TWS_PORT}:
            raise ValueError("Only the approved loopback paper ports may be used.")
        start = len(self.timings)
        await self.connectAsync(
            HOST,
            port,
            CLIENT_ID,
            timeout=TIMEOUT,
            readonly=not full_startup,
            account=ACCOUNT,
            raiseSyncErrors=True,
            fetchFields=StartupFetchALL & ~StartupFetch.ORDERS_OPEN,
        )
        self.require_paper()
        phases = self.timings[start:]
        if any(row["outcome"] != "completed" for row in phases):
            raise ConnectionError("A startup request did not complete successfully.")
        if full_startup and not any(row["request"] == "reqCompletedOrdersAsync" for row in phases):
            raise ConnectionError("The completed-order startup phase was skipped.")


async def startup(report: dict[str, Any]) -> None:
    client = PaperEvidenceClient()
    for phase in ("initial", "reconnect"):
        first_request = len(client.timings)
        trial: dict[str, Any] = {
            "phase": phase,
            "started_utc": datetime.now(UTC).isoformat(),
        }
        report["trials"].append(trial)
        clock = monotonic()
        try:
            await client.connect_paper(full_startup=True)
            trial["startup_seconds"] = monotonic() - clock
            trial["strict_connection"] = "completed"
            orders = await asyncio.wait_for(client.reqAllOpenOrdersAsync(), TIMEOUT)
            trial["completed_account_wide_order_count"] = len(orders)
        except Exception as exc:
            trial.setdefault("startup_seconds", monotonic() - clock)
            trial.setdefault("strict_connection", "failed")
            trial["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            trial["requests"] = client.timings[first_request:]
            client.disconnect()


async def capture(
    client: PaperEvidenceClient, con_id: int, *, account_wide: bool = False
) -> dict[str, Any]:
    if not client.isConnected():
        raise ConnectionError("The evidence session disconnected.")
    clock = monotonic()
    orders = await asyncio.wait_for(client.reqAllOpenOrdersAsync(), TIMEOUT)
    positions = await asyncio.wait_for(client.reqPositionsAsync(), TIMEOUT)
    fills = await asyncio.wait_for(
        client.reqExecutionsAsync(ExecutionFilter(acctCode=ACCOUNT)), TIMEOUT
    )
    return {
        "captured_utc": datetime.now(UTC).isoformat(),
        "seconds": monotonic() - clock,
        "positions_callbacks": [
            {"account": pos.account, "con_id": pos.contract.conId, "quantity": pos.position}
            for pos in positions
            if account_wide or pos.contract.conId == con_id
        ],
        "positions_cache": [
            {"account": pos.account, "con_id": pos.contract.conId, "quantity": pos.position}
            for pos in client.positions()
            if account_wide or pos.contract.conId == con_id
        ],
        "orders": [
            {
                "perm_id": trade.order.permId,
                "status": trade.orderStatus.status,
                **(
                    {
                        "account": trade.order.account,
                        "con_id": trade.contract.conId,
                        "symbol": trade.contract.symbol,
                        "client_id": trade.order.clientId,
                        "order_id": trade.order.orderId,
                        "side": trade.order.action,
                        "type": trade.order.orderType,
                        "quantity": trade.order.totalQuantity,
                        "remaining": trade.orderStatus.remaining,
                        "filled": trade.orderStatus.filled,
                    }
                    if account_wide
                    else {}
                ),
            }
            for trade in orders
            if account_wide or trade.contract.conId == con_id
        ],
        "executions": [
            {
                "execution_id": fill.execution.execId,
                "perm_id": fill.execution.permId,
                "side": fill.execution.side,
                "quantity": fill.execution.shares,
                "raw_time": str(fill.execution.time),
            }
            for fill in fills
            if fill.contract.conId == con_id and fill.execution.acctNumber == ACCOUNT
        ],
    }


def position_outcome(snapshot: dict[str, Any], quantity: int) -> str:
    if snapshot["orders"]:
        raise ValueError("BHP has an open order. Stop and request DS review.")
    rows = snapshot["positions_callbacks"]
    cache = snapshot.get("positions_cache", [])
    if any(row["account"] != ACCOUNT or row["quantity"] != quantity for row in cache):
        raise ValueError("The position cache contradicts the approved stage.")
    if not rows and quantity == 0:
        return "omitted"
    if len(rows) == 1 and rows[0]["account"] == ACCOUNT and rows[0]["quantity"] == quantity:
        return "explicit_zero" if quantity == 0 else "holding_confirmed"
    raise ValueError("The completed BHP position response differs from the approved stage.")


def validate_executions(snapshot: dict[str, Any], seen: set[str], sides: set[str]) -> set[str]:
    rows = snapshot["executions"]
    new = [row for row in rows if row["execution_id"] not in seen]
    new_ids = {row["execution_id"] for row in new}
    perm_ids = {row["perm_id"] for row in new}
    if (
        not new
        or len(new) != len(new_ids)
        or not all(new_ids)
        or len(perm_ids) != 1
        or next(iter(perm_ids)) <= 0
        or any(row["side"] not in sides or row["quantity"] <= 0 for row in new)
        or sum(row["quantity"] for row in new) != QUANTITY
    ):
        raise ValueError("The execution response does not identify one approved full fill.")
    return seen | new_ids


async def explicit_zero(report: dict[str, Any]) -> None:
    from ib_async import Stock

    client = PaperEvidenceClient()
    report["requests"] = client.timings
    try:
        await client.connect_paper(port=PAPER_TWS_PORT)
        contracts = await asyncio.wait_for(
            client.qualifyContractsAsync(Stock(SYMBOL, "SMART", "AUD", primaryExchange="ASX")),
            TIMEOUT,
        )
        if len(contracts) != 1 or contracts[0].conId <= 0:
            raise ValueError("BHP did not qualify as one ASX contract.")
        con_id = contracts[0].conId
        report["con_id"] = con_id
        report["stages"] = {}
        seen: set[str] = set()
        for stage, quantity, prompt in (
            ("before", 0, None),
            (
                "bought",
                QUANTITY,
                "After DS confirms the approved BUY filled in full, type CAPTURE: ",
            ),
            ("flat", 0, "After DS confirms the approved SELL filled in full, type CAPTURE: "),
        ):
            if prompt is not None and await asyncio.to_thread(input, prompt) != "CAPTURE":
                raise ValueError("DS stopped the evidence capture.")
            snapshot = await capture(client, con_id)
            report["stages"][stage] = snapshot
            snapshot["position_outcome"] = position_outcome(snapshot, quantity)
            if stage == "before":
                seen = {row["execution_id"] for row in snapshot["executions"]}
                print("Baseline captured. DS may now place the approved BHP BUY.")
            elif stage == "bought":
                seen = validate_executions(snapshot, seen, {"BOT", "BUY"})
                print("Holding captured. DS may now place the approved BHP SELL.")
            else:
                sale_ids = validate_executions(snapshot, seen, {"SLD", "SELL"}) - seen
        client.disconnect()
        await client.connect_paper(port=PAPER_TWS_PORT)
        fresh = await capture(client, con_id)
        report["stages"]["flat_after_reconnect"] = fresh
        fresh["position_outcome"] = position_outcome(fresh, 0)
        if not sale_ids.issubset({row["execution_id"] for row in fresh["executions"]}):
            raise ValueError("The reconnect capture did not confirm the sale executions.")
    finally:
        client.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", choices=APPROVALS)
    parser.add_argument("--approval", required=True)
    parser.add_argument("--approved-commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.approval != APPROVALS[args.request]:
        parser.error("The named DS approval must match the requested evidence.")
    output = args.output.resolve()
    if any((parent / ".git").exists() for parent in output.parents):
        parser.error("Choose a new private evidence path outside Git.")
    commit = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        text=True,
        timeout=10,
    ).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", args.approved_commit) or commit != args.approved_commit:
        parser.error("HEAD does not match the full commit named in the approval.")
    dirty = subprocess.check_output(
        ["git", "-C", str(ROOT), "status", "--porcelain=v1", "--untracked-files=all"],
        text=True,
        timeout=10,
    )
    if dirty:
        parser.error("The evidence checkout is dirty.")
    report = {
        "commit": commit,
        "approved_commit": args.approved_commit,
        "approval": args.approval,
        "ib_async": version("ib_async"),
        "host": HOST,
        "port": PORT if args.request == "startup" else PAPER_TWS_PORT,
        "client_id": CLIENT_ID,
        "account": ACCOUNT,
        "order_writes_blocked": True,
        "ib_async_readonly_flag": args.request != "startup",
        "timeout_seconds": TIMEOUT,
        "trials": [],
    }
    with output.open("x", encoding="utf-8") as evidence:
        try:
            asyncio.run(startup(report) if args.request == "startup" else explicit_zero(report))
        except Exception as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            json.dump(report, evidence, indent=2)
            evidence.write("\n")
    print(output)
    return int("error" in report or any("error" in trial for trial in report["trials"]))


if __name__ == "__main__":
    raise SystemExit(main())
