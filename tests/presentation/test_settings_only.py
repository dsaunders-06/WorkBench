"""Exercise the restricted UI with temporary settings, keyring and Flex wire doubles."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QLineEdit, QMessageBox, QPushButton

from qat import env_file, security
from qat.config import Settings

_TOKEN = "test-secret-456"
_SETTINGS = (
    "# keep this comment\n"
    "QAT_BROKER=ibkr\n"
    "QAT_TRADING_MODE=live\n"
    "QAT_EXECUTION_MODE=auto\n"
    "QAT_IBKR_ACCOUNT_ID=DU123\n"
    "QAT_MARKET=ASX\n"
)


@pytest.fixture
def panel(qtbot, tmp_path, monkeypatch):
    from qat.presentation.settings_only import SettingsOnlyWindow

    for key in ("QAT_BROKER", "QAT_TRADING_MODE", "QAT_EXECUTION_MODE", "QAT_IBKR_ACCOUNT_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("QAT_HOME", str(tmp_path))
    path = tmp_path / ".env"
    path.write_text(_SETTINGS, encoding="utf-8")
    settings = Settings()
    assert (settings.broker, settings.trading_mode, settings.execution_mode) == (
        "ibkr",
        "live",
        "auto",
    )
    vault = {}
    monkeypatch.setattr(security.keyring, "get_password", lambda service, key: vault.get(key))
    monkeypatch.setattr(
        security.keyring, "set_password", lambda service, key, value: vault.update({key: value})
    )
    window = SettingsOnlyWindow(settings)
    qtbot.addWidget(window)
    window.show()
    return window, path, vault


def _button(window, text):
    return next(widget for widget in window.findChildren(QPushButton) if widget.text() == text)


def _labels(window):
    return " ".join(label.text() for label in window.findChildren(QLabel))


def _enter_flex(window):
    fields = window.findChildren(QLineEdit)
    assert len(fields) == 3
    token, query_id, timezone = fields
    assert token.echoMode() == QLineEdit.EchoMode.Password
    token.setText(_TOKEN)
    query_id.setText("1234")
    timezone.setText("Australia/Sydney")
    return token


@pytest.mark.parametrize("approve", [False, True])
def test_each_save_requires_confirmation_and_writes_only_its_approved_values(
    panel, monkeypatch, caplog, approve
):
    window, path, vault = panel
    token = _enter_flex(window)
    confirmations = []

    def confirm(parent, title, text, buttons, default):
        assert buttons == QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        assert default == QMessageBox.StandardButton.No
        assert _TOKEN not in text
        confirmations.append(text)
        return QMessageBox.StandardButton.Yes if approve else QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", confirm)
    _button(window, "Save Flex settings to keyring").click()
    assert "operating system keyring" in confirmations[0]
    assert "1234" in confirmations[0] and "Australia/Sydney" in confirmations[0]
    assert path.read_text(encoding="utf-8") == _SETTINGS
    if approve:
        assert set(vault) == {"IBKR_FLEX_CONFIG"}
        assert json.loads(vault["IBKR_FLEX_CONFIG"]) == {
            "token": _TOKEN,
            "query_id": "1234",
            "timezone": "Australia/Sydney",
        }
        assert not token.text()
    else:
        assert not vault
        assert token.text() == _TOKEN

    saved = dict(vault)
    _button(window, "Set execution mode to Recommend").click()
    assert "QAT_EXECUTION_MODE=recommend" in confirmations[1] and str(path) in confirmations[1]
    expected = _SETTINGS.replace("MODE=auto", "MODE=recommend") if approve else _SETTINGS
    assert path.read_text(encoding="utf-8") == expected
    assert vault == saved
    if approve:
        assert Settings().execution_mode == "recommend"
        assert "Effective execution mode: recommend" in _labels(window)
    assert _TOKEN not in caplog.text and _TOKEN not in expected
    assert not any(label.openExternalLinks() for label in window.findChildren(QLabel))
    assert {button.text() for button in window.findChildren(QPushButton)} == {
        "Close",
        "Save Flex settings to keyring",
        "Set execution mode to Recommend",
        "Test read-only Flex query",
    }


def test_setting_mode_shows_effective_process_environment_override(panel, monkeypatch):
    window, path, vault = panel
    monkeypatch.setenv("QAT_EXECUTION_MODE", "auto")
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    _button(window, "Set execution mode to Recommend").click()
    assert "QAT_EXECUTION_MODE=recommend" in path.read_text(encoding="utf-8")
    assert Settings().execution_mode == "auto"
    assert "Effective execution mode: auto" in _labels(window)
    assert "environment override" in _labels(window)
    assert not vault


def test_save_errors_neither_claim_success_nor_leak_details(panel, monkeypatch, caplog):
    window, path, vault = panel
    _enter_flex(window)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)

    def reject_write(*_, **__):
        raise PermissionError(_TOKEN)

    monkeypatch.setattr(env_file, "update_env_file", reject_write)
    monkeypatch.setattr(security.keyring, "set_password", reject_write)
    _button(window, "Save Flex settings to keyring").click()
    _button(window, "Set execution mode to Recommend").click()
    visible = _labels(window)
    assert "keyring could not save" in visible
    assert "settings file could not be saved" in visible
    assert _TOKEN not in visible and _TOKEN not in caplog.text
    assert path.read_text(encoding="utf-8") == _SETTINGS and not vault


def test_recommend_preserves_a_legacy_configuration_pending_migration(panel, monkeypatch):
    window, path, vault = panel
    legacy_home = path.parent / "legacy"
    legacy_home.mkdir()
    legacy = legacy_home / ".env"
    path.rename(legacy)
    monkeypatch.chdir(legacy_home)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)

    _button(window, "Set execution mode to Recommend").click()

    assert not path.exists() and not vault
    assert legacy.read_text(encoding="utf-8") == _SETTINGS
    assert "legacy settings file" in _labels(window)


@pytest.mark.parametrize("outcome", ["success", "wrong-account", "failure"])
@pytest.mark.asyncio
async def test_only_the_flex_click_can_call_the_two_read_only_endpoints(
    panel, monkeypatch, qtbot, caplog, outcome
):
    from asyncio import sleep
    from http.client import HTTPException
    from io import BytesIO
    from types import SimpleNamespace

    from qat.data import flex_reporting

    window, path, vault = panel
    token = _enter_flex(window)
    calls = []
    connections = []
    allow = False
    prefix = "/AccountManagement/FlexWebService"

    class FlexHTTPS:
        def __init__(self, host, *, timeout):
            assert allow and host == "ndcdyn.interactivebrokers.com" and timeout == 8
            connections.append(host)

        def request(self, method, route, *, headers):
            assert allow and method == "GET" and headers == {"User-Agent": "QAT"}
            target = urlsplit(route)
            self.endpoint = target.path
            calls.append((target.path, parse_qs(target.query)))

        def getresponse(self):
            if self.endpoint == f"{prefix}/SendRequest":
                xml = (
                    b"<FlexStatementResponse><Status>Success</Status>"
                    b"<ReferenceCode>7654</ReferenceCode></FlexStatementResponse>"
                )
            elif outcome == "failure":
                raise HTTPException(_TOKEN)
            else:
                account = "OTHER" if outcome == "wrong-account" else "DU123"
                xml = (
                    f'<FlexQueryResponse><FlexStatement accountId="{account}">'
                    "<Trades/></FlexStatement></FlexQueryResponse>"
                ).encode()
            return SimpleNamespace(status=200, read=BytesIO(xml).read)

        def close(self):
            pass

    monkeypatch.setattr(flex_reporting, "HTTPSConnection", FlexHTTPS)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    _button(window, "Save Flex settings to keyring").click()
    _button(window, "Set execution mode to Recommend").click()
    qtbot.keyClick(token, Qt.Key.Key_Return)
    await sleep(0)
    assert not calls and not connections and window.isVisible()
    button = _button(window, "Test read-only Flex query")
    assert "IBKR" in button.toolTip()
    allow = True
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    for _ in range(100):
        await sleep(0.01)
        if button.isEnabled():
            break
    assert button.isEnabled()
    assert calls == [
        (f"{prefix}/SendRequest", {"t": [_TOKEN], "v": ["3"], "q": ["1234"]}),
        (f"{prefix}/GetStatement", {"t": [_TOKEN], "v": ["3"], "q": ["7654"]}),
    ]
    assert len(connections) == 2
    expected = {
        "success": "verified for the configured account",
        "wrong-account": "did not return one statement",
        "failure": "could not be retrieved or parsed",
    }
    assert expected[outcome] in _labels(window)
    assert _TOKEN not in caplog.text and _TOKEN not in _labels(window)
    assert path.read_text(encoding="utf-8") == _SETTINGS and not vault
    window.close()
    await sleep(0)
    assert not window.isVisible() and len(calls) == 2
