"""Did the last run stop, or did it die (M57c)?

Nothing was written when the application exited, so an orderly close and a
silent death were the same thing in the log. That is the blind spot the M56a
crash hid in: it wrote its stamp, two restore lines, and then stopped - a
signature indistinguishable from the quiet session a full book is supposed to
produce, and one an operator had been primed to expect.

Startup claims a file that normal shutdown releases. A retained marker signals
an unclean end to the previous run. A recorded outcome can identify a known
startup or runtime failure. An unclassified marker cannot distinguish a crash
from a power cut, but still tells the operator the last run did not stop cleanly.

Every operation here degrades to silence rather than raising. Losing this costs
the ability to tell those two apart; failing loudly would cost the session.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

MARKER_FILENAME = "session_running.json"


class RunMarker:
    def __init__(self, data_dir: str | Path, filename: str = MARKER_FILENAME) -> None:
        self.path = Path(data_dir) / filename

    def claim(self) -> dict[str, str] | None:
        """Records that a run has begun, and reports an unreleased predecessor.

        Returns the previous marker when one is still present - meaning that
        run never reached its shutdown - or None when the last run ended
        cleanly. A marker that cannot be parsed still counts as unreleased: its
        presence is the signal, and its contents are only detail.
        """
        previous = self._read()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {
                        "pid": str(os.getpid()),
                        "started_at": datetime.now(UTC).isoformat(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            logger.debug("Could not write the run marker at %s", self.path, exc_info=True)
        return previous

    def record_outcome(self, outcome: str, detail: str) -> None:
        """Atomically add a known failure outcome to this run's existing marker."""
        temporary = self.path.with_name(f"{self.path.name}.tmp-{os.getpid()}")
        try:
            current = self._read()
            if (
                not current
                or current.get("pid") != str(os.getpid())
                or not current.get("started_at")
            ):
                return
            current.update(
                outcome=outcome,
                detail=detail,
                recorded_at=datetime.now(UTC).isoformat(),
            )
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(current, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError:
            logger.debug("Could not record the run outcome at %s", self.path, exc_info=True)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.debug("Could not remove temporary run marker %s", temporary, exc_info=True)

    def release(self) -> None:
        """Records that this run stopped on purpose."""
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            logger.debug("Could not remove the run marker at %s", self.path, exc_info=True)

    def _read(self) -> dict[str, str] | None:
        if not self.path.exists():
            return None
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Present but unreadable. Still an unreleased marker, which is the
            # part that matters - so say so rather than treating a damaged file
            # as evidence of a clean exit.
            return {}
        return loaded if isinstance(loaded, dict) else {}


def describe_previous_run(previous: dict[str, str] | None) -> str | None:
    """The warning to log when the last run left its marker behind."""
    if previous is None:
        return None
    started = previous.get("started_at")
    pid = previous.get("pid")
    detail = ""
    if started:
        detail = f" It started at {started}"
        if pid:
            detail += f" as pid {pid}"
        detail += "."
    outcome = previous.get("outcome")
    if outcome == "startup_failed":
        message = (
            "The previous run ended WITHOUT reaching its shutdown: its STARTUP FAILED "
            f"({previous.get('detail', '')})."
        )
    elif outcome == "runtime_error":
        message = (
            "The previous run ended WITHOUT reaching its shutdown: it stopped ABNORMALLY "
            f"({previous.get('detail', '')})."
        )
    else:
        message = (
            "The previous run ended WITHOUT reaching its shutdown - it crashed, was killed, or the "
            "machine stopped."
        )
    ending = (
        " Anything the log shows for that session ends where the process did, "
        "not where the session did."
    )
    return message + detail + ending


__all__ = ["MARKER_FILENAME", "RunMarker", "describe_previous_run"]
