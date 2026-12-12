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
