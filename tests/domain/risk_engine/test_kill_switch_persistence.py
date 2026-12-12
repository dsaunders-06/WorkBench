"""A halt must survive a restart, and say so either way (item 32).

Found on 25 August the embarrassing way. The handoff said "THE KILL SWITCH IS
TRIPPED ... it is SAFE to reset", advice was given on that basis, and the
operator pointed at the app reporting INACTIVE. It had been cleared by that
morning's two restarts, not by anyone: `KillSwitch` held `_tripped` in memory
and persisted nothing, and `runtime.py` constructs a bare one every launch.

So a halt meant to hold until a human decides held only until the next start,
and was then cleared **silently** - no line in any log saying a halt had been
discarded.

This is the M50/M140 family: *this state did not survive a restart*. The
codebase already knows the fix twice over - `PositionAnomalyStore` and
`RestingOrderAnomalyStore` both persist deliberately. The switch, the most
consequential state in the application, did not.

Both halves are required and both are tested here: persist the trip, AND be
loud at startup about restoring or discarding one. Silence is the defect
either way.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from dataclasses import asdict

import pytest

from qat.domain.risk_engine.kill_switch import ExecutionReconciliationHold, KillSwitch


def test_a_trip_survives_a_restart(tmp_path):
    """THE regression. Before this, the second construction came up clear."""
    KillSwitch(tmp_path).trip("Broker reconciliation mismatch")

    restarted = KillSwitch(tmp_path)

    assert restarted.tripped, "the halt did not survive - this is item 32 exactly"
    assert restarted.reason == "Broker reconciliation mismatch", (
        "the REASON must survive too: 'halted' without why is not actionable, and "
        "the original cause is the thing an operator needs at 09:00"
    )


def test_restoring_a_halt_is_LOUD(tmp_path, caplog):
    """A restored halt that says nothing is how you end up believing you are
    trading when you are not."""
    KillSwitch(tmp_path).trip("Daily loss 5.00% >= limit 4.00%")

    with caplog.at_level(logging.CRITICAL):
        KillSwitch(tmp_path)

    assert "Daily loss" in caplog.text
    assert "halt" in caplog.text.lower() or "kill" in caplog.text.lower()


def test_a_reset_survives_a_restart_too(tmp_path):
    """The other direction. A cleared switch must not come back tripped."""
    switch = KillSwitch(tmp_path)
    switch.trip("Manual trigger by operator")
    switch.reset("operator")

    assert not KillSwitch(tmp_path).tripped


def test_invalid_execution_hold_stays_latched_on_restart(tmp_path):
    path = tmp_path / "kill_switch.json"
    now = "2026-10-26T02:00:00+00:00"
    path.write_text(
        json.dumps(
            {
                "tripped": True,
                "reason": "IBKR execution reconciliation mismatch",
                "execution_holds": [
                    {
                        "symbol": "BHP.AX",
                        "acknowledged_buys": [],
                        "known_quantities": {},
                        "since": now,
                        "rebased_at": now,
                        "observed_at": now,
                        "difference": 5,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    restarted = KillSwitch(tmp_path)

    assert restarted.tripped
    assert "requirements could not be read" in (restarted.reason or "")
    assert not restarted.reset("operator")


@pytest.mark.parametrize("damage", ["malformed-entry", "oversized-quantity", "missing-journal"])
def test_unreadable_override_preserves_readable_holds(tmp_path, damage):
    path = tmp_path / "kill_switch.json"
    now = "2026-10-26T02:00:00+00:00"
    hold = ExecutionReconciliationHold("WOW.AX", {"buy-2": (5, 5)}, {}, now, now, now, 5)
    saved = {"tripped": True, "reason": "IBKR execution reconciliation mismatch"}
    if damage == "malformed-entry":
        saved["execution_holds"] = [{"symbol": "BHP.AX"}, asdict(hold)]
    elif damage == "oversized-quantity":
        invalid = {**asdict(hold), "symbol": "BHP.AX", "difference": 10**1000}
        saved["execution_holds"] = [invalid, asdict(hold)]
    else:
        saved["execution_holds"] = [asdict(hold)]
        saved["last_execution_override_id"] = "missing-old-override"
    path.write_text(json.dumps(saved), encoding="utf-8")
    evidence = tmp_path / "activity-statement.txt"
    evidence.write_text("Statement resolves the unreadable portion only.", encoding="utf-8")
    switch = KillSwitch(tmp_path)
    assert switch.tripped
    assert [item.symbol for item in switch.execution_holds] == ["WOW.AX"]

    switch.override_execution_reconciliation(
        operator="DS operator",
        ds_approval_ref="DS-01",
        reason="record-unreadable",
        state_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        evidence_path=evidence,
        evidence_sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),
        evidence_reference="IBKR activity statement for unreadable case",
        reconciliation_summary="Evidence resolves only the unreadable case.",
    )

    restarted = KillSwitch(tmp_path)
    assert [item.symbol for item in restarted.execution_holds] == ["WOW.AX"]
    assert not restarted.reset("DS operator")


def test_no_data_dir_keeps_the_old_in_memory_behaviour(tmp_path):
    """Every existing test constructs `KillSwitch()` with no argument and must
    keep working untouched."""
    switch = KillSwitch()
    switch.trip("whatever")
    assert switch.tripped
    assert not KillSwitch().tripped, "a memory-only switch must not leak between instances"


def test_an_unreadable_state_file_starts_halted(tmp_path, caplog):
    (tmp_path / "kill_switch.json").write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.ERROR):
        switch = KillSwitch(tmp_path)

    assert switch.tripped
    assert not switch.reset("operator")
    assert "kill_switch" in caplog.text.lower() or "halt" in caplog.text.lower()


def test_new_hold_preserves_unreadable_bytes_across_restart(tmp_path):
    path = tmp_path / "kill_switch.json"
    path.write_bytes(b"{truncated-state")
    switch = KillSwitch(tmp_path)
    now = "2026-10-26T02:00:00+00:00"
    switch.require_execution_reconciliation(
        ExecutionReconciliationHold("WOW.AX", {"buy-2": (5, 5)}, {}, now, now, now, 5)
    )

    assert base64.b64decode(json.loads(path.read_bytes())["unreadable_state_base64"]) == (
        b"{truncated-state"
    )
    restarted = KillSwitch(tmp_path)
    assert [item.symbol for item in restarted.execution_holds] == ["WOW.AX"]
    assert not restarted.reset("operator")


def test_the_runtime_gives_the_switch_somewhere_to_persist():
    """The wiring, not just the capability. `PositionAnomalyStore` proves a
    persisted store can exist and still be constructed without its directory -
    which is exactly how this would silently stay in memory.
    """
    import inspect

    from qat.presentation import runtime

    source = inspect.getsource(runtime)
    assert "KillSwitch(" in source
    assert "KillSwitch()" not in source, (
        "runtime constructs a bare KillSwitch, so the halt has nowhere to "
        "persist and item 32 is not actually fixed in the running app"
    )


def test_failed_trip_save_keeps_halt_visible_and_raises(tmp_path, caplog):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    switch = KillSwitch(blocked)
    seen: list[bool] = []
    switch.add_listener(lambda: seen.append(switch.tripped))

    with caplog.at_level(logging.CRITICAL), pytest.raises(OSError):
        switch.trip("broker mismatch")

    assert switch.tripped
    assert switch.reason == "broker mismatch"
    assert seen == [True]
    assert "operator" in caplog.text.lower()


def test_failed_reset_save_leaves_halt_and_persisted_reason(tmp_path, monkeypatch):
    switch = KillSwitch(tmp_path)
    switch.trip("broker mismatch")
    before = (tmp_path / "kill_switch.json").read_bytes()
    seen: list[bool] = []
    switch.add_listener(lambda: seen.append(switch.tripped))

    def fail_save() -> None:
        raise OSError("disk refused write")

    monkeypatch.setattr(switch, "_save", fail_save)
    with pytest.raises(OSError, match="disk refused write"):
        switch.reset("named operator")

    assert switch.tripped
    assert switch.reason == "broker mismatch"
    assert seen == []
    assert (tmp_path / "kill_switch.json").read_bytes() == before
