"""Exercise QAT startup in an isolated offscreen process with trading imports denied."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_OFFLINE_STARTUP = """
import importlib.abc
import runpy
import socket
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QGroupBox, QLabel, QLineEdit, QMessageBox, QPushButton

from qat.application_lock import ApplicationLock, ApplicationLockUnavailable
from qat.config import Settings
from qat.paths import env_path
from qat import security

scenario = sys.argv[1]
forbidden = (
    "qat.presentation.main_window", "qat.presentation.runtime",
    "qat.domain.orchestrator", "qat.domain.oms", "qat.data.broker", "ib_async",
)
violations = []
report_complete = []
pending_close_calls = []


class TradingImportTrap(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == part or fullname.startswith(part + ".") for part in forbidden):
            violations.append(fullname)
            raise AssertionError(f"Trading import: {fullname}")


def audit(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        # Python's Windows socketpair fallback is used only for asyncio wake-ups.
        if event == "socket.connect" and sys._getframe(1).f_code is getattr(
            socket.socketpair, "__code__", None
        ):
            return
        violations.append(event)
        raise AssertionError(f"Network call: {event}")


sys.meta_path.insert(0, TradingImportTrap())
sys.addaudithook(audit)
security.keyring.get_password = lambda *_: None

def reject_secret_write(*_):
    raise AssertionError("Unexpected keyring write")

security.keyring.set_password = reject_secret_write
settings = Settings()
assert (settings.broker, settings.trading_mode, settings.execution_mode) == (
    "ibkr", "live", "auto",
)
failures = []
messages = []
QMessageBox.critical = lambda _parent, _title, message: messages.append(message)
QMessageBox.question = lambda *_: QMessageBox.StandardButton.Yes
QMessageBox.exec = lambda *_: QMessageBox.StandardButton.Yes.value
original_app = QApplication


def exercise_report(window):
    from io import BytesIO
    from threading import Event
    from types import SimpleNamespace

    from qat.data import flex_reporting

    calls = []
    active = Event()
    release_response = Event()

    class ReportingWire:
        def __init__(self, host, timeout):
            assert (host, timeout) == ("ndcdyn.interactivebrokers.com", 8)

        def request(self, method, route, **kwargs):
            assert method == "GET"
            calls.append(route.split("?")[0])

        def getresponse(self):
            if len(calls) == 1:
                if scenario == "close-report":
                    active.set()
                    assert release_response.wait(2), "Test did not release the fake report response"
                xml = (
                    b"<FlexStatementResponse><Status>Success</Status>"
                    b"<ReferenceCode>71</ReferenceCode></FlexStatementResponse>"
                )
            else:
                xml = (
                    b'<FlexQueryResponse><FlexStatement accountId="DU123"><Trades/>'
                    b"</FlexStatement></FlexQueryResponse>"
                )
            return SimpleNamespace(status=200, read=BytesIO(xml).read)

        def close(self):
            pass

    flex_reporting.HTTPSConnection = ReportingWire
    flex_panel = next(
        box for box in window.findChildren(QGroupBox)
        if box.title() == "IBKR Flex recovery evidence"
    )
    for field, value in zip(
        flex_panel.findChildren(QLineEdit),
        ("fixture-token", "1234", "Australia/Sydney"), strict=True
    ):
        field.setText(value)
    button = next(
        widget for widget in window.findChildren(QPushButton)
        if widget.text() == "Test read-only Flex query"
    )
    assert not calls

    def finish():
        if not button.isEnabled():
            QTimer.singleShot(10, finish)
            return
        try:
            assert calls == [
                "/AccountManagement/FlexWebService/SendRequest",
                "/AccountManagement/FlexWebService/GetStatement",
            ], calls
            assert any("report verified" in label.text() for label in window.findChildren(QLabel))
            report_complete.append(True)
        except BaseException as exc:
            failures.append(exc)
        finally:
            window.close()

    def close_while_request_is_active():
        if not active.is_set():
            QTimer.singleShot(10, close_while_request_is_active)
            return
        try:
            window.close()
            assert window.isVisible(), "QAT hid the window while the request was active"
            assert any(
                "Closing after the active IBKR report request returns" in label.text()
                for label in window.findChildren(QLabel)
            )
            try:
                with ApplicationLock():
                    raise AssertionError("The settings process released the lock while closing")
            except ApplicationLockUnavailable:
                pass
        except BaseException as exc:
            failures.append(exc)
        finally:
            release_response.set()

    button.click()
    if scenario == "report":
        QTimer.singleShot(10, finish)
    else:
        QTimer.singleShot(10, close_while_request_is_active)
        pending_close_calls.append(calls)


def exercise_window():
    app = original_app.instance()
    window = app.activeWindow()
    if window is None:
        windows = [widget for widget in app.topLevelWidgets() if widget.isVisible()]
        window = windows[0] if windows else None
    try:
        assert window is not None and window.windowTitle() == "QAT Settings"
        try:
            with ApplicationLock():
                raise AssertionError("Settings window is running without the application lock")
        except ApplicationLockUnavailable:
            pass
        if scenario in {"report", "close-report"}:
            exercise_report(window)
        if scenario == "save-account":
            field = window.findChild(QLineEdit, "ibkr_account")
            assert field is not None and field.text() == "DU123"
            field.setText("DUQ200898")
            button = next(
                item for item in window.findChildren(QPushButton)
                if item.text() == "Save IBKR account"
            )
            button.click()
            assert Settings().ibkr_account_id == "DUQ200898"
        if scenario in {"save", "write-error"}:
            button = next(
                item for item in window.findChildren(QPushButton)
                if item.text() == "Set execution mode to Recommend"
            )
            button.click()
            expected = "auto" if scenario == "write-error" else "recommend"
            assert Settings().execution_mode == expected
    except BaseException as exc:
        failures.append(exc)
    finally:
        if window is None:
            app.quit()
        elif scenario not in {"report", "close-report"} or failures:
            window.close()


class OfflineApplication(original_app):
    def __init__(self, args):
        super().__init__(args)
        if scenario in {"save", "close", "write-error", "report", "close-report", "save-account"}:
            QTimer.singleShot(40, exercise_window)
            QTimer.singleShot(3000, self.quit)


import PySide6.QtWidgets
PySide6.QtWidgets.QApplication = OfflineApplication

held = ApplicationLock()
if scenario == "locked":
    held.acquire()
if scenario == "invalid":
    env_path().write_text("QAT_EXECUTION_MODE=bad-value\\n", encoding="utf-8")
if scenario == "write-error":
    from qat import env_file

    def reject_write(*_, **__):
        raise PermissionError("stubbed write failure")

    env_file.update_env_file = reject_write

sys.argv = ["QAT.exe", "--settings-only"]
try:
    try:
        runpy.run_module("qat.app", run_name="__main__")
    except SystemExit as exc:
        if scenario not in {"locked", "invalid"}:
            raise
        assert exc.code == 1
    else:
        assert scenario not in {"locked", "invalid"}
finally:
    held.release()

assert not violations, violations
assert not failures, failures
assert bool(report_complete) == (scenario == "report")
if scenario == "close-report":
    assert pending_close_calls == [["/AccountManagement/FlexWebService/SendRequest"]]
assert bool(messages) == (scenario in {"locked", "invalid"}), messages
with ApplicationLock():
    pass
assert {item.name for item in env_path().parent.iterdir()} == {".env", "application.lock"}
"""


def _configure(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in (
        "QAT_BROKER",
        "QAT_TRADING_MODE",
        "QAT_EXECUTION_MODE",
        "QAT_DEMO_MODE",
        "QAT_IBKR_ACCOUNT_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("QAT_HOME", str(home))
    path = home / ".env"
    path.write_text(
        "QAT_BROKER=ibkr\nQAT_TRADING_MODE=live\nQAT_EXECUTION_MODE=auto\n"
        "QAT_IBKR_ACCOUNT_ID=DU123\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    "scenario",
    ["close", "save", "locked", "invalid", "write-error", "report", "close-report", "save-account"],
)
def test_settings_only_entry_never_imports_or_starts_trading(tmp_path, monkeypatch, scenario):
    path = _configure(tmp_path, monkeypatch)
    result = subprocess.run(
        [sys.executable, "-c", _OFFLINE_STARTUP, scenario],
        capture_output=True,
        text=True,
        timeout=20,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    expected = {"save": "recommend", "invalid": "bad-value"}.get(scenario, "auto")
    assert f"QAT_EXECUTION_MODE={expected}\n" in path.read_text(encoding="utf-8")


def test_normal_no_flag_start_still_runs_normal_startup_under_lock(tmp_path, monkeypatch, qtbot):
    from PySide6.QtWidgets import QApplication

    from qat import app
    from qat.application_lock import ApplicationLock, ApplicationLockUnavailable

    _configure(tmp_path, monkeypatch)
    seen = []
    loop_double = object()

    def normal(qt_app, loop):
        assert qt_app is QApplication.instance()
        assert loop is loop_double
        with pytest.raises(ApplicationLockUnavailable), ApplicationLock():
            pass
        seen.append("normal")

    monkeypatch.setattr(app, "QApplication", lambda args: QApplication.instance())
    monkeypatch.setattr(app.qasync, "QEventLoop", lambda *_: loop_double)
    monkeypatch.setattr(app.asyncio, "set_event_loop", lambda *_: None)
    monkeypatch.setattr(app, "_run_application", normal)
    monkeypatch.setattr(sys, "argv", ["QAT.exe"])
    app.main()
    assert seen == ["normal"]
    with ApplicationLock():
        pass


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcut deployment tooling")
def test_shortcuts_use_the_same_installed_exe_with_settings_flag_only_on_qat_settings():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT_CHECK],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


_SHORTCUT_CHECK = r"""
$ErrorActionPreference = "Stop"
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path (Get-Location) "scripts/deploy.ps1"), [ref]$tokens, [ref]$errors
)
if ($errors) { throw ($errors | Out-String) }
$helper = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq "Set-QatShortcuts"
}, $false)
if (-not $helper) { throw "Missing shortcut creation function" }
. ([scriptblock]::Create($helper.Extent.Text))
$shell = [pscustomobject]@{Links = @{}}
$shell | Add-Member ScriptMethod CreateShortcut {
    param($path)
    $link = [pscustomobject]@{
        TargetPath = ""; WorkingDirectory = ""; Arguments = ""; Saved = $false
    }
    $link | Add-Member ScriptMethod Save { $this.Saved = $true }
    $this.Links[$path] = $link
    return $link
}
$desktop = Join-Path $env:TEMP "QAT-shortcut-fake-test"
$install = "C:\QuantAdvisoryTerminal"
Set-QatShortcuts $shell $desktop $install
$normal = $shell.Links[(Join-Path $desktop "Quant Advisory Terminal.lnk")]
$settings = $shell.Links[(Join-Path $desktop "QAT Settings.lnk")]
$target = Join-Path $install "QuantAdvisoryTerminal.exe"
if ($shell.Links.Count -ne 2 -or -not $normal.Saved -or -not $settings.Saved) {
    throw "Both shortcuts must be saved side by side"
}
if ($normal.TargetPath -ne $target -or $settings.TargetPath -ne $target -or
    $normal.WorkingDirectory -ne $install -or $settings.WorkingDirectory -ne $install -or
    $normal.Arguments -ne "" -or $settings.Arguments -ne "--settings-only") {
    throw "Unexpected shortcut target, directory or arguments"
}
"""
