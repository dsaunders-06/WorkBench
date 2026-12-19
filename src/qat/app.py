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

    runtime: Runtime | None = None
    stage: str | None = "runtime build"
    try:
        runtime = Runtime.build_demo(settings=settings, explicit_demo=False)

        stage = "window"
        window = MainWindow(runtime)
        window.show()

        with loop:
            stage = "engine"
            loop.run_until_complete(runtime.orchestrator.start_all())
            stage = None

            # Schedule this modal prompt only once startup has succeeded.
            # The level takes effect at the next restart (M58a).
            QTimer.singleShot(0, lambda: prompt_for_detail_level_if_never_chosen(window))
            loop.run_forever()
    except BaseException as exc:
        reason = " ".join(f"{type(exc).__name__}: {exc}".split())
        if len(reason) > 240:
            reason = reason[:237] + "..."

        if stage is None:
            logger.exception("Quant Advisory Terminal stopped ABNORMALLY: %s", reason)
            marker.record_outcome("runtime_error", reason)
            raise

        if stage == "engine" and runtime is not None:
            stage = f"engine {runtime.orchestrator.starting_engine or 'unknown'}"
        detail = f"{stage} - {reason}"
        logger.exception(
            "Quant Advisory Terminal STARTUP FAILED: %s. The trading session did not start. "
            "Engines which had started were not stopped in order (Phase 5 P5-03b).",
            detail,
        )
        marker.record_outcome("startup_failed", detail)
        if runtime is not None:
            runtime.session_controller.mark_startup_failed(detail)
        QMessageBox.critical(
            None,
            "Quant Advisory Terminal - startup failed",
            f"Startup failed: {detail}. The trading session did not start. "
            "Details are in the QAT log.",
        )
        raise SystemExit(1) from None
    else:
        logger.info("Quant Advisory Terminal stopped - shutdown reached normally")
        marker.release()


if __name__ == "__main__":
    main()
