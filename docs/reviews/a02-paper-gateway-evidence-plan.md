# A02 paper evidence approval runbook

Each request is pending and requires separate DS approval by its exact name and full Git commit. Preserve that approval with the evidence. A request authorizes only its listed work. Run the commands from the clean reviewed checkout. For Requests A and B, `--approved-commit` takes the exact 40-character commit in that approval. The script refuses dirty, untracked, or mismatched checkouts before creating output or constructing the broker client. Use a new private output file.

## Request A — A02 paper Gateway startup timing

Keep QAT closed. The probe uses the existing paper Gateway at `127.0.0.1:4002`, client ID `99`, and the single paper account `DUQ200898`. The client ID must be free. The standalone script does not import or launch QAT or load its `auto` configuration.

```powershell
$approvedCommit = '<full commit named in the DS approval>'
$evidenceDir = Join-Path $env:LOCALAPPDATA 'QAT-A02-Evidence'
New-Item -ItemType Directory -Path $evidenceDir -Force | Out-Null
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_gateway_evidence.py startup --approval 'A02 paper Gateway startup timing' --approved-commit $approvedCommit --output (Join-Path $evidenceDir 'startup.json')
```

The probe calls the same strict `ib_async.connectAsync` startup path as QAT with a four-second timeout, `raiseSyncErrors=True`, and QAT's startup fetch fields. It sets the **ib_async `readonly` argument to false** so the library runs the completed-order phase. The script separately blocks order placement, modification through placement, cancellation, global cancellation, exercise and manual-order binding at both the IB object and transport client. Opening the app or changing the Gateway's trading permissions is outside this request.

Record positions, account updates, account multi-updates, completed orders and executions where the server supports the relevant phase. QAT excludes the client-owned open-order startup request. The probe requests the account-wide order book separately and records its completion. The reconnect disconnects and reconnects the same client instance. The JSON records the approved and observed commit, library version, host, port, client and account, per-phase timing and completion, strict connection result, and the separate inventory result. A skipped completed-order phase or strict timeout cannot count as evidence of a complete run.

## Request B — A02 paper Gateway explicit-zero evidence

**This request requires two paper orders while QAT trading is suspended.** Use one paper Trader Workstation login for account `DUQ200898`. Log the paper Gateway out first. DS uses the order ticket in **that same TWS process**. The read-only API probe attaches to its paper port `127.0.0.1:7497`, client ID `99`. The probe does not authenticate a second paper username. IBKR documents that a paper account cannot have a second username. [Paper username FAQ](https://www.interactivebrokers.com/support/faq/content/have-second-username-paper-trading-51691324)

| Sequence | Symbol | Side | Quantity | Type | Placed by |
| --- | --- | --- | ---: | --- | --- |
| 1 | BHP.AX | Buy | 20 shares | Market, DAY | DS in the single paper TWS session |
| 2 | BHP.AX | Sell | 20 shares | Market, DAY | DS in the single paper TWS session |

Use a continuous ASX session and verify the parcel requirements, approved paper account, zero starting position and no working BHP orders. Keep QAT closed and leave the Gateway logged out.

```powershell
$approvedCommit = '<full commit named in the DS approval>'
$evidenceDir = Join-Path $env:LOCALAPPDATA 'QAT-A02-Evidence'
New-Item -ItemType Directory -Path $evidenceDir -Force | Out-Null
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_gateway_evidence.py explicit-zero --approval 'A02 paper Gateway explicit-zero evidence' --approved-commit $approvedCommit --output (Join-Path $evidenceDir 'explicit-zero.json')
```

1. DS submits the buy after the baseline capture. Once its full fill is confirmed, type `CAPTURE` and wait for the completed 20-share position read and the buy execution.
2. DS submits the sell once. Once its full fill is confirmed, type `CAPTURE` again. Verify the sale executions and the absence of any BHP working order. The request places no stop and leaves no position or stop.
3. The probe immediately disconnects its API connection, reconnects to the same paper TWS session and captures a fresh flat position request, orders and executions. Preserve the pre-reconnect and post-reconnect raw callbacks separately. Record whether each completed flat response returns an explicit zero or omits the contract, and retain DS's paper confirmations outside Git.

If the initial book differs, a fill is incomplete or uncertain, any unexpected order appears, the operator loses the sole TWS login, or the probe fails, stop and report the last established holding to DS. Any cleanup beyond those approved orders requires separate direction.

## Request C — A02 paper linked and owner-client cancellation

This request establishes whether QAT's in-app multi-order resolution behaves as reviewed on paper. DS must separately approve the exact commit, fixture orders and protected paper account, a scoped QAT launch in recommend mode with trading otherwise suspended, and the cleanup plan. The current `auto` configuration is not a suitable profile for this approved experiment. This request is independent of A and B.

- Seed an approved small long position with a full standalone keeper and a duplicate sell stop linked to a sell target. On the first selection omit the linked target and verify QAT refuses before sending. Then select the duplicate and target in the same confirmation. Verify both listed permanent IDs become cancelled and exactly the full keeper remains. Preserve the offered group, the confirmation, the before and after broker evidence and the JSONL audit.
- Seed an equivalent fixture with the duplicate group owned by a separate nonzero API client on the same Gateway and username. While that client ID is busy verify that QAT refuses without requesting a cancellation. Release the fixture client's API connection and use the QAT alert again. Verify the exact cancellations are sent through the originating client ID and confirmed by the broker.
- If an already-bound manual client-0 fixture is separately approved, prove its nonzero API order ID in the same username before selecting it. An unbound order is a refusal case. QAT must not bind unrelated orders or use global cancellation. A TWS cancellation is outside the resolution path.
- Verify that an unconfirmed group remains quarantined and halted, and that **Recheck last cancellation** makes no writes to the broker. Keep the application audit, permanent IDs and independent broker evidence in a new private outside-Git directory. In the normal success case retain the full keeper until DS-approved cleanup accounts for the holding and every order.

None of these requests lifts a release gate or authorizes watchdog restoration.
