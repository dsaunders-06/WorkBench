"""A reset is complete only when a fresh reader sees a clear switch."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from types import SimpleNamespace

import pytest

from qat.domain.risk_engine.kill_switch import KillSwitch
from scripts import reset_kill_switch


def test_apply_refuses_a_reset_that_was_not_persisted(tmp_path, monkeypatch, capsys):
    KillSwitch(tmp_path).trip("broker mismatch")
    monkeypatch.setattr(reset_kill_switch, "Settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(sys, "argv", ["reset_kill_switch.py", "--apply", "--operator", "DS"])

    def memory_only_reset(self: KillSwitch, operator: str) -> None:
        del operator
        self._tripped = False
        self._reason = None

    monkeypatch.setattr(KillSwitch, "reset", memory_only_reset)
    assert reset_kill_switch.main() != 0
    assert KillSwitch(tmp_path).tripped
    assert "persist" in capsys.readouterr().out.lower()


def test_apply_requires_a_named_operator(tmp_path, monkeypatch, capsys):
    KillSwitch(tmp_path).trip("broker mismatch")
    monkeypatch.setattr(
        reset_kill_switch,
        "Settings",
        lambda: SimpleNamespace(data_dir=tmp_path, operator_name=""),
    )
    monkeypatch.setattr(sys, "argv", ["reset_kill_switch.py", "--apply"])

    assert reset_kill_switch.main() != 0
    assert KillSwitch(tmp_path).tripped
    assert "operator" in capsys.readouterr().out.lower()


def test_apply_reports_an_execution_hold_and_leaves_it_latched(tmp_path, monkeypatch, capsys):
    path = tmp_path / "kill_switch.json"
    path.write_text(
        json.dumps(
            {
                "tripped": True,
                "reason": "IBKR execution reconciliation mismatch",
                "execution_holds_invalid": True,
            }
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()
    monkeypatch.setattr(reset_kill_switch, "Settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(sys, "argv", ["reset_kill_switch.py", "--apply", "--operator", "DS"])

    assert reset_kill_switch.main() != 0
    out = capsys.readouterr().out
    assert "RESET BLOCKED" in out
    assert "Stored execution reconciliation requirements could not be read" in out
    assert "cannot clear an execution hold" in out
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "failure",
    [None, "operator", "approval", "state hash", "evidence hash", "journal", "partial journal"],
)
def test_ds_override_of_unreadable_state_is_attributed_and_durable(
    tmp_path, monkeypatch, capsys, failure
):
    path = tmp_path / "kill_switch.json"
    unreadable = b'{"tripped": true, "execution_holds": '
    path.write_bytes(unreadable)
    evidence = tmp_path / "activity-statement.csv"
    evidence.write_bytes(b"BHP.AX,SELL,5\nBHP.AX,BUY,5\n")
    journal = tmp_path / "kill_switch_overrides.jsonl"
    state_hash = hashlib.sha256(unreadable).hexdigest()
    evidence_hash = hashlib.sha256(evidence.read_bytes()).hexdigest()
    monkeypatch.setattr(
        reset_kill_switch,
        "Settings",
        lambda: SimpleNamespace(data_dir=tmp_path, operator_name="DS operator"),
    )
    if failure == "journal":
        journal.mkdir()
    elif failure == "partial journal":
        journal.write_bytes(b"partial entry")
    elif failure is None:
        journal.write_bytes(b"malformed historical entry\n")
    argv = [
        "reset_kill_switch.py",
        "--apply",
        "--override-execution-hold",
        "record-unreadable",
        "--operator",
        "Other operator" if failure == "operator" else "DS operator",
        "--state-sha256",
        "0" * 64 if failure == "state hash" else state_hash,
        "--evidence-file",
        str(evidence),
        "--evidence-sha256",
        "0" * 64 if failure == "evidence hash" else evidence_hash,
        "--ds-approval-ref",
        "" if failure == "approval" else "DS-2026-12-12-02",
        "--evidence-reference",
        "IBKR activity statement, BHP positions and fills",
        "--reconciliation-summary",
        "Statement identifies and balances the two disputed fills.",
    ]
    monkeypatch.setattr(sys, "argv", argv)

    result = reset_kill_switch.main()

    if failure:
        assert result == 1
        assert "OVERRIDE FAILED" in capsys.readouterr().out
        assert path.read_bytes() == unreadable
        assert KillSwitch(tmp_path).reset_blocking_reason
        if failure == "partial journal":
            assert journal.read_bytes() == b"partial entry"
        else:
            assert not journal.is_file()
        return

    assert result == 0
    assert "remains halted" in capsys.readouterr().out
    prior, current = journal.read_text(encoding="utf-8").splitlines()
    assert prior == "malformed historical entry"
    record = json.loads(current)
    assert record["operator"] == "DS operator"
    assert record["ds_approval_ref"] == "DS-2026-12-12-02"
    assert record["evidence_sha256"] == evidence_hash
    assert record["prior_state_sha256"] == state_hash
    assert base64.b64decode(record["unreadable_state_base64"]) == unreadable
    assert json.loads(path.read_bytes())["last_execution_override_id"] == record["id"]
    assert KillSwitch(tmp_path).reset_blocking_reason is None
    monkeypatch.setattr(sys, "argv", ["reset_kill_switch.py", "--apply"])
    assert reset_kill_switch.main() == 0
    assert not KillSwitch(tmp_path).tripped

    journal.unlink()
    restarted = KillSwitch(tmp_path)
    assert restarted.tripped
    assert restarted.reset_blocking_reason


def test_explicit_override_refuses_a_clear_switch(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(reset_kill_switch, "Settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(
        sys,
        "argv",
        ["reset_kill_switch.py", "--apply", "--override-execution-hold", "record-unreadable"],
    )
    assert reset_kill_switch.main() == 1
    assert "OVERRIDE FAILED" in capsys.readouterr().out
    assert not (tmp_path / "kill_switch.json").exists()
