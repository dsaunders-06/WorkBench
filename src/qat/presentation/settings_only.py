"""The limited settings entry point. Construct only the UI and settings it needs."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)
from qasync import QEventLoop

from qat import env_file
from qat.config import Settings
from qat.migration import LEGACY_ENV_NAME
from qat.paths import env_path
from qat.presentation.flex_settings import FlexSettingsPanel

_MODE_KEY = "QAT_EXECUTION_MODE"
_ACCOUNT_KEY = "QAT_IBKR_ACCOUNT_ID"


def _legacy_settings_pending(path: Path) -> bool:
    return not path.exists() and (Path.cwd() / LEGACY_ENV_NAME).is_file()


class SettingsOnlyWindow(QDialog):
    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._closing = False
        self.setWindowTitle("QAT Settings")
        layout = QVBoxLayout(self)
        self._effective_account = settings.ibkr_account_id
        self.account_input = QLineEdit(self._effective_account)
        self.account_input.setObjectName("ibkr_account")
        account_form = QFormLayout()
        account_form.addRow("IBKR account", self.account_input)
        layout.addLayout(account_form)

        save_account = QPushButton("Save IBKR account")
        save_account.setAutoDefault(False)
        save_account.clicked.connect(self._save_account)
        layout.addWidget(save_account)

        self.account_status = QLabel(
            f"Configured IBKR account: {self._effective_account or 'None'}."
        )
        self.account_status.setWordWrap(True)
        self.account_status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.account_status)
        self.flex_panel = FlexSettingsPanel(self._effective_account, settings_only=True)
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

    def _save_account(self) -> None:
        account = self.account_input.text().strip(" ")
        if not account:
            self.account_status.setText("Enter an IBKR account.")
            return
        # Check ASCII before uppercasing so Unicode characters cannot turn into valid IDs.
        if not account.isascii() or not account.isalnum():
            self.account_status.setText("An IBKR account may contain only A–Z and 0–9.")
            return
        if not 5 <= len(account) <= 12:
            self.account_status.setText("An IBKR account must be 5 to 12 characters long.")
            return
        value = account.upper()
        # Match ib_probe.check_paper_account without importing the broker package.
        if not value.startswith("DU"):
            self.account_status.setText("Only DU paper accounts can be set here.")
            return

        path = env_path()
        if _legacy_settings_pending(path):
            self.account_status.setText(
                "A legacy settings file is still pending migration. The account was not saved."
            )
            return
        old = self._effective_account or "none"
        question = QMessageBox(
            QMessageBox.Icon.Question,
            "Save IBKR account",
            f"Write {_ACCOUNT_KEY} to the QAT settings file at\n{path}\n\n"
            f"Old value: {old}\nNew value: {value}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            self,
        )
        question.setTextFormat(Qt.TextFormat.PlainText)
        question.setDefaultButton(QMessageBox.StandardButton.No)
        choice = question.exec()
        question.deleteLater()
        if choice != QMessageBox.StandardButton.Yes.value:
            return

        try:
            env_file.update_env_file({_ACCOUNT_KEY: value}, path)
        except OSError:
            self.account_status.setText("The QAT settings file could not be saved.")
            return

        try:
            effective = Settings().ibkr_account_id
        except (OSError, ValidationError):
            self.account_status.setText(
                "The account was written to the settings file. "
                "QAT could not verify the effective account."
            )
            return

        self._effective_account = effective
        self.account_input.setText(value)
        self.flex_panel.set_account(effective)
        result = f"Configured IBKR account: {effective or 'None'}."
        if effective != value:
            if any(key.upper() == _ACCOUNT_KEY for key in os.environ):
                result += " A process environment override takes precedence over the saved setting."
            else:
                result += " QAT did not load the saved account from the settings file."
        self.account_status.setText(result)

    def _save_recommend(self) -> None:
        path = env_path()
        if _legacy_settings_pending(path):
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
