"""P4-01: replay the IBKR codes behind seven of the 19 historical halt trips.

DS kept halt-on-unknown on 17 December 2026 (Phase 4 item 3).
Order-scoped 10349 (four trips) halts deliberately because it means IBKR
overrode the time-in-force QAT asked for. Since M173 (e5b16ca), every order
states its TIF; see tests/data/broker/test_every_order_states_its_time_in_force.py.
Order-scoped 10148 (three trips), cancelling an already-cancelled leg, was
reclassified as REJECT in M172 (77d5485). Changing either result needs DS's
approval.
"""

import pytest

from qat.data.broker.ib_errors import (
    BENIGN_ORDER_REJECT_CODES,
    BENIGN_ORDER_WARN_CODES,
    ErrorAction,
    classify,
)


def test_order_scoped_tif_preset_notice_halts() -> None:
    """P4-01: four historical 10349 trips remain deliberate halts."""
    assert classify(10349, is_order_scoped=True) is ErrorAction.HALT


def test_order_scoped_already_cancelled_leg_rejects() -> None:
    """P4-01: three historical 10148 trips now reject without a halt."""
    assert classify(10148, is_order_scoped=True) is ErrorAction.REJECT


@pytest.mark.parametrize("code", [10349, 10148])
def test_unscoped_historical_codes_are_ignored(code: int) -> None:
    """P4-01: neither historical code acts on an unscoped message."""
    assert classify(code, is_order_scoped=False) is ErrorAction.IGNORE


def test_tif_preset_notice_is_in_neither_benign_set() -> None:
    """P4-01: 10349 remains outside both enumerated benign sets."""
    assert 10349 not in BENIGN_ORDER_WARN_CODES
    assert 10349 not in BENIGN_ORDER_REJECT_CODES
