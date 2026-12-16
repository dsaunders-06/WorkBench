"""The Flex reporting settings used with or without the trading runtime."""

from __future__ import annotations

import asyncio
from threading import Event

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
)

from qat.data.flex_reporting import (
    FlexConfiguration,
    FlexReportCancelled,
    load_flex_configuration,
    save_flex_configuration,
    test_flex_query,
)


class FlexSettingsPanel(QGroupBox):
    def __init__(self, account: str, *, settings_only: bool = False) -> None:
        super().__init__("IBKR Flex recovery evidence")
        self._account = account
        self._settings_only = settings_only
        self._test_task: asyncio.Task[None] | None = None
        self._test_stop = Event()
        form = QFormLayout(self)
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Leave blank to keep the stored token")
        self.query_id = QLineEdit()
        self.timezone = QLineEdit()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        try:
            config = load_flex_configuration()
            self.query_id.setText(config.query_id)
            self.timezone.setText(config.timezone)
        except Exception:
            self.status.setText("The saved Flex settings could not be loaded.")
        form.addRow("Flex token", self.token)
        form.addRow("Activity query ID", self.query_id)
        form.addRow("Report timezone", self.timezone)
        if settings_only:
            hint = QLabel("The report test contacts IBKR’s statements service.")
        else:
            hint = QLabel(
                'IBKR requires a one-time <a href="https://www.interactivebrokers.com/docs/web-api/'
                'flex-web-service/client-portal-configuration">'
                "Client Portal query and token setup</a>."
            )
            hint.setOpenExternalLinks(True)
        hint.setWordWrap(True)
        form.addRow(hint)

        self.save_button = QPushButton("Save Flex settings to keyring")
        self.test_button = QPushButton("Test read-only Flex query")
        self.save_button.setAutoDefault(False)
        self.test_button.setAutoDefault(False)
        self.test_button.setToolTip("Generate and fetch a report from IBKR’s statements service.")
        self.save_button.clicked.connect(self._save)
        self.test_button.clicked.connect(self._start_test)
        form.addRow(self.save_button, self.test_button)
        form.addRow(self.status)

    def set_account(self, account: str) -> None:
        if account != self._account:
            self._account = account
            self.status.clear()

    def _configuration(self) -> FlexConfiguration:
        token = self.token.text().strip()
        if not token:
            try:
                token = load_flex_configuration().token
            except Exception:
                raise ValueError("The stored Flex token could not be read.") from None
        config = FlexConfiguration(
            token, self.query_id.text().strip(), self.timezone.text().strip()
        )
        config.validate()
        return config

    def _save(self) -> None:
        try:
            config = self._configuration()
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if self._settings_only:
            token_action = (
                "Replace the stored token"
                if self.token.text().strip()
                else ("Keep the stored token")
            )
            choice = QMessageBox.question(
                self,
                "Save Flex settings",
                f"Save Activity query ID {config.query_id} and report timezone "
                f"{config.timezone} to the operating system keyring. {token_action}.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return
        try:
            save_flex_configuration(config)
        except Exception:
            self.status.setText("The operating system keyring could not save the Flex settings.")
        else:
            self.token.clear()
            self.status.setText("Flex settings saved in the operating system keyring.")

    def _start_test(self) -> None:
        self.test_button.setEnabled(False)
        self._test_stop.clear()
        self.status.setText("Reading the configured account’s Flex report…")
        self._test_task = asyncio.ensure_future(self._test_query(self._account))

    async def _test_query(self, account: str) -> None:
        try:
            if account != self._account:
                return
            await test_flex_query(self._configuration(), account, stop=self._test_stop)
        except FlexReportCancelled:
            message = "Flex report test cancelled."
        except ValueError as exc:
            message = str(exc)
        except Exception:
            message = "The Flex report could not be verified."
        else:
            message = "Flex report verified for the configured account."
        finally:
            self.test_button.setEnabled(True)
        if account == self._account:
            self.status.setText(message)

    def cancel_test(self) -> asyncio.Task[None] | None:
        if self._test_task is None or self._test_task.done():
            return None
        self._test_stop.set()
        return self._test_task
