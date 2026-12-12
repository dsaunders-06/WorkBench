r"""Clear a tripped kill switch through the app's OWN reset, with a dry run.

    .\.venv\Scripts\python.exe scripts\reset_kill_switch.py            # dry run
    .\.venv\Scripts\python.exe scripts\reset_kill_switch.py --apply    # resets

⚠️ RUN THIS FROM POWERSHELL. It builds `Settings()`, which loads the live data
directory's .env whether or not this script mentions it.

Uses `KillSwitch.reset()` rather than editing `kill_switch.json`, for three
reasons: it is the code path the Risk Console uses, it emits the attributed
WARNING that makes the reset auditable, and it cannot get the on-disk schema
wrong. Hand-editing a safety file to clear a safety state is exactly the shape
this application exists to avoid.

⚠️ **A reset is a judgement, not a chore.** The 26 August rule stands: do not
clear the halt until the discrepancy is absorbed or the ledger is repaired
deliberately. This script prints what it is about to clear so that judgement is
made against the reason rather than against a habit.
For an execution-reconciliation hold, a separately approved DS override
records independent evidence and leaves the switch halted for operator reset.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from qat.application_lock import ApplicationLock, ApplicationLockUnavailable  # noqa: E402
from qat.config import Settings  # noqa: E402
from qat.domain.risk_engine.kill_switch import KillSwitch  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="actually reset")
    parser.add_argument("--operator", help="named operator; defaults to QAT_OPERATOR_NAME")
    parser.add_argument(
        "--override-execution-hold",
        choices=("history-unavailable", "record-unreadable"),
        help="record a DS-approved reconciliation override while QAT is stopped",
    )
    parser.add_argument("--ds-approval-ref", help="reference to DS's specific approval")
    parser.add_argument("--state-sha256", help="SHA-256 of the kill-switch state reviewed by DS")
    parser.add_argument("--evidence-file", type=Path, help="local independent evidence file")
    parser.add_argument("--evidence-sha256", help="SHA-256 of the reviewed evidence file")
    parser.add_argument("--evidence-reference", help="citation of the source and relevant rows")
    parser.add_argument("--reconciliation-summary", help="how the evidence reconciles the hold(s)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings()
    if not args.apply:
        return _run(args, settings)
    try:
        with ApplicationLock():
            return _run(args, settings)
    except (OSError, ApplicationLockUnavailable) as exc:
        print(f"\nRESET FAILED: cannot obtain exclusive application access: {exc}")
        return 1


def _run(args: argparse.Namespace, settings: Settings) -> int:
    switch = KillSwitch(settings.data_dir)

    print(f"data dir : {settings.data_dir}")
    print(f"tripped  : {switch.tripped}")
    print(f"reason   : {switch.reason}")
    if switch.state_sha256 is not None:
        print(f"state SHA-256: {switch.state_sha256}")

    if not args.apply:
        if switch.reset_blocking_reason:
            print("\nDRY RUN. The ordinary reset cannot clear an execution hold.")
        else:
            print("\nDRY RUN. Re-run with --apply to request the operation.")
        return 0

    if not switch.tripped:
        if args.override_execution_hold:
            print("\nOVERRIDE FAILED: there is no active execution-reconciliation hold.")
            return 1
        print("\nNothing to do - the switch is already clear.")
        return 0

    configured_operator = getattr(settings, "operator_name", "").strip()
    operator = (args.operator or configured_operator).strip()
    if not operator:
        print("\nRESET FAILED: configure an operator name or pass --operator")
        return 1

    if args.override_execution_hold:
        if operator != configured_operator or args.evidence_file is None:
            print(
                "\nOVERRIDE FAILED: configured operator and independent evidence file are required."
            )
            return 1
        try:
            record_id = switch.override_execution_reconciliation(
                operator=operator,
                ds_approval_ref=args.ds_approval_ref or "",
                reason=args.override_execution_hold,
                state_sha256=args.state_sha256 or "",
                evidence_path=args.evidence_file,
                evidence_sha256=args.evidence_sha256 or "",
                evidence_reference=args.evidence_reference or "",
                reconciliation_summary=args.reconciliation_summary or "",
            )
        except (OSError, ValueError) as exc:
            print(f"\nOVERRIDE FAILED: {exc}")
            return 1
        print(
            f"\nDS override {record_id} journalled. "
            "The switch remains halted pending operator reset."
        )
        return 0

    try:
        if switch.reset(operator=operator) is False:
            print(f"\nRESET BLOCKED: {switch.reset_blocking_reason}")
            print("The ordinary reset cannot clear an execution hold.")
            print(
                "For an independently reconciled case with DS approval, "
                "see --override-execution-hold."
            )
            return 1
        persisted = json.loads(
            (Path(settings.data_dir) / "kill_switch.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError, TypeError) as exc:
        print(f"\nRESET FAILED: persisted switch could not be verified: {exc}")
        return 1
    if (
        not isinstance(persisted, dict)
        or persisted.get("tripped") is not False
        or persisted.get("reason") is not None
        or KillSwitch(settings.data_dir).tripped
    ):
        print("\nRESET FAILED: persisted switch is not clear")
        return 1
    print(f"\nRESET. tripped now: {switch.tripped}")
    print("The existing launch, trading approval, and risk controls still apply.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
