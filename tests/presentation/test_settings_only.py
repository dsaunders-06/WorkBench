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
    from qat.presentation.flex_settings import FlexSettingsPanel

    fields = window.findChild(FlexSettingsPanel).findChildren(QLineEdit)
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
        "Save IBKR account",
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


def _account_input(window):
    field = window.findChild(QLineEdit, "ibkr_account")
    assert field is not None
    return field


def _save_account(window):
    _button(window, "Save IBKR account").click()


def _account_confirmation(monkeypatch, *, approve=True):
    seen = []

    def confirm(dialog):
        assert dialog.standardButtons() == (
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        assert dialog.defaultButton() == dialog.button(QMessageBox.StandardButton.No)
        assert dialog.textFormat() == Qt.TextFormat.PlainText
        seen.append(dialog.text())
        choice = QMessageBox.StandardButton.Yes if approve else QMessageBox.StandardButton.No
        return choice.value

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    return seen


@pytest.mark.parametrize("value", ["DUQ200898", " duq200898 "])
def test_paper_account_save_changes_only_the_account_line(panel, monkeypatch, value):
    window, path, vault = panel
    seen = _account_confirmation(monkeypatch)
    before = path.read_bytes()
    field = _account_input(window)
    assert field.text() == "DU123"
    field.setText(value)
    _save_account(window)
    assert len(seen) == 1
    assert all(text in seen[0] for text in ("QAT_IBKR_ACCOUNT_ID", "DU123", "DUQ200898", str(path)))
    after = path.read_bytes()
    assert after == before.replace(b"QAT_IBKR_ACCOUNT_ID=DU123", b"QAT_IBKR_ACCOUNT_ID=DUQ200898")
    assert after.count(b"QAT_IBKR_ACCOUNT_ID=") == 1
    assert Settings().ibkr_account_id == "DUQ200898"
    assert "Configured IBKR account: DUQ200898." in _labels(window)
    assert not vault


def test_paper_account_save_adds_missing_account_inside_qat_settings(panel, monkeypatch, qtbot):
    from qat.presentation.settings_only import SettingsOnlyWindow

    _, path, vault = panel
    before = path.read_bytes()
    eol = b"\r\n" if b"\r\n" in before else b"\n"
    before = before.replace(b"QAT_IBKR_ACCOUNT_ID=DU123" + eol, b"") + eol
    path.write_bytes(before)
    window = SettingsOnlyWindow(Settings())
    qtbot.addWidget(window)
    seen = _account_confirmation(monkeypatch)
    field = _account_input(window)
    assert field.text() == ""
    field.setText("DUQ200898")
    _save_account(window)
    assert len(seen) == 1 and "none" in seen[0]
    assert path.read_bytes() == before + b"QAT_IBKR_ACCOUNT_ID=DUQ200898" + eol
    assert "Configured IBKR account: DUQ200898." in _labels(window)
    assert not vault


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("", "Enter an IBKR account"),
        ("U1234567", "Only DU paper accounts can be set here"),
        ("DU12", "5 to 12 characters"),
        ("DU1234567890123", "5 to 12 characters"),
        ("DU123;X", "A–Z and 0–9"),
        ("DU 123", "A–Z and 0–9"),
        ("DU123\n45", "A–Z and 0–9"),
        ("DUQ200898\n", "A–Z and 0–9"),
        ("DUſ123", "A–Z and 0–9"),
    ],
)
def test_invalid_paper_account_is_refused_without_write(panel, monkeypatch, value, reason):
    window, path, vault = panel
    seen = _account_confirmation(monkeypatch)
    before = path.read_bytes()
    _account_input(window).setText(value)
    _save_account(window)
    assert not seen and not vault
    assert path.read_bytes() == before
    assert reason in _labels(window)


def test_declining_paper_account_save_leaves_configuration_bytes_unchanged(panel, monkeypatch):
    window, path, vault = panel
    seen = _account_confirmation(monkeypatch, approve=False)
    before = path.read_bytes()
    _account_input(window).setText("DUQ200898")
    _save_account(window)
    assert len(seen) == 1
    assert path.read_bytes() == before and not vault
    assert Settings().ibkr_account_id == "DU123"


def test_paper_account_save_reports_process_environment_override(panel, monkeypatch):
    window, path, vault = panel
    monkeypatch.setenv("QAT_IBKR_ACCOUNT_ID", "DU99999")
    _account_confirmation(monkeypatch)
    _account_input(window).setText("DUQ200898")
    _save_account(window)
    assert "QAT_IBKR_ACCOUNT_ID=DUQ200898" in path.read_text(encoding="utf-8")
    assert Settings().ibkr_account_id == "DU99999"
    assert "Configured IBKR account: DU99999." in _labels(window)
    assert "environment override" in _labels(window)
    assert not vault


def test_paper_account_save_reports_other_effective_value(panel, monkeypatch):
    window, path, _ = panel
    path.write_text(_SETTINGS + "QAT_IBKR_ACCOUNT_ID=DU99999\n", encoding="utf-8")
    _account_confirmation(monkeypatch)
    _account_input(window).setText("DUQ200898")
    _save_account(window)
    assert Settings().ibkr_account_id == "DU99999"
    assert "Configured IBKR account: DU99999." in _labels(window)
    assert "did not load the saved account" in _labels(window)


def test_paper_account_save_preserves_pending_legacy_config(panel, monkeypatch):
    window, path, vault = panel
    seen = _account_confirmation(monkeypatch)
    legacy_home = path.parent / "legacy"
    legacy_home.mkdir()
    legacy = legacy_home / ".env"
    path.rename(legacy)
    monkeypatch.chdir(legacy_home)
    _account_input(window).setText("DUQ200898")
    _save_account(window)
    assert not path.exists() and not vault and not seen
    assert legacy.read_text(encoding="utf-8") == _SETTINGS
    assert "legacy settings file" in _labels(window)


def test_paper_account_save_reports_write_failure(panel, monkeypatch):
    window, path, _ = panel
    _account_confirmation(monkeypatch)
    before = path.read_bytes()

    def reject_write(*_, **__):
        raise PermissionError(_TOKEN)

    monkeypatch.setattr(env_file, "update_env_file", reject_write)
    _account_input(window).setText("DUQ200898")
    _save_account(window)
    assert "settings file could not be saved" in _labels(window)
    assert _TOKEN not in _labels(window)
    assert path.read_bytes() == before


@pytest.mark.parametrize("override", [None, "DU99999"])
@pytest.mark.asyncio
async def test_flex_click_uses_effective_account_immediately_after_save(
    panel, monkeypatch, override
):
    from asyncio import sleep

    from qat.presentation import flex_settings

    window, _, vault = panel
    seen = []

    async def report(_config, account, *, stop):
        seen.append(account)

    if override:
        monkeypatch.setenv("QAT_IBKR_ACCOUNT_ID", override)
    monkeypatch.setattr(flex_settings, "test_flex_query", report)
    _account_confirmation(monkeypatch)
    _enter_flex(window)
    _account_input(window).setText("DUQ200898")
    _save_account(window)
    await sleep(0)
    assert not seen and not vault
    _button(window, "Test read-only Flex query").click()
    await sleep(0)
    assert seen == [override or "DUQ200898"]


@pytest.mark.parametrize("in_flight", [False, True])
@pytest.mark.asyncio
async def test_account_change_invalidates_the_previous_flex_test(panel, monkeypatch, in_flight):
    from asyncio import Event, sleep

    from qat.presentation import flex_settings

    window, _, vault = panel
    seen = []
    release = Event()

    async def report(_config, account, *, stop):
        seen.append(account)
        if account == "DU123" and in_flight:
            await release.wait()

    monkeypatch.setattr(flex_settings, "test_flex_query", report)
    _account_confirmation(monkeypatch)
    _enter_flex(window)
    verify = _button(window, "Test read-only Flex query")
    verify.click()
    await sleep(0)
    assert seen == ["DU123"]
    if not in_flight:
        assert "Flex report verified" in _labels(window)

    try:
        _account_input(window).setText("DUQ200898")
        _save_account(window)
        assert "Configured IBKR account: DUQ200898." in _labels(window)
        assert "Flex report verified" not in _labels(window)
    finally:
        release.set()
        await sleep(0)
    assert "Flex report verified" not in _labels(window)
    assert seen == ["DU123"] and not vault
    assert verify.isEnabled()

    verify.click()
    await sleep(0)
    assert seen == ["DU123", "DUQ200898"]
    assert "Flex report verified" in _labels(window)
