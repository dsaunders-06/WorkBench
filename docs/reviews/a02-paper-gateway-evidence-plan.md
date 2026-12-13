# A02 paper evidence approval runbook

Each request requires separate DS approval by its exact name and full Git commit. Preserve that approval with the evidence. A request authorizes only its listed work. Run the commands from the clean reviewed checkout. For each scripted request, `--approved-commit` takes the exact 40-character commit in that approval. The script refuses dirty, untracked, or mismatched checkouts before creating output or constructing the broker client. Use a new private output file.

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

Request A was approved for and run at 0e8ab69. The retry passed. [Request A review](a02-request-a-0e8ab69.md)


## Request B — A02 paper Gateway explicit-zero evidence

**Pending a separate DS approval.** QAT runs the scripted API variant while trading is suspended. There is one paper Gateway login and no TWS ticket, second username, or manual file step for DS. The script pins the same paper account and Gateway at `127.0.0.1:4002`. It uses API client ID 100 on that login. The QAT app stays closed.

| Sequence | Symbol | Side | Quantity | Type | API client |
| --- | --- | --- | ---: | --- | ---: |
| 1 | BHP.AX | Buy | 20 shares | Market, DAY | 100 |
| 2 | BHP.AX | Sell | 20 shares | Market, DAY | 100 |

QAT shows the two orders and asks DS for the fixture decision before making a connection. It verifies the account, qualified contract, continuous session and flat starting book, submits the buy once and verifies the full fill. It then submits the sell once from the verified 20-share position, matches its execution IDs, and captures a completed flat position and order read. It disconnects and reconnects the same API client for a second fresh flat capture. It records omission and an explicit zero separately. The successful end state is flat with no BHP order or stop.

Command QAT will use after approval, with a fresh private destination and the exact approved commit:

```powershell
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_order_evidence.py explicit-zero --approval 'A02 paper Gateway explicit-zero evidence' --approved-commit $approvedCommit --output $privateEvidenceJsonl
```

## Request C — A02 paper linked and owner-client cancellation

**Pending a separate DS approval.** QAT runs the scripted API fixture and its normal cancellation service without launching its app. DS approves the exact checkout and stop and target prices, and decides whether to cancel after QAT presents the broker permanent IDs. The paper Gateway and account are the same as in Request B.

| Sequence | Symbol | Side | Quantity | Type | API client |
| --- | --- | --- | ---: | --- | ---: |
| 1 | BHP.AX | Buy | 20 shares | Market, DAY | 100 |
| 2 | BHP.AX | Sell | 20 shares | Keeper stop, DAY | 100 |
| 3 | BHP.AX | Sell | 20 shares | Extra stop, OCA with the target | 101 |
| 4 | BHP.AX | Sell | 20 shares | Extra limit target, OCA with the stop | 101 |

The extra group temporarily adds sell exposure. QAT proceeds only after the named approval and an affirmative fixture decision. It verifies the 20-share holding and the working keeper, submits the extra group, disconnects its originating fixture client, and presents the stop and target for cancellation together. If DS confirms, QAT resolves the two listed orders through their originating client ID and verifies the remaining protected holding. The successful end state is long 20 BHP.AX with only the keeper. There is no automated cleanup order in this approval. An incomplete fill, unexpected order, unsafe session, or unverified cancellation pauses the workflow and records the last available evidence. QAT performs any separately approved follow-up.

Command QAT will use after approval, with the approved prices and a fresh private destination:

```powershell
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_order_evidence.py linked --approval 'A02 paper linked and owner-client cancellation' --approved-commit $approvedCommit --keeper $keeperPrice --extra-stop $extraStopPrice --target $targetPrice --output $privateEvidenceJsonl
```

The scripted fixture proves originating positive client-ID cancellation. It cannot create an unbound manual order through the TWS API. The client-0 binding results therefore remain offline evidence until a separately reviewed paper fixture already contains eligible manual orders. DS is not asked to create those orders manually.

QAT writes the request results outside Git, including the commit, operator decisions, order intents, permanent IDs and before/after broker captures. Neither scripted variant is approved. No evidence request authorizes watchdog restoration.
