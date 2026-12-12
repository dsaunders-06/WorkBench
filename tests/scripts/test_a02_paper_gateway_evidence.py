"""Offline evidence-probe guards. Neither request contacts a Gateway here."""

import pytest

from scripts.a02_paper_gateway_evidence import (
    ACCOUNT,
    CLIENT_ID,
    HOST,
    PORT,
    PaperEvidenceClient,
    position_outcome,
)


@pytest.mark.asyncio
async def test_startup_probe_pins_read_only_connection(monkeypatch):
    probe = PaperEvidenceClient()
    connection = []

    async def connect(*args, **kwargs):
        connection.append((args, kwargs))

    monkeypatch.setattr(probe, "connectAsync", connect)
    monkeypatch.setattr(probe, "managedAccounts", lambda: [ACCOUNT])
    await probe.connect_paper()
    args, options = connection[0]
    assert args == (HOST, PORT, CLIENT_ID)
    assert options["timeout"] == 4
    assert options["readonly"] and options["raiseSyncErrors"]
    assert options["account"] == ACCOUNT


@pytest.mark.parametrize(
    "method", ["placeOrder", "cancelOrder", "reqGlobalCancel", "reqAutoOpenOrders"]
)
def test_evidence_probe_denies_order_mutations_at_both_layers(method):
    probe = PaperEvidenceClient()
    for layer in (probe, probe.client):
        with pytest.raises(PermissionError):
            getattr(layer, method)()


def test_flat_position_evidence_records_omission_separately_from_zero():
    snapshot = {"orders": [], "positions_callbacks": []}
    assert position_outcome(snapshot, 0) == "omitted"
    snapshot["positions_callbacks"] = [{"account": ACCOUNT, "quantity": 0}]
    assert position_outcome(snapshot, 0) == "explicit_zero"
