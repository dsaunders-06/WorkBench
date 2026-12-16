"""Application entrypoint.

Normal startup wires config -> logging -> Runtime (EventBus/Orchestrator/full engine graph)
-> Qt window, running the asyncio loop under Qt via qasync so the UI never
blocks on I/O (spec §K).
"""

from __future__ import annotations

import asyncio
import logging
import sys

import qasync
from PySide6.QtWidgets import QApplication, QMessageBox

from qat.application_lock import ApplicationLock, ApplicationLockUnavailable

logger = logging.getLogger(__name__)


def main() -> None:
    settings_only = "--settings-only" in sys.argv[1:]
    qt_args = sys.argv
    if settings_only:
        qt_args = [sys.argv[0], *(arg for arg in sys.argv[1:] if arg != "--settings-only")]
    app = QApplication(qt_args)
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    try:
        with ApplicationLock():
            if settings_only:
                from qat.presentation.settings_only import run_settings_only

                run_settings_only(app, loop)
                return
            _run_application(app, loop)
    except ApplicationLockUnavailable:
        message = "Quant Advisory Terminal is already running"
        if settings_only:
            QMessageBox.critical(None, "QAT Settings", message)
            raise SystemExit(1) from None
        raise SystemExit(message) from None


def _run_application(app: QApplication, loop: qasync.QEventLoop) -> None:
    from PySide6.QtCore import QTimer

    from qat.config import Settings
    from qat.logging import configure_logging
    from qat.migration import migrate_legacy_layout
    from qat.paths import ensure_app_dir
    from qat.presentation.first_run import prompt_for_detail_level_if_never_chosen
    from qat.presentation.main_window import MainWindow
    from qat.presentation.runtime import Runtime
    from qat.run_marker import RunMarker, describe_previous_run
    from qat.version import build_info

    # Settings first, then logging, then the runtime. build_demo resolves the
    # broker, the market data source and the fundamentals source, and warns
    # loudly when any of them degrades - logging afterwards discarded exactly
    # the messages most worth having.
    # Before Settings is constructed: migration may supply the very .env that
    # Settings is about to read.
    ensure_app_dir()
    migration = migrate_legacy_layout()

    settings = Settings()
    configure_logging(settings.log_level, settings.data_dir)
    logger.info("%s", migration.summary_line())
    # First line after migration, because every question asked of a session log
    # afterwards starts with "which build produced this?" - and until M27b
    # nothing recorded it, so answering it meant inferring from which messages
    # happened to be present.
    logger.info("Build: %s", build_info().one_line())
    logger.info(
        "Starting Quant Advisory Terminal in %s mode (%s market, %s broker)",
        settings.trading_mode,
        settings.market,
        settings.broker,
    )

    # Before anything else can fail: whether the LAST run stopped or died
    # (M57c). Logged at WARNING because it changes how the previous session's
    # log should be read - a log that simply stops is otherwise identical to a
    # quiet session, which is precisely how the M56a crash hid.
    marker = RunMarker(settings.data_dir)
    lost_run = describe_previous_run(marker.claim())
    if lost_run:
        logger.warning("%s", lost_run)

    runtime = Runtime.build_demo(settings=settings, explicit_demo=False)

    window = MainWindow(runtime)
    window.show()

    # Asked once, and deliberately AFTER the engines are running (M58a).
    #
    # This is a modal dialog, so wherever it is shown it blocks. Ahead of
    # `start_all` it would block with no feed, no reconciliation and no
    # protection re-arm - an operator who launched and walked away would leave
    # a book unprotected behind a question about text density. Scheduled on the
    # Qt loop instead, it appears once the runtime is up.
    #
    # Nothing is lost by waiting: the level takes effect at the next restart,
    # like every setting, so asking earlier would not have changed this run
    # anyway. On every launch after the first it returns immediately, because
    # the condition is whether the setting has ever been WRITTEN.
    QTimer.singleShot(0, lambda: prompt_for_detail_level_if_never_chosen(window))

    try:
        with loop:
            loop.run_until_complete(runtime.orchestrator.start_all())
            loop.run_forever()
    finally:
        # The line whose absence was the problem. In `finally` so that an
        # orderly close and an exception on the way out both say so; only a
        # process that never returns here stays silent, which is exactly the
        # case the marker exists to catch.
        logger.info("Quant Advisory Terminal stopped - shutdown reached normally")
        marker.release()


if __name__ == "__main__":
    main()
