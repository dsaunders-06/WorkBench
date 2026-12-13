"""Reconcile a closed IBKR position to a durable exit intent before operator clearance."""

from __future__ import annotations

import asyncio
import json
import math
import os
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime

from qat.data.broker.adapter import BrokerAdapter, Position, RestingOrder
from qat.domain.decision_journal import JOURNAL_FILENAME, DecisionJournal
from qat.domain.oms.exit_recovery import ExitRecovery, ExitRecoveryStore
from qat.domain.oms.resting_orders import TERMINAL_STATUSES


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


class ClosedRecoveryReview:
    def __init__(
        self,
        broker: BrokerAdapter,
        store: ExitRecoveryStore,
        *,
        flex: Callable[[ExitRecovery, datetime], Awaitable[list[ClosingExecution]]],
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
        session_read = getattr(self.broker, "open_order_session", None)
        completed_read = getattr(self.broker, "completed_orders", None)
        execution_read = getattr(self.broker, "closing_executions", None)
        session = session_read() if callable(session_read) else None
        if (
            not isinstance(session, int)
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
            recent: list[ClosingExecution] = await execution_read(plan)
            fills = self._closing_fills(plan, recent, since, now)
            current_quantity = sum(row.quantity for row in fills)
            if current_quantity > plan.quantity + 1e-6:
                raise ValueError("Attributed closing fills exceed the captured position.")
            terminal_ids = {row.perm_id for row in completed}
            history = current_quantity < plan.quantity - 1e-6 or any(
                fill.perm_id <= 0 or fill.perm_id not in terminal_ids for fill in fills
            )
            archived: list[ClosingExecution] = []
            if history:
                archived = await self.flex(plan, now)
                fills = self._closing_fills(plan, [*archived, *recent], since, now)
            if not math.isclose(
                sum(row.quantity for row in fills),
                plan.quantity,
                rel_tol=0,
                abs_tol=1e-6,
            ):
                raise ValueError("Attributed closing fills do not equal the captured position.")
            archived_ids = {row.execution_id for row in archived}
            by_perm: dict[int, float] = {}
            for fill in fills:
                if fill.perm_id > 0:
                    by_perm[fill.perm_id] = by_perm.get(fill.perm_id, 0.0) + fill.quantity
                elif not history:
                    raise ValueError("The execution lacks its broker permanent order identifier.")
            relevant: list[RestingOrder] = []
            for perm_id, quantity in by_perm.items():
                terminal = [row for row in completed if row.perm_id == perm_id]
                if not terminal and history:
                    # Old completed orders can be beyond TWS retention. Only
                    # account-scoped Flex history can supply that old execution.
                    if all(
                        fill.execution_id in archived_ids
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
        if self.store.plans.get(symbol) != stored:
            raise ValueError("The saved plan changed during the recovery review.")
        return ClosedExitProof(
            stored,
            session,
            seen,
            tuple(sorted(relevant, key=lambda row: row.perm_id)),
            fills,
            "Flex and TWS API" if history else "TWS API",
            plan.capture_account,
            plan.capture_con_id,
            since.isoformat(),
            window_source,
            weaker,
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
