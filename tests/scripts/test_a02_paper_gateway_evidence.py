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


@pytest.mark.asyncio
async def test_startup_reconnects_one_client_and_includes_completed_orders(monkeypatch):
    from ib_async import StartupFetch

    from scripts import a02_paper_gateway_evidence as probe_module

    trial_client = PaperEvidenceClient()
    connects = []
    closed = []

    async def connect(*args, **kwargs):
        connects.append((args, kwargs))
        trial_client.timings.append({"request": "reqCompletedOrdersAsync", "outcome": "completed"})

    async def account_wide():
        return []

    monkeypatch.setattr(probe_module, "PaperEvidenceClient", lambda: trial_client)
    monkeypatch.setattr(trial_client, "connectAsync", connect)
    monkeypatch.setattr(trial_client, "managedAccounts", lambda: [ACCOUNT])
    monkeypatch.setattr(trial_client, "reqAllOpenOrdersAsync", account_wide)
    monkeypatch.setattr(trial_client, "disconnect", lambda: closed.append(True))
    report = {"trials": []}
    await probe_module.startup(report)
    assert len(connects) == len(closed) == 2
    for args, options in connects:
        assert args == (HOST, PORT, CLIENT_ID)
        assert options["readonly"] is False
        assert options["fetchFields"] & StartupFetch.ORDERS_COMPLETE
        assert not options["fetchFields"] & StartupFetch.ORDERS_OPEN
    assert [trial["completed_account_wide_order_count"] for trial in report["trials"]] == [0, 0]


@pytest.mark.parametrize("fault", ["wrong-commit", "dirty"])
def test_request_refuses_a_dirty_or_different_commit_before_opening_output(
    tmp_path, monkeypatch, capsys, fault
):
    import sys

    from scripts import a02_paper_gateway_evidence as probe_module

    actual = "a" * 40
    approved = "b" * 40 if fault == "wrong-commit" else actual
    destination = tmp_path / "capture.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "a02",
            "startup",
            "--approval",
            probe_module.APPROVALS["startup"],
            "--approved-commit",
            approved,
            "--output",
            str(destination),
        ],
    )

    def git_output(args, **kwargs):
        if "rev-parse" in args:
            return actual
        if "status" in args:
            return " M scripts/a02_paper_gateway_evidence.py" if fault == "dirty" else ""
        pytest.fail("unexpected git command")

    monkeypatch.setattr(probe_module.subprocess, "check_output", git_output)
    monkeypatch.setattr(
        probe_module, "PaperEvidenceClient", lambda: pytest.fail("broker transport constructed")
    )
    with pytest.raises(SystemExit) as failure:
        probe_module.main()
    assert failure.value.code == 2
    expected = "checkout is dirty" if fault == "dirty" else "commit named in the approval"
    assert expected in capsys.readouterr().err
    assert not destination.exists()


@pytest.mark.asyncio
async def test_flat_probe_records_a_fresh_paper_tws_session_after_disconnect(monkeypatch):
    from types import SimpleNamespace

    from scripts import a02_paper_gateway_evidence as evidence

    connections = []
    disconnections = []

    async def connect_paper(**kwargs):
        connections.append(kwargs)

    async def qualify(*args):
        return [SimpleNamespace(conId=17)]

    client = SimpleNamespace(
        connect_paper=connect_paper,
        disconnect=lambda: disconnections.append(True),
        qualifyContractsAsync=qualify,
        timings=[],
    )

    def row(perm_id, execution_id, side):
        return {"perm_id": perm_id, "execution_id": execution_id, "side": side, "quantity": 20}

    buy, sell = row(11, "buy", "BOT"), row(22, "sell", "SLD")
    stages = iter(
        [
            {"orders": [], "positions_callbacks": [], "executions": []},
            {
                "orders": [],
                "positions_callbacks": [{"account": ACCOUNT, "quantity": 20}],
                "executions": [buy],
            },
            {
                "orders": [],
                "positions_callbacks": [{"account": ACCOUNT, "quantity": 0}],
                "executions": [buy, sell],
            },
            {"orders": [], "positions_callbacks": [], "executions": [buy, sell]},
        ]
    )

    async def capture(probe, con_id):
        assert probe is client and con_id == 17
        return next(stages)

    monkeypatch.setattr(evidence, "PaperEvidenceClient", lambda: client)
    monkeypatch.setattr(evidence, "capture", capture)
    monkeypatch.setattr("builtins.input", lambda prompt: "CAPTURE")
    report = {}
    await evidence.explicit_zero(report)
    assert [item["port"] for item in connections] == [7497, 7497]
    assert len(disconnections) == 2
    assert report["stages"]["flat"]["position_outcome"] == "explicit_zero"
    assert report["stages"]["flat_after_reconnect"]["position_outcome"] == "omitted"


@pytest.mark.asyncio
async def test_full_startup_refuses_when_completed_orders_phase_is_skipped(monkeypatch):
    probe = PaperEvidenceClient()

    async def connect(*args, **kwargs):
        return None

    monkeypatch.setattr(probe, "connectAsync", connect)
    monkeypatch.setattr(probe, "managedAccounts", lambda: [ACCOUNT])
    with pytest.raises(ConnectionError, match="completed-order"):
        await probe.connect_paper(full_startup=True)
