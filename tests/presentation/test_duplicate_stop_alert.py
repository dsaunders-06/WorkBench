import pytest

from qat.config import Settings
from qat.data.broker.adapter import RestingOrder
from qat.domain.oms.duplicate_stop_resolution import DuplicateStopAlert
from qat.presentation.risk_console import RiskConsoleScreen
from qat.presentation.runtime import Runtime


def test_duplicate_stop_banner_shows_evidence_without_defaulting_to_a_cancel(
    qtbot, tmp_path, monkeypatch
):
    settings = Settings(_env_file=None, data_dir=str(tmp_path))
    runtime = Runtime.build_demo(settings=settings)
    first = RestingOrder("AAA.AX", "11", "sell", "STP", 10, "Submitted", perm_id=11, stop_price=90)
    second = RestingOrder("AAA.AX", "22", "sell", "STP", 10, "Submitted", perm_id=22, stop_price=91)
    alert = DuplicateStopAlert("AAA.AX", 10, (first, second), (11,), 11)
    runtime.oms.duplicate_stops.active[alert.symbol] = alert
    screen = RiskConsoleScreen(runtime)
    qtbot.addWidget(screen)
    screen.show()
    text = screen.duplicate_stop_banner.text()
    assert all(piece in text for piece in ("AAA.AX", "10", "11", "22", "90", "91", "QAT"))
    monkeypatch.setattr(
        "qat.presentation.risk_console.QInputDialog.getItem", lambda *a: (a[3][0], True)
    )
    monkeypatch.setattr(
        screen, "_schedule", lambda *_a: pytest.fail("cancel scheduled without a selection")
    )
    screen.duplicate_stop_button.click()
    assert screen.duplicate_stop_banner.isVisible()


def test_cancel_confirmation_lists_every_order_and_defaults_to_abort(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    runtime = Runtime.build_demo(settings=Settings(_env_file=None, data_dir=str(tmp_path)))
    screen = RiskConsoleScreen(runtime)
    qtbot.addWidget(screen)
    keep = RestingOrder(
        "AAA.AX",
        "11",
        "sell",
        "STP LMT",
        10,
        "Submitted",
        perm_id=11,
        stop_price=90,
        limit_price=89,
    )
    cancel = (
        RestingOrder("AAA.AX", "22", "sell", "STP", 10, "Submitted", perm_id=22, stop_price=91),
        RestingOrder("AAA.AX", "33", "sell", "LMT", 8, "Submitted", perm_id=33, limit_price=110),
    )
    calls = []

    def answer(*args):
        calls.append(args)
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(QMessageBox, "question", answer)
    assert not screen._confirm_duplicate_cancel(cancel, keep)
    assert len(calls) == 1
    assert calls[0][-1] == QMessageBox.StandardButton.Cancel
    assert all(
        piece in calls[0][2] for piece in ("11", "22", "33", "89", "90", "91", "110", "8", "10")
    )


def test_cancel_confirmation_refuses_to_present_an_unknown_price(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    runtime = Runtime.build_demo(settings=Settings(_env_file=None, data_dir=str(tmp_path)))
    screen = RiskConsoleScreen(runtime)
    qtbot.addWidget(screen)
    keep = RestingOrder("AAA.AX", "11", "sell", "STP", 10, "Submitted", perm_id=11, stop_price=90)
    missing = RestingOrder("AAA.AX", "22", "sell", "LMT", 10, "Submitted", perm_id=22)
    warnings = []

    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args: pytest.fail("Unknown price cannot be confirmed")
    )
    assert not screen._confirm_duplicate_cancel((missing,), keep)
    assert len(warnings) == 1
