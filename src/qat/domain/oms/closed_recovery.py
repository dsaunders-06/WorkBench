"""Reconcile a closed IBKR position to a durable exit intent before operator clearance."""

from __future__ import annotations

import asyncio
import json
import math
import os
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from qat.data.broker.adapter import BrokerAdapter, Position, RestingOrder
from qat.domain.decision_journal import JOURNAL_FILENAME, DecisionJournal
from qat.domain.oms.exit_recovery import ExitRecovery, ExitRecoveryStore
from qat.domain.oms.resting_orders import TERMINAL_STATUSES

SYDNEY = ZoneInfo("Australia/Sydney")


@dataclass(frozen=True, slots=True)
class ClosingExecution:
    execution_id: str
    perm_id: int
    account: str
    con_id: int
    side: str
    quantity: float
    executed_at: datetime


@dataclass(frozen=True, slots=True)
class FlexExecutionHistory:
    # Inclusive start and exclusive end of the statement's dated interval.
    covered_from: datetime
    covered_until: datetime
    executions: tuple[ClosingExecution, ...]


@dataclass(frozen=True, slots=True)
class ClosedExitProof:
    plan: ExitRecovery
    session: int
    holding_row_present: bool
    completed_orders: tuple[RestingOrder, ...]
    executions: tuple[ClosingExecution, ...]
    source: str
    account: str
    con_id: int
    window_start: str
    window_source: str
    weaker_attribution: bool
    gateway_day: date
    flex_coverage: tuple[datetime, datetime] | None


class ClosedRecoveryReview:
    def __init__(
        self,
        broker: BrokerAdapter,
        store: ExitRecoveryStore,
        *,
        flex: Callable[[ExitRecovery, datetime], Awaitable[FlexExecutionHistory]],
        clock: Callable[[], datetime],
        timeout: float = 60.0,
    ) -> None:
        self.broker = broker
        self.store = store
        self.flex = flex
        self.clock = clock
        self.timeout = timeout

    async def _verify_book(self, plan: ExitRecovery, session: int) -> bool:
        positions = getattr(self.broker, "execution_positions", None)
        read_session = getattr(self.broker, "open_order_session", None)
        if not callable(positions) or not callable(read_session):
            raise ValueError("Completed positions and a correlated order session are required.")
        orders = await self.broker.open_orders()
        if any(
            (
                order.symbol == plan.symbol
                or (order.account, order.con_id) == (plan.capture_account, plan.capture_con_id)
            )
            and order.status not in TERMINAL_STATUSES
            for order in orders
        ):
            raise ValueError("A working or unresolved order still exists for this recovery plan.")
        rows: list[Position] = await positions()
        relevant = [
            row
            for row in rows
            if row.symbol == plan.symbol
            or row.identity == (plan.capture_account, plan.capture_con_id)
        ]
        if relevant and (
            len(relevant) != 1
            or not relevant[0].qat_holding
            or relevant[0].quantity != 0
            or relevant[0].identity != (plan.capture_account, plan.capture_con_id)
        ):
            raise ValueError("The completed position request does not confirm the holding is flat.")
        if read_session() != session:
            raise ValueError("The open-order session changed during the recovery review.")
        return bool(relevant)

    @staticmethod
    def _closing_fills(
        plan: ExitRecovery,
        receipts: list[ClosingExecution],
        since: datetime,
        now: datetime,
    ) -> tuple[ClosingExecution, ...]:
        unique: dict[str, ClosingExecution] = {}
        for row in receipts:
            if (
                (row.account, row.con_id) != (plan.capture_account, plan.capture_con_id)
                or row.executed_at.tzinfo is None
                or row.executed_at.utcoffset() is None
                or row.executed_at > now
                or not row.execution_id
                or not math.isfinite(row.quantity)
                or row.quantity <= 0
            ):
                raise ValueError("An execution could not be attributed to the plan.")
            if row.executed_at <= since:
                continue
            prior = unique.get(row.execution_id)
            if prior is not None:
                if (row.side, row.quantity, row.executed_at) != (
                    prior.side,
                    prior.quantity,
                    prior.executed_at,
                ) or (row.perm_id and prior.perm_id and row.perm_id != prior.perm_id):
                    raise ValueError("Execution sources disagree on a closing fill.")
                if prior.perm_id:
                    continue
            unique[row.execution_id] = row
        ordered = tuple(
            sorted(unique.values(), key=lambda row: (row.executed_at, row.execution_id))
        )
        if any(row.side != "sell" for row in ordered):
            raise ValueError("The broker recorded a new buy after the recovery capture.")
        # IBKR issues a changed suffix for an execution correction. Never sum
        # two retained versions of one execution as if they were separate fills.
        keys = {row.execution_id.rsplit(".", 1)[0] for row in ordered}
        if len(keys) != len(ordered):
            raise ValueError("The closing execution history contains revisions.")
        return ordered

    def _legacy_window(self, plan: ExitRecovery) -> tuple[datetime, str]:
        if plan.captured_at:
            return datetime.fromisoformat(plan.captured_at), "saved plan capture time"
        ids = {plan.approval_order_id, plan.replacement_app_order_id} - {None, ""}
        journal = DecisionJournal(self.store.path.parent)
        candidates = []
        for row in journal.entries() if ids else []:
            order_id = row.get("order_id")
            if row.get("symbol") != plan.symbol or order_id not in ids:
                continue
            try:
                stamp = datetime.fromisoformat(row.get("timestamp") or "")
            except (TypeError, ValueError):
                continue
            if stamp.utcoffset() is not None:
                candidates.append((stamp, f"{JOURNAL_FILENAME} ({order_id})"))
        if candidates:
            return min(candidates)
        return self.store.legacy_snapshot_time(), "exit_recovery.json snapshot last-write time"

    @staticmethod
    def _receipt_terms(row: ClosingExecution) -> tuple[str, str, float, datetime, str, int]:
        if row.executed_at.utcoffset() is None:
            raise ValueError("An execution has no verified timezone.")
        return (
            row.execution_id,
            row.side,
            row.quantity,
            row.executed_at.astimezone(UTC),
            row.account,
            row.con_id,
        )

    def _review_time(self, gateway_day: date) -> datetime:
        now = self.clock()
        if now.utcoffset() is None or now.astimezone(SYDNEY).date() != gateway_day:
            raise ValueError("The Sydney execution day changed during recovery review.")
        return now

    async def _gateway_receipts(
        self,
        plan: ExitRecovery,
        read: Callable[[ExitRecovery, datetime], Awaitable[list[ClosingExecution]]],
        day_start: datetime,
        since: datetime,
    ) -> list[ClosingExecution]:
        rows = await read(plan, max(day_start, since))
        if any(row.executed_at.utcoffset() is None for row in rows):
            raise ValueError("A Gateway execution has no verified timezone.")
        return [row for row in rows if row.executed_at >= day_start]

    async def _archive(
        self, plan: ExitRecovery, since: datetime, day_start: datetime, now: datetime
    ) -> FlexExecutionHistory:
        historical = since < day_start
        days = (
            f"{since.astimezone(SYDNEY).date()} through " f"{day_start.date() - timedelta(days=1)}"
        )
        try:
            history = await self.flex(plan, now)
        except ValueError as exc:
            if historical:
                raise ValueError(
                    f"Activity Flex could not cover the earlier Sydney dates {days}. {exc}"
                ) from exc
            raise ValueError(
                f"No matching Flex execution is available for this Sydney day. {exc}"
            ) from exc
        if (
            not isinstance(history, FlexExecutionHistory)
            or history.covered_from.utcoffset() is None
            or history.covered_until.utcoffset() is None
            or not history.covered_from < history.covered_until <= now
        ):
            raise ValueError("Activity Flex did not provide a dated statement interval.")
        if historical and not (
            history.covered_from <= since and history.covered_until >= day_start
        ):
            raise ValueError(f"Activity Flex does not cover the earlier Sydney dates {days}.")
        if any(
            row.executed_at.utcoffset() is None
            or not history.covered_from <= row.executed_at < history.covered_until
            or (row.account, row.con_id) != (plan.capture_account, plan.capture_con_id)
            for row in history.executions
        ):
            raise ValueError(
                "A Flex execution falls outside its verified account, contract or dates."
            )
        return history

    async def collect(self, symbol: str) -> ClosedExitProof:
        plan = self.store.plans.get(symbol)
        if plan is None:
            raise ValueError("There is no exit recovery plan for this symbol.")
        stored = plan
        weaker = not plan.capture_account or plan.capture_con_id <= 0 or not plan.captured_at
        since, window_source = self._legacy_window(plan)
        now = self.clock()
        if since.utcoffset() is None or now.utcoffset() is None or since > now:
            raise ValueError("The plan's capture time cannot be verified.")
        gateway_day = now.astimezone(SYDNEY).date()
        day_start = datetime.combine(gateway_day, time.min, SYDNEY)
        session_read = getattr(self.broker, "open_order_session", None)
        completed_read = getattr(self.broker, "completed_orders", None)
        execution_read = getattr(self.broker, "closing_executions", None)
        session = session_read() if callable(session_read) else None
        if (
            not isinstance(session, int)
            or not callable(session_read)
            or not callable(completed_read)
            or not callable(execution_read)
        ):
            raise ValueError("The broker cannot provide correlated terminal orders and executions.")
        async with asyncio.timeout(self.timeout):
            if weaker:
                resolve = getattr(self.broker, "recovery_identity", None)
                if not callable(resolve):
                    raise ValueError(
                        "The broker cannot qualify the account and contract for this plan."
                    )
                account, con_id = await resolve(plan.symbol)
                if (
                    not account
                    or con_id <= 0
                    or plan.capture_account not in {"", account}
                    or plan.capture_con_id not in {0, con_id}
                ):
                    raise ValueError(
                        "The qualified recovery account or contract conflicts with the plan."
                    )
                plan = replace(
                    plan,
                    capture_account=account,
                    capture_con_id=con_id,
                    captured_at=since.isoformat(),
                )
            await self._verify_book(plan, session)
            completed: list[RestingOrder] = await completed_read()
            recent = await self._gateway_receipts(plan, execution_read, day_start, since)
            current_fills = self._closing_fills(plan, recent, since, self._review_time(gateway_day))
            current_quantity = sum(row.quantity for row in current_fills)
            if current_quantity > plan.quantity + 1e-6:
                raise ValueError("Attributed closing fills exceed the captured position.")
            terminal_ids = {row.perm_id for row in completed}
            needs_flex = since < day_start or any(
                fill.perm_id <= 0 or fill.perm_id not in terminal_ids for fill in current_fills
            )
            archived = await self._archive(plan, since, day_start, now) if needs_flex else None

            # Read executions again after the archive request. A completed
            # same-session book check must still be the last broker read.
            recent = await self._gateway_receipts(plan, execution_read, day_start, since)
            checked_at = self._review_time(gateway_day)
            if session_read() != session:
                raise ValueError("The open-order session changed during the recovery review.")
            current_fills = self._closing_fills(plan, recent, since, checked_at)
            archive_rows = archived.executions if archived is not None else ()
            matched_flex = {self._receipt_terms(row) for row in archive_rows}
            if any(
                row.perm_id <= 0 and self._receipt_terms(row) not in matched_flex
                for row in current_fills
            ):
                raise ValueError(
                    "A closing fill without a permanent order ID lacks a matching Flex execution."
                )
            gateway_terms = {self._receipt_terms(row) for row in current_fills}
            if any(
                row.executed_at >= day_start
                and since < row.executed_at <= checked_at
                and self._receipt_terms(row) not in gateway_terms
                for row in archive_rows
            ):
                raise ValueError(
                    "Flex and Gateway disagree on an execution in the current Sydney day."
                )

            earlier = [row for row in archive_rows if row.executed_at < day_start]
            fills = self._closing_fills(plan, [*earlier, *current_fills], since, checked_at)
            if not math.isclose(
                sum(row.quantity for row in fills),
                plan.quantity,
                rel_tol=0,
                abs_tol=1e-6,
            ):
                raise ValueError("Attributed closing fills do not equal the captured position.")

            by_perm: dict[int, float] = {}
            for fill in fills:
                if fill.perm_id > 0:
                    by_perm[fill.perm_id] = by_perm.get(fill.perm_id, 0.0) + fill.quantity

            relevant: list[RestingOrder] = []
            for perm_id, quantity in by_perm.items():
                terminal = [row for row in completed if row.perm_id == perm_id]
                if not terminal and archived is not None:
                    # Old completed orders can be beyond TWS retention. Only
                    # account-scoped Flex history can supply that old execution.
                    if all(
                        self._receipt_terms(fill) in matched_flex
                        for fill in fills
                        if fill.perm_id == perm_id
                    ):
                        continue
                    raise ValueError("A recent closing order has no completed broker record.")
                if (
                    len(terminal) != 1
                    or terminal[0].status not in {"Filled", "Cancelled", "ApiCancelled"}
                    or terminal[0].side.lower() != "sell"
                    or terminal[0].filled_quantity is None
                    or (terminal[0].account, terminal[0].con_id)
                    != (plan.capture_account, plan.capture_con_id)
                    or not math.isclose(
                        terminal[0].filled_quantity,
                        quantity,
                        rel_tol=0,
                        abs_tol=1e-6,
                    )
                ):
                    raise ValueError(
                        "A closing execution does not match a unique completed sell order."
                    )
                relevant.append(terminal[0])
            seen = await self._verify_book(plan, session)
            self._review_time(gateway_day)
        if self.store.plans.get(symbol) != stored:
            raise ValueError("The saved plan changed during the recovery review.")
        return ClosedExitProof(
            stored,
            session,
            seen,
            tuple(sorted(relevant, key=lambda row: row.perm_id)),
            fills,
            "Flex and TWS API" if archived is not None else "TWS API",
            plan.capture_account,
            plan.capture_con_id,
            since.isoformat(),
            window_source,
            weaker,
            gateway_day,
            (archived.covered_from, archived.covered_until) if archived is not None else None,
        )

    def _append(self, operator: str, proof: ClosedExitProof, result: str) -> None:
        path = self.store.path.with_name("exit_recovery_reviews.jsonl")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "operator": operator,
                        "time_utc": self.clock().astimezone(UTC).isoformat(),
                        "result": result,
                        "proof": asdict(proof),
                    },
                    default=lambda value: value.isoformat(),
                )
                + "\n"
            )
            handle.flush()
            os.fsync(handle.fileno())

    async def clear(self, proof: ClosedExitProof, *, operator: str) -> None:
        operator = operator.strip()
        if not operator:
            raise ValueError("An attributed operator decision is required.")
        current = await self.collect(proof.plan.symbol)
        if current != proof or self.store.plans.get(proof.plan.symbol) != proof.plan:
            raise ValueError("The reviewed evidence changed. Review the updated proof.")
        self._append(operator, proof, "authorized")
        self.store.remove(proof.plan.symbol)
        try:
            self._append(operator, proof, "cleared")
        except OSError:
            raise OSError(
                "The plan was cleared and authorized. The final audit append failed."
            ) from None
