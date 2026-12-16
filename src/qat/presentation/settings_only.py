"""The limited settings entry point. Construct only the UI and settings it needs."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox, QPushButton, QVBoxLayout
from qasync import QEventLoop

from qat import env_file
from qat.config import Settings
from qat.migration import LEGACY_ENV_NAME
from qat.paths import env_path
from qat.presentation.flex_settings import FlexSettingsPanel

_MODE_KEY = "QAT_EXECUTION_MODE"


class SettingsOnlyWindow(QDialog):
    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._closing = False
        self.setWindowTitle("QAT Settings")
        layout = QVBoxLayout(self)
        account = QLabel(f"Configured IBKR account: {settings.ibkr_account_id or 'None'}")
        account.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(account)
        self.flex_panel = FlexSettingsPanel(settings.ibkr_account_id, settings_only=True)
        layout.addWidget(self.flex_panel)

        self.mode_status = QLabel(f"Effective execution mode: {settings.execution_mode}")
        self.mode_status.setWordWrap(True)
        self.mode_status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.mode_status)
        recommend = QPushButton("Set execution mode to Recommend")
        recommend.setAutoDefault(False)
        recommend.clicked.connect(self._save_recommend)
        layout.addWidget(recommend)

        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.clicked.connect(self.close)
        layout.addWidget(close)

    def _save_recommend(self) -> None:
        path = env_path()
        if not path.exists() and (Path.cwd() / LEGACY_ENV_NAME).is_file():
            self.mode_status.setText(
                "A legacy settings file is still pending migration. Recommend was not saved."
            )
            return
        choice = QMessageBox.question(
            self,
            "Set execution mode to Recommend",
            f"Write {_MODE_KEY}=recommend to the QAT settings file at\n{path}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
            return
        try:
            env_file.update_env_file({_MODE_KEY: "recommend"}, path)
        except OSError:
            self.mode_status.setText("The QAT settings file could not be saved.")
            return

        try:
            effective = Settings().execution_mode
        except (OSError, ValidationError):
            self.mode_status.setText(
                "Recommend was written to the settings file. "
                "QAT could not verify the effective mode."
            )
            return

        result = f"Effective execution mode: {effective}."
        if effective != "recommend":
            if any(key.upper() == _MODE_KEY for key in os.environ):
                result += " A process environment override takes precedence over the saved setting."
            else:
                result += " QAT did not load Recommend from the settings file."
        self.mode_status.setText(result)

    def done(self, result: int) -> None:
        if self._closing:
            return
        test = self.flex_panel.cancel_test()
        if test is None:
            super().done(result)
            return
        self._closing = True
        self.setEnabled(False)
        self.mode_status.setText("Closing after the active IBKR report request returns.")
        asyncio.ensure_future(self._close_after_report(test, result))

    async def _close_after_report(self, test: asyncio.Task[None], result: int) -> None:
        try:
            await test
        finally:
            super().done(result)


async def _show_until_closed(window: SettingsOnlyWindow) -> None:
    closed = asyncio.get_running_loop().create_future()

    def finish(_result: int) -> None:
        if not closed.done():
            closed.set_result(None)

    window.finished.connect(finish)
    window.show()
    await closed


def run_settings_only(app: QApplication, loop: QEventLoop) -> None:
    with loop:
        try:
            settings = Settings()
        except (OSError, ValidationError):
            QMessageBox.critical(
                None, "QAT Settings", "The QAT settings file or environment could not be loaded."
            )
            raise SystemExit(1) from None
        app.setQuitOnLastWindowClosed(False)
        loop.run_until_complete(_show_until_closed(SettingsOnlyWindow(settings)))
