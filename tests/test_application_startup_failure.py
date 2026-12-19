from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from qat import app
from qat.domain.bus import EventBus
from qat.domain.orchestrator import Orchestrator
from qat.run_marker import MARKER_FILENAME

_NORMAL = "Quant Advisory Terminal stopped - shutdown reached normally"
_REFUSAL_REASON = (
    "ConnectionRefusedError: [WinError 1225] The remote computer refused the network connection"
)


@pytest.fixture
def startup(tmp_path, monkeypatch, caplog):
    events = []
    dialogs = []
    failures = []
    state = SimpleNamespace(
        events=events,
        dialogs=dialogs,
        failures=failures,
        build_error=None,
        window_error=None,
        show_error=None,
        engine_error=None,
        loop_error=None,
        marker_path=tmp_path / MARKER_FILENAME,
    )

    class BrokerConnection:
        name = "broker-connection"

        async def start(self):
            events.append("engine started")
            if state.engine_error is not None:
                raise state.engine_error
            events.append("engine ready")

        async def stop(self):
            pytest.fail("ordered stop is outside P5-03a")

    orchestrator = Orchestrator(EventBus())
    orchestrator.register(BrokerConnection())
    runtime = SimpleNamespace(
        orchestrator=orchestrator,
        session_controller=SimpleNamespace(mark_startup_failed=failures.append),
    )

    def build(**kwargs):
        events.append("runtime build")
        if state.build_error is not None:
            raise state.build_error
        return runtime

    def show():
        events.append("window shown")
        if state.show_error is not None:
            raise state.show_error

    def window(_runtime):
        events.append("window constructed")
        if state.window_error is not None:
            raise state.window_error
        return SimpleNamespace(show=show)

    class Loop:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append("loop closed")

        def run_until_complete(self, operation):
            asyncio.run(operation)

        def run_forever(self):
            events.append("event loop")
            if state.loop_error is not None:
                raise state.loop_error

    def run():
        app._run_application(object(), Loop())

    state.run = run
    monkeypatch.setenv("QAT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("QAT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("qat.paths.ensure_app_dir", lambda: None)
    monkeypatch.setattr(
        "qat.migration.migrate_legacy_layout", lambda: SimpleNamespace(summary_line=lambda: "test")
    )
    monkeypatch.setattr("qat.logging.configure_logging", lambda *args: None)
    monkeypatch.setattr("qat.presentation.runtime.Runtime", SimpleNamespace(build_demo=build))
    monkeypatch.setattr("qat.presentation.main_window.MainWindow", window)
    monkeypatch.setattr(
        "PySide6.QtCore.QTimer",
        SimpleNamespace(singleShot=lambda *args: events.append("prompt scheduled")),
    )
    monkeypatch.setattr(
        app, "QMessageBox", SimpleNamespace(critical=lambda *args: dialogs.append(args))
    )
    caplog.set_level(logging.INFO, logger="qat.app")
    return state


def _assert_startup_failure(startup, caplog, stage, reason):
    detail = f"{stage} - {reason}"
    error = (
        f"Quant Advisory Terminal STARTUP FAILED: {detail}. "
        "The trading session did not start. Engines which had started were not stopped "
        "in order (Phase 5 P5-03b)."
    )
    text = (
        f"Startup failed: {detail}. The trading session did not start. Details are in the QAT log."
    )
    assert len(startup.dialogs) == 1
    _, title, message = startup.dialogs[0]
    assert title == "Quant Advisory Terminal - startup failed"
    assert message == text
    records = [record for record in caplog.records if record.getMessage() == error]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is not None
    assert _NORMAL not in caplog.messages
    marker = json.loads(startup.marker_path.read_text(encoding="utf-8"))
    assert marker["outcome"] == "startup_failed"
    assert marker["detail"] == detail
    assert "prompt scheduled" not in startup.events
    assert "event loop" not in startup.events


def test_connection_refused_is_a_controlled_startup_failure(startup, caplog):
    startup.engine_error = ConnectionRefusedError(
        "[WinError 1225] The remote computer refused the network connection"
    )

    with pytest.raises(SystemExit) as caught:
        startup.run()

    assert caught.value.code == 1
    _assert_startup_failure(startup, caplog, "engine broker-connection", _REFUSAL_REASON)
    assert startup.failures == [f"engine broker-connection - {_REFUSAL_REASON}"]


def test_runtime_build_failure_is_a_controlled_startup_failure(startup, caplog):
    startup.build_error = RuntimeError("configured broker unavailable")

    with pytest.raises(SystemExit) as caught:
        startup.run()

    assert caught.value.code == 1
    _assert_startup_failure(
        startup, caplog, "runtime build", "RuntimeError: configured broker unavailable"
    )
    assert startup.failures == []
    assert "window constructed" not in startup.events


@pytest.mark.parametrize("failure_field", ["window_error", "show_error"])
def test_window_failure_is_a_controlled_startup_failure(startup, caplog, failure_field):
    setattr(startup, failure_field, RuntimeError("window unavailable"))

    with pytest.raises(SystemExit) as caught:
        startup.run()

    assert caught.value.code == 1
    _assert_startup_failure(startup, caplog, "window", "RuntimeError: window unavailable")
    assert startup.failures == ["window - RuntimeError: window unavailable"]
    assert "engine started" not in startup.events


def test_startup_failure_dialog_reason_is_single_line_and_bounded(startup, caplog):
    startup.engine_error = RuntimeError("first line\nsecond line " + "x" * 1000)

    with pytest.raises(SystemExit) as caught:
        startup.run()

    assert caught.value.code == 1
    assert len(startup.dialogs) == 1
    text = startup.dialogs[0][2]
    assert text.startswith(
        "Startup failed: engine broker-connection - RuntimeError: first line second line"
    )
    assert "\n" not in text
    assert len(text) <= 400
    assert text.endswith("The trading session did not start. Details are in the QAT log.")
    assert any(record.exc_info for record in caplog.records if "STARTUP FAILED" in record.message)


def test_exception_after_start_records_abnormal_exit_and_reraises(startup, caplog):
    startup.loop_error = RuntimeError("loop failed")

    with pytest.raises(RuntimeError, match="loop failed") as caught:
        startup.run()

    assert caught.value is startup.loop_error
    error = "Quant Advisory Terminal stopped ABNORMALLY: RuntimeError: loop failed"
    records = [record for record in caplog.records if record.getMessage() == error]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is not None
    assert _NORMAL not in caplog.messages
    assert startup.dialogs == []
    assert startup.failures == []
    marker = json.loads(startup.marker_path.read_text(encoding="utf-8"))
    assert marker["outcome"] == "runtime_error"
    assert marker["detail"] == "RuntimeError: loop failed"
    assert startup.events.index("engine ready") < startup.events.index("prompt scheduled")


def test_normal_close_releases_marker_and_schedules_prompt_after_start(startup, caplog):
    startup.run()

    assert caplog.messages.count(_NORMAL) == 1
    assert not startup.marker_path.exists()
    assert startup.dialogs == []
    assert startup.failures == []
    assert startup.events.count("prompt scheduled") == 1
    assert startup.events.index("engine ready") < startup.events.index("prompt scheduled")
    assert startup.events.index("prompt scheduled") < startup.events.index("event loop")
