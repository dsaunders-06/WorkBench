# A02 paper Gateway approval runbook

Both requests are pending. DS approves each by its exact name. Record the approval separately from the evidence. Approval of one request does not authorize the other or lift any release gate.

## Request A — A02 paper Gateway startup timing

DS authorizes a standalone read-only observation on the paper Gateway at `127.0.0.1:4002`, client ID `99`, with the single managed account `DUQ200898`. Use a quiet window with client ID 99 free. Leave QAT closed. Its `auto` configuration is neither loaded nor changed by this script, which does not import or launch the application.

From the reviewed checkout, once DS has approved **A02 paper Gateway startup timing**:

```powershell
$evidenceDir = Join-Path $env:LOCALAPPDATA 'QAT-A02-Evidence'
New-Item -ItemType Directory -Path $evidenceDir -Force | Out-Null
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_gateway_evidence.py startup --approval 'A02 paper Gateway startup timing' --output (Join-Path $evidenceDir 'startup.json')
```

The probe calls `ib_async.IB.connectAsync(readonly=True, timeout=4, raiseSyncErrors=True)` with the adapter's startup field selection. It disconnects between the initial connection and reconnect, then requests account-wide open orders separately after each completed startup. Client ID 99 prevents client-0 autobinding. The probe blocks order placement, modification through placement, cancellation, global cancellation, exercise and automatic binding at both client layers. Connection and data requests require the pinned paper account.

Keep `startup.json` outside Git. It records the Git commit, installed `ib_async` version, connection target, each startup request's start, elapsed time and outcome, strict connection result, separately completed account-wide order count, and failures. Check that every startup request completed within the client’s four-second deadline and whether strict connection succeeded on both attempts. Connection elapsed time includes sequential phases. The read-only client omits the writable-client completed-order startup phase, so this evidence is for the read-only request path.

## Request B — A02 paper Gateway explicit-zero evidence

This request **requires placing two paper orders while QAT trading is suspended**. DS places the orders manually in the approved IBKR paper order-entry interface for account `DUQ200898`. QAT stays closed. The evidence probe uses the same read-only Gateway target, flags and order guards as Request A and remains connected throughout. Use a normal continuous ASX session, confirm BHP eligibility and parcel requirements in the paper account, and verify BHP starts flat with no working orders or stops. Have DS and the evidence operator present throughout.

| Sequence | Symbol | Side | Quantity | Type | Placed by |
| --- | --- | --- | ---: | --- | --- |
| 1 | BHP.AX | Buy | 20 shares | Market, DAY | DS in the paper account |
| 2 | BHP.AX | Sell | 20 shares | Market, DAY | DS in the paper account |

From the same reviewed checkout, once DS has approved **A02 paper Gateway explicit-zero evidence**:

```powershell
$evidenceDir = Join-Path $env:LOCALAPPDATA 'QAT-A02-Evidence'
New-Item -ItemType Directory -Path $evidenceDir -Force | Out-Null
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_gateway_evidence.py explicit-zero --approval 'A02 paper Gateway explicit-zero evidence' --output (Join-Path $evidenceDir 'explicit-zero.json')
```

1. Wait for the probe to confirm the baseline request completed. DS submits the buy once. After DS confirms its full fill, the evidence operator types `CAPTURE`. Wait for the probe to confirm the completed position response contains the qualified BHP contract and 20 shares.
2. DS submits the sell once. After DS confirms its full fill, the evidence operator types `CAPTURE` again. Verify that the ending position is flat from the executions and paper account evidence and that there is no open BHP order or stop. No stop is placed during this request, and no stop can remain afterwards.
3. Preserve `explicit-zero.json` and DS's paper confirmations outside Git. Compare the new buy and sell execution IDs, sides, quantities and permanent IDs with the completed position callbacks, cache and open-order reads. Record whether the completed flat response contains the expected account-and-contract zero or omits the row. Omission leaves A02 recovery pending.

If the initial book differs, a fill is partial or uncertain, any unexpected order appears, the session disconnects, or the probe fails, pause and report the last confirmed holding and working orders to DS. Any cleanup beyond the two approved orders requires separate DS direction. Both paper evidence gates and the separate watchdog restoration gate remain open.
