"""Characterise the ten quoted historical orphan messages, without broker I/O.

The quote gives the remaining quantity and display ID, not a durable account,
contract or broker order-ID mapping. Neither detector reads those fields.
Average cost is immaterial. The working-status choice is the existing
test_resting_orders.py helper's PreSubmitted; all working statuses have the
same effect here. The ungrouped variant has neither OCA nor parent identity.
A grouped variant is a counterfactual, except for the actual JHX OCA value
recorded in resting_orders.py and the already-linked A2M and COH pairs.
"""

from __future__ import annotations

import pytest

from qat.data.broker.adapter import Position, RestingOrder
from qat.domain.oms.resting_orders import (
    SymbolOrderDivergence,
    explain_entries_in_flight,
    unjustified_resting_risk,
)


def _sell_pair(
    symbol: str,
    target_id: str,
    stop_id: str,
    quantity: float,
    target: float,
    stop: float,
    oca: str | None,
) -> list[RestingOrder]:
    return [
        RestingOrder(
            symbol=symbol,
            order_id=target_id,
            side="sell",
            order_type="LMT",
            quantity=quantity,
            status="PreSubmitted",
            owner_client_id=1,
            oca_group=oca,
            limit_price=target,
        ),
        RestingOrder(
            symbol=symbol,
            order_id=stop_id,
            side="sell",
            order_type="STP",
            quantity=quantity,
            status="PreSubmitted",
            owner_client_id=1,
            oca_group=oca,
            stop_price=stop,
        ),
    ]


def _buy(symbol: str, order_id: str, quantity: float) -> RestingOrder:
    return RestingOrder(
        symbol=symbol,
        order_id=order_id,
        side="buy",
        order_type="MKT",
        quantity=quantity,
        status="PreSubmitted",
        owner_client_id=1,
    )


def _measure(
    findings: list[SymbolOrderDivergence],
) -> list[tuple[str, float, float, float, bool]]:
    return [(item.side, item.resting, item.justified, item.excess, item.flat) for item in findings]


def _scan(
    symbol: str,
    held: float,
    orders: list[RestingOrder],
) -> tuple[list[SymbolOrderDivergence], list[SymbolOrderDivergence]]:
    positions = [Position(symbol=symbol, quantity=held, avg_price=0.0)]
    divergences = unjustified_resting_risk(orders, positions)
    unexplained, explained = explain_entries_in_flight(divergences, orders, positions)
    assert all(item.symbol == symbol for item in unexplained + explained)
    return unexplained, explained


@pytest.mark.parametrize("linked", [False, True], ids=["no-group", "shared-oca"])
def test_sek_detection_1(linked: bool) -> None:
    """26 Aug false positive: 5956 resting against 2978 held.

    Two independent legs still report 2978 excess. Shared OCA nets to 2978
    and the scan reports nothing.
    """
    orders = _sell_pair(
        "SEK.AX", "550634678", "550634679", 2978, 18.85, 12.78, "replay-SEK" if linked else None
    )
    reported, explained = _scan("SEK.AX", 2978, orders)
    assert _measure(reported) == ([] if linked else [("sell", 5956, 2978, 2978, False)])
    assert explained == []


@pytest.mark.parametrize("linked", [False, True], ids=["no-group", "shared-oca"])
def test_wow_detection_2(linked: bool) -> None:
    """26 Aug false positive: 2196 resting against 1098 held.

    Independent legs still report 1098 excess; shared OCA removes the excess.
    """
    orders = _sell_pair(
        "WOW.AX", "550634675", "550634676", 1098, 44.67, 37.87, "replay-WOW" if linked else None
    )
    reported, explained = _scan("WOW.AX", 1098, orders)
    assert _measure(reported) == ([] if linked else [("sell", 2196, 1098, 1098, False)])
    assert explained == []


@pytest.mark.parametrize("linked", [False, True], ids=["no-group", "shared-oca"])
def test_jhx_detections_3_and_4(linked: bool) -> None:
    """31 Aug 00:30:15 false positives on the same partially filled entry.

    The working buy of 719 is still reported because the symbol already
    holds 378. The sell excess of 378 remains only without the shared OCA.
    Neither divergence is explained as entry in flight on a held symbol.
    """
    orders = [
        _buy("JHX.AX", "1031062661", 719),
        *_sell_pair(
            "JHX.AX",
            "1031062662",
            "1031062663",
            378,
            46.01,
            39.39,
            "1031062661" if linked else None,
        ),
    ]
    reported, explained = _scan("JHX.AX", 378, orders)
    expected = [("buy", 719, 0, 719, False)]
    if not linked:
        expected.append(("sell", 756, 378, 378, False))
    assert _measure(reported) == expected
    assert explained == []


@pytest.mark.parametrize("linked", [False, True], ids=["no-group", "shared-oca"])
def test_jhx_detection_5(linked: bool) -> None:
    """31 Aug 00:35:15 false positive: 2194 resting against 1097 held.

    The same legs, now full size, still report 1097 excess without grouping;
    with the later-observed OCA 1031062661 there is no divergence.
    """
    orders = _sell_pair(
        "JHX.AX",
        "1031062662",
        "1031062663",
        1097,
        46.01,
        39.39,
        "1031062661" if linked else None,
    )
    reported, explained = _scan("JHX.AX", 1097, orders)
    assert _measure(reported) == ([] if linked else [("sell", 2194, 1097, 1097, False)])
    assert explained == []


def _a2m_legs() -> list[RestingOrder]:
    return _sell_pair("A2M.AX", "1216552518", "1216552519", 9636, 8.08, 6.24, "1216552517")


def test_a2m_detection_6() -> None:
    """4 Sep real orphan: linked stop and target on a flat symbol, no buy.

    OCA nets the legs, but there is no holding or entry to justify even one.
    Today's scan must still report all 9636 shares as unexplained.
    """
    reported, explained = _scan("A2M.AX", 0, _a2m_legs())
    assert _measure(reported) == [("sell", 9636, 0, 9636, True)]
    assert [leg.order_id for leg in reported[0].legs] == ["1216552518", "1216552519"]
    assert explained == []


def test_a2m_one_share_buy_does_not_explain_the_orphan() -> None:
    """A hypothetical one-share buy cannot excuse 9636 resting orphan shares."""
    reported, explained = _scan("A2M.AX", 0, [_buy("A2M.AX", "one-share-buy", 1), *_a2m_legs()])
    assert _measure(reported) == [("sell", 9636, 0, 9635, True)]
    assert _measure(explained) == [("buy", 1, 0, 1, True)]


@pytest.mark.parametrize("linked", [False, True], ids=["logged-solo", "shared-oca"])
def test_tah_detection_7(linked: bool) -> None:
    """4 Sep false positive: two logged solo legs against 64229 held.

    The logged solo groups still add to 128458 and report 64229 excess.
    Counterfactual shared OCA produces no divergence.
    """
    orders = _sell_pair(
        "TAH.AX", "579188642", "579188643", 64229, 1.075, 0.8, "replay-TAH" if linked else None
    )
    reported, explained = _scan("TAH.AX", 64229, orders)
    assert _measure(reported) == ([] if linked else [("sell", 128458, 64229, 64229, False)])
    assert explained == []


@pytest.mark.parametrize("linked", [False, True], ids=["logged-solo", "shared-oca"])
def test_twe_detection_8(linked: bool) -> None:
    """4 Sep false positive: two logged solo legs against 10412 held.

    The logged solo groups still report 10412 excess; shared OCA clears it.
    """
    orders = _sell_pair(
        "TWE.AX", "579188639", "579188640", 10412, 6.21, 5.14, "replay-TWE" if linked else None
    )
    reported, explained = _scan("TWE.AX", 10412, orders)
    assert _measure(reported) == ([] if linked else [("sell", 20824, 10412, 10412, False)])
    assert explained == []


def test_coh_detections_9_and_10() -> None:
    """10 Sep two false positives on a flat symbol and its working buy.

    Logged OCA-linked legs net to 363. The 363-share buy explains itself
    and the full sell divergence; neither is reported as an orphan today.
    """
    orders = [
        _buy("COH.AX", "34732497", 363),
        *_sell_pair(
            "COH.AX",
            "34732498",
            "34732499",
            363,
            157.45,
            126.09,
            "qat-a85467b45c0f41dda1c4503c4fd0b6c6",
        ),
    ]
    reported, explained = _scan("COH.AX", 0, orders)
    assert reported == []
    assert _measure(explained) == [("buy", 363, 0, 363, True), ("sell", 363, 0, 363, True)]
