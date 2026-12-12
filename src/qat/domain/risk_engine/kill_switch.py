"""Kill-switch (spec §H/§18.2): trips on daily-loss, drawdown-from-HWM,
data-staleness, broker-reconciliation-mismatch, or a manual trigger. Halts
new orders and overrides every strategy and the AI layer - always visible
in the UI, never silently suppressed.

KillSwitch is a plain, framework-free state machine so it's trivially
testable in isolation; KillSwitchEngine is a thin bus-wired wrapper that
subscribes to the existing DataStaleEvent/KillSwitchEvent (both declared in
events.py since M1) and trips the shared KillSwitch instance.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from qat.domain.bus import EventBus
from qat.domain.events import KillSwitchEvent

logger = logging.getLogger(__name__)


_FILENAME = "kill_switch.json"
_OVERRIDE_JOURNAL = "kill_switch_overrides.jsonl"


@dataclass(frozen=True, slots=True)
class ExecutionReconciliationHold:
    symbol: str
    acknowledged_buys: dict[str, tuple[float, float]]
    known_quantities: dict[str, float | None]
    since: str
    rebased_at: str
    observed_at: str
    difference: float

    def __post_init__(self) -> None:
        stamps = [
            datetime.fromisoformat(value)
            for value in (self.since, self.rebased_at, self.observed_at)
        ]
        if (
            not isinstance(self.symbol, str)
            or not self.symbol
            or any(stamp.utcoffset() is None for stamp in stamps)
            or stamps != sorted(stamps)
            or not math.isfinite(self.difference)
            or self.difference <= 0
            or not isinstance(self.acknowledged_buys, dict)
            or not self.acknowledged_buys
            or not isinstance(self.known_quantities, dict)
        ):
            raise ValueError("Invalid execution reconciliation hold")
        for confirmed, missing in self.acknowledged_buys.values():
            if not (
                math.isfinite(confirmed) and math.isfinite(missing) and 0 < missing <= confirmed
            ):
                raise ValueError("Invalid acknowledged buy quantities")
        if any(
            value is not None and (not math.isfinite(value) or value < 0)
            for value in self.known_quantities.values()
        ):
            raise ValueError("Invalid stored execution receipt quantity")

    @property
    def reason(self) -> str:
        buys = ", ".join(
            f"{order_id} ({confirmed:g} shares)"
            for order_id, (confirmed, _) in sorted(self.acknowledged_buys.items())
        )
        return (
            f"{self.symbol}: acknowledged buy {buys} may have been netted by an omitted "
            "offsetting sell. Reset requires reqExecutions evidence that accounts for the buy "
            "and the position change, including any sell that offset the buy before the refresh, "
            "followed by a completed position request that agrees with the OMS."
        )


class KillSwitch:
    """The halt, and it now SURVIVES A RESTART (item 32).

    It did not until 25 August. `_tripped` lived in memory and `runtime`
    constructed a bare one every launch, so a halt meant to hold until a human
    decided held only until the next start - and was then cleared **silently**,
    with no line anywhere saying a halt had been discarded. It was found the
    embarrassing way: the handoff said the switch was tripped, advice was given
    on that basis, and the operator pointed at the app reporting INACTIVE. Two
    restarts that morning had cleared it.

    The M50/M140 family: *this state did not survive a restart*. Both
    `PositionAnomalyStore` and `RestingOrderAnomalyStore` already persist for
    exactly this reason. The most consequential state in the application was
    the one that did not.

    `data_dir=None` keeps the old in-memory behaviour, so every existing test
    and the replay session are untouched.
    """

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self._tripped = False
        self._reason: str | None = None
        self._execution_holds: dict[str, ExecutionReconciliationHold] = {}
        self._invalid_execution_hold = False
        self._verified_execution_holds = False
        self._execution_evidence_revision = 0
        self._state_sha256: str | None = None
        self._last_execution_override_id: str | None = None
        self._unreadable_state_base64: str | None = None
        self._listeners: list[Callable[[], None]] = []
        self._path = Path(data_dir) / _FILENAME if data_dir is not None else None
        self._load()

    def _load(self) -> None:
        """Restore a halt, LOUDLY, or say nothing if there was none.

        CRITICAL rather than WARNING: an operator who does not notice this
        believes the account is trading when it is halted, which is the
        mirror of the failure that created this item.

        An unreadable state starts halted so protective recovery can still run.
        """
        if self._path is None:
            return
        try:
            content = self._path.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError:
            self._restore_unreadable_state()
            return
        self._state_sha256 = hashlib.sha256(content).hexdigest()
        try:
            raw = json.loads(content.decode("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Invalid kill-switch state")
        except (ValueError, RecursionError):
            self._unreadable_state_base64 = base64.b64encode(content).decode("ascii")
            self._restore_unreadable_state()
            return
        tripped = raw.get("tripped")
        cases = raw.get("execution_holds", [])
        archived = raw.get("unreadable_state_base64")
        self._invalid_execution_hold = (
            bool(raw.get("execution_holds_invalid"))
            or archived is not None
            or not isinstance(tripped, bool)
            or (not tripped and bool(cases))
        )
        self._load_execution_holds(cases)
        override_id = raw.get("last_execution_override_id")
        if override_id is not None:
            try:
                if not isinstance(override_id, str) or not self._journal_contains_override(
                    override_id
                ):
                    raise ValueError("DS override record is missing from the audit journal")
            except (OSError, ValueError):
                self._invalid_execution_hold = True
                logger.exception("Could not verify stored DS execution override journal record")
            else:
                self._last_execution_override_id = override_id
        if not tripped and not self._invalid_execution_hold:
            return
        self._tripped = True
        self._reason = str(raw.get("reason") or "restored from a previous session")
        if self._invalid_execution_hold:
            self._unreadable_state_base64 = (
                archived if isinstance(archived, str) else base64.b64encode(content).decode("ascii")
            )
        logger.critical(
            "KILL-SWITCH RESTORED FROM THE PREVIOUS SESSION: %s. The halt was NOT cleared "
            "by this restart - order flow is still halted and stays halted until a human "
            "resets it.",
            self.reason,
        )

    def _load_execution_holds(self, cases: object) -> None:
        if not isinstance(cases, list):
            self._invalid_execution_hold = True
            return
        for case in cases:
            try:
                hold = ExecutionReconciliationHold(**case)
                if hold.symbol in self._execution_holds:
                    raise ValueError("Duplicate execution hold symbol")
            except (TypeError, ValueError, OverflowError):
                self._invalid_execution_hold = True
                logger.exception("Unable to restore an execution reconciliation hold")
                continue
            self._execution_holds[hold.symbol] = hold

    def _restore_unreadable_state(self) -> None:
        self._tripped = True
        self._reason = "Stored kill-switch state could not be read"
        self._invalid_execution_hold = True
        logger.exception("Could not read %s. Starting halted pending DS review.", self._path)

    def _journal_contains_override(self, override_id: str) -> bool:
        if self._path is None:
            return False
        with self._path.with_name(_OVERRIDE_JOURNAL).open("rb") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    logger.warning(
                        "Ignoring unreadable historical execution override journal entry"
                    )
                    continue
                if (
                    isinstance(record, dict)
                    and record.get("id") == override_id
                    and record.get("event") == "execution_reconciliation_override_authorized"
                ):
                    return True
        return False

    def _save(self) -> None:
        """Written on every change, not at shutdown: the restart this exists
        for is the one nobody planned."""
        if self._path is None:
            return
        payload: dict[str, object] = {"tripped": self._tripped, "reason": self._reason}
        if self._execution_holds:
            payload["execution_holds"] = [asdict(hold) for hold in self.execution_holds]
        if self._invalid_execution_hold:
            payload["execution_holds_invalid"] = True
            if self._unreadable_state_base64 is not None:
                payload["unreadable_state_base64"] = self._unreadable_state_base64
        if self._last_execution_override_id is not None:
            payload["last_execution_override_id"] = self._last_execution_override_id
        content = json.dumps(payload, indent=2).encode("utf-8")
        temporary = self._path.with_suffix(".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self._path)
            self._state_sha256 = hashlib.sha256(content).hexdigest()
        except OSError:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise

    def add_listener(self, listener: Callable[[], None]) -> None:
        """Called synchronously whenever the switch trips or is reset.

        A plain callback rather than a bus event, for two reasons. It fires on
        EVERY path structurally - the direct trip() calls from staleness and
        the Risk Console previously published nothing, so views of the switch
        silently disagreed with it, and patching each call site would leave the
        next one to be added just as silent. And it needs no running event
        loop, where an async publish from a Qt slot depends on one existing.
        """
        self._listeners.append(listener)

    def _notify(self) -> None:
        for listener in self._listeners:
            try:
                listener()
            except Exception:  # noqa: BLE001 - a bad listener must not block a halt
                logger.exception("A kill-switch listener failed")

    @property
    def tripped(self) -> bool:
        return self._tripped

    @property
    def reason(self) -> str | None:
        reasons = [hold.reason for hold in self.execution_holds]
        if self._invalid_execution_hold:
            reasons.append("Stored execution reconciliation requirements could not be read.")
        return "\n".join(filter(None, [self._reason, *reasons])) or None

    @property
    def execution_holds(self) -> tuple[ExecutionReconciliationHold, ...]:
        return tuple(self._execution_holds.values())

    @property
    def reset_blocking_reason(self) -> str | None:
        if self._invalid_execution_hold or (
            self._execution_holds and not self._verified_execution_holds
        ):
            return self.reason
        return None

    @property
    def state_sha256(self) -> str | None:
        """Fingerprint of the loaded or last successfully written state."""
        return self._state_sha256

    def override_execution_reconciliation(
        self,
        *,
        operator: str,
        ds_approval_ref: str,
        reason: str,
        state_sha256: str,
        evidence_path: Path,
        evidence_sha256: str,
        evidence_reference: str,
        reconciliation_summary: str,
    ) -> str:
        """Journal DS's evidence decision under the offline application lock.

        The caller attests to unavailable history and independent reconciliation.
        This removes the execution hold and keeps the kill switch tripped.
        """
        if not all(
            value.strip()
            for value in (operator, ds_approval_ref, evidence_reference, reconciliation_summary)
        ):
            raise ValueError(
                "Named operator, DS approval, evidence citation and reconciliation summary "
                "are required"
            )
        eligible = (
            reason == "record-unreadable"
            if self._invalid_execution_hold
            else reason == "history-unavailable" and bool(self._execution_holds)
        )
        if not self._tripped or not self.reset_blocking_reason or not eligible:
            raise ValueError(
                "Override reason does not match a blocked execution-reconciliation hold"
            )
        if self._path is None or self._state_sha256 != state_sha256.strip().lower():
            raise ValueError("DS-reviewed kill-switch state SHA-256 is required")
        original = self._path.read_bytes()
        if hashlib.sha256(original).hexdigest() != self._state_sha256:
            raise ValueError("Kill-switch state changed since it was loaded")

        journal = self._path.with_name(_OVERRIDE_JOURNAL)
        if evidence_path.resolve() in (self._path.resolve(), journal.resolve()):
            raise ValueError(
                "Independent evidence must be separate from the kill-switch state and journal"
            )
        with evidence_path.open("rb") as handle:
            if not handle.read(1):
                raise ValueError("Independent evidence file is empty")
            handle.seek(0)
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if digest == self._state_sha256 or digest != evidence_sha256.strip().lower():
            raise ValueError("Independent evidence file does not match the reviewed SHA-256")

        override_id = uuid4().hex
        record: dict[str, object] = {
            "event": "execution_reconciliation_override_authorized",
            "id": override_id,
            "at_utc": datetime.now(UTC).isoformat(),
            "operator": operator.strip(),
            "ds_approval_ref": ds_approval_ref.strip(),
            "reason": reason,
            "evidence_reference": evidence_reference.strip(),
            "evidence_sha256": digest,
            "reconciliation_summary": reconciliation_summary.strip(),
            "prior_state_sha256": self._state_sha256,
            "prior_reason": self.reason,
            "symbols": sorted(self._execution_holds) if not self._invalid_execution_hold else [],
        }
        if self._invalid_execution_hold:
            record["unreadable_state_base64"] = base64.b64encode(original).decode("ascii")
            record["preserved_symbols"] = sorted(self._execution_holds)
        with journal.open("a+b") as handle:
            if handle.tell():
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    raise ValueError("Execution override journal has an incomplete last record")
            handle.write((json.dumps(record) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())

        previous = (
            self._reason,
            self._execution_holds,
            self._invalid_execution_hold,
            self._last_execution_override_id,
            self._unreadable_state_base64,
        )
        self._reason = (
            f"{self._reason}\nDS execution-reconciliation override {override_id} recorded. "
            "Operator reset required."
        )
        if reason == "history-unavailable":
            self._execution_holds = {}
        self._invalid_execution_hold = False
        self._last_execution_override_id = override_id
        self._unreadable_state_base64 = None
        try:
            self._save()
        except OSError:
            (
                self._reason,
                self._execution_holds,
                self._invalid_execution_hold,
                self._last_execution_override_id,
                self._unreadable_state_base64,
            ) = previous
            raise
        self._verified_execution_holds = False
        self._execution_evidence_revision += 1
        logger.warning(
            "DS execution-reconciliation override %s recorded by %s (approval %s)",
            override_id,
            operator,
            ds_approval_ref,
        )
        self._notify()
        return override_id

    def require_execution_reconciliation(self, hold: ExecutionReconciliationHold) -> None:
        if hold.symbol in self._execution_holds:
            return
        self._execution_holds[hold.symbol] = hold
        self.invalidate_execution_reconciliation()
        if not self._tripped:
            self.trip("IBKR execution reconciliation mismatch")
            return
        if self._invalid_execution_hold and self._state_sha256 is None:
            logger.critical(
                "Cannot persist a new execution hold without reading the existing state"
            )
            self._notify()
            return
        try:
            self._save()
        except OSError:
            logger.critical("Could not persist execution reconciliation hold", exc_info=True)
            raise
        finally:
            self._notify()

    @property
    def execution_evidence_revision(self) -> int:
        return self._execution_evidence_revision

    def invalidate_execution_reconciliation(self) -> None:
        if self._execution_holds:
            self._verified_execution_holds = False
            self._execution_evidence_revision += 1

    def verify_execution_reconciliation(self, revision: int) -> None:
        self._verified_execution_holds = revision == self._execution_evidence_revision

    def trip(self, reason: str) -> None:
        """Halt new order flow, and say so.

        Logged, because a halt is the single most important state change the
        application can undergo and it previously wrote nothing at all - a
        session could stop trading and the log would show only the silence
        that followed.

        Ignoring a repeat trip is deliberate on both counts. The staleness
        detector fires every few seconds, so without this the log would be
        flooded and, worse, the ORIGINAL cause would be overwritten - "data
        staleness" replacing "daily loss limit" loses the fact that actually
        mattered.
        """
        self.invalidate_execution_reconciliation()
        if self._tripped:
            return
        self._tripped = True
        self._reason = reason
        logger.warning("KILL-SWITCH TRIPPED: %s", self.reason)
        try:
            self._save()
        except OSError:
            logger.critical(
                "OPERATOR ACTION REQUIRED: kill-switch trip could not be persisted; "
                "the app remains halted and must not trade after restart",
                exc_info=True,
            )
            self._notify()
            raise
        self._notify()

    def check_daily_loss(
        self, day_start_equity: float, current_equity: float, limit_pct: float
    ) -> None:
        if day_start_equity <= 0:
            return
        loss_pct = (day_start_equity - current_equity) / day_start_equity
        if loss_pct >= limit_pct:
            self.trip(f"Daily loss {loss_pct:.2%} >= limit {limit_pct:.2%}")

    def check_drawdown(
        self, high_water_mark: float, current_equity: float, limit_pct: float
    ) -> None:
        if high_water_mark <= 0:
            return
        drawdown_pct = (high_water_mark - current_equity) / high_water_mark
        if drawdown_pct >= limit_pct:
            self.trip(f"Drawdown {drawdown_pct:.2%} >= limit {limit_pct:.2%}")

    def check_reconciliation(self) -> None:
        self.trip("Broker reconciliation mismatch")

    def trigger_manual(self, operator: str) -> None:
        self.trip(f"Manual trigger by {operator}")

    def reset(self, operator: str) -> bool:
        """Explicit human-attributed action required to clear a tripped switch."""
        if self.reset_blocking_reason:
            logger.warning(
                "Kill-switch reset by %s blocked: %s", operator, self.reset_blocking_reason
            )
            return False
        previous_reason, previous_holds = self._reason, self._execution_holds
        self._tripped = False
        self._reason = None
        self._execution_holds = {}
        try:
            self._save()
        except OSError:
            self._tripped = True
            self._reason = previous_reason
            self._execution_holds = previous_holds
            logger.critical(
                "OPERATOR ACTION REQUIRED: kill-switch reset by %s failed to persist; "
                "the app remains halted",
                operator,
                exc_info=True,
            )
            raise
        self._verified_execution_holds = False
        if previous_reason is not None:
            logger.warning(
                "Kill-switch reset by %s - order flow resumes (was: %s)",
                operator,
                previous_reason,
            )
        self._notify()
        return True


class KillSwitchEngine:
    """Engine (per domain.orchestrator.Engine protocol)."""

    name = "kill-switch-engine"

    def __init__(self, bus: EventBus, kill_switch: KillSwitch) -> None:
        self.bus = bus
        self.kill_switch = kill_switch

    async def start(self) -> None:
        # DataStaleEvent is deliberately NOT subscribed (M28a). A stale quote
        # on one thin ticker is a reason to stop trading that ticker, not to
        # halt the account: every trip this rail ever produced was a false
        # positive, and the operator had to suppress it with a 69-hour
        # threshold to keep sessions running. Feed death is a different
        # question, measured on receive time and reported by
        # MarketDataFeedEvent.
        self.bus.subscribe(KillSwitchEvent, self._on_kill_switch_event)

    async def stop(self) -> None:
        self.bus.unsubscribe(KillSwitchEvent, self._on_kill_switch_event)

    async def _on_kill_switch_event(self, event: KillSwitchEvent) -> None:
        self.kill_switch.trip(f"{event.reason} (triggered by {event.triggered_by})")
