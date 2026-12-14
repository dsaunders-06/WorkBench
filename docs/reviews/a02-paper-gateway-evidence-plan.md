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

**Approved only at `44db35e675bd1a7da5cacc8b528a823599e65fb9`.** DS authorized one scheduled resumption of this chat at 10:20 Sydney time on 14 December 2026. The run window is 10:15 through 15:45 Sydney time on an ASX trading day on or after 14 December. QAT must record continuous trading, a current BHP.AX trading status without a halt, the exact clean checkout, and that the agent entered the initial fixture `APPROVE` under this approval. If the session, account, starting book or any fill differs, stop. After any send, there is no retry or extra order. Capture the live book read-only and promptly report the last verified holding and every working broker order. The authorization pins the earlier script and does not include the revised cleanup. QAT runs the scripted API variant while trading is suspended. There is one paper Gateway login and no TWS ticket, second username, or manual file step for DS. The script pins the same paper account and Gateway at `127.0.0.1:4002`. It uses API client ID 100 on that login. The QAT app stays closed.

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
| Optional close | BHP.AX | Sell | Verified fixture holding up to 20 shares | Market, DAY, after DS confirms | 100 |

The extra group temporarily adds sell exposure. QAT proceeds only after the named approval and an affirmative fixture decision. It verifies the 20-share holding and the working keeper, submits the extra group, disconnects its originating fixture client, and presents the stop and target for cancellation together. If DS confirms, QAT resolves the two listed orders through their originating client ID and verifies the remaining protected holding. After the linked resolution, QAT verifies the 20-share holding and the keeper and offers DS a final close decision. If DS confirms against the live keeper ID, QAT rechecks the book, cancels that keeper and verifies the cancellation before selling the verified paper holding at market once. Both parentless OCA orders transmit individually. [IBKR order placement](https://www.interactivebrokers.com/docs/tws-api/doc/orders/place-order)

For price checks, Request C selects IBKR market-data tier 3 before each snapshot on the connection that requests it. The snapshot deadline allows for the IBKR snapshot window. Each accepted quote must supply both prices in its own snapshot. Evidence records the requested tier, the broker-reported tier when available, the UTC receipt time and its source, and the last-trade time when IBKR supplies it. [IBKR delayed market data](https://www.interactivebrokers.com/docs/tws-api/doc/md/delayed-data) · [IBKR snapshot and tick fields](https://www.interactivebrokers.com/docs/tws-api/doc/md/streaming-data)

When a revised fixture exits after a send, QAT uses each originating client to cancel and verify the non-keeper fixture orders. The only automatic keeper cancellations are a verified working remainder larger than the verified long holding, or a verified working keeper with a completed explicit-zero position. QAT checks the keeper identity, total size, reported fills and remaining quantity and compares the approved and observed prices on the ASX sell tick grid. A fresh IBKR wire callback must also show a parentless DAY stop with no OCA group. A failed read, missing position row, or keeper with changed or incomplete evidence leaves the keeper in place. QAT reports a known uncovered or possibly unprotected holding and offers a close for a verified positive quantity. The close requires a fresh DS decision and either the exact verified keeper or completed evidence that it is terminal. Any unresolved non-keeper order blocks the sale. The script offers the close before 15:45 Sydney time because the keeper is a DAY order. If DS defers, the keeper remains subject to its DAY expiry. QAT records cancellation evidence, uncertainty and the final book. It does not retry a market order, resize a stop, or submit a replacement without a new decision. [IBKR cancellation ownership](https://www.interactivebrokers.com/docs/tws-api/doc/orders/cancel-order)

Command QAT will use after approval, with the approved prices and a fresh private destination:

```powershell
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_order_evidence.py linked --approval 'A02 paper linked and owner-client cancellation' --approved-commit $approvedCommit --keeper $keeperPrice --extra-stop $extraStopPrice --target $targetPrice --output $privateEvidenceJsonl
```

The scripted fixture proves originating positive client-ID cancellation. It cannot create an unbound manual order through the TWS API. The client-0 binding results therefore remain offline evidence until a separately reviewed paper fixture already contains eligible manual orders. DS is not asked to create those orders manually.

QAT writes the request results outside Git, including the commit, operator decisions, order intents, permanent IDs and before/after broker captures. The revised script has no live approval. Request C is unapproved. No evidence request authorizes watchdog restoration.


## 13 December 2026 checkpoint

The working `exit_recovery.json` was read with no writes. It contained zero plans and therefore zero plans without capture details. No credential or order evidence was copied into Git. The one-time Request B resumption was created and verified active. The dedicated checkout was clean at the exact approved SHA. No broker contact or market-status claim was made ahead of the authorized window.

## Close-only approval for the existing Request C holding

**Pending DS approval by name and exact commit.** The request name is
`A02 paper close existing BHP holding`. The last completed account capture from
Request C showed DUQ200898 long 20 BHP.AX and keeper 1692346938 as the only working
order, a DAY sell stop for 20 at AUD 54.02, owned by client 100. This is the
starting book the script requires. It reads the current account-wide book and
verifies fresh keeper terms. If the holding, account, keeper, order book or
session differs, it stops. In particular, if the DAY keeper has expired by the
next session, the approved close-only path refuses to send a sale and reports
what it finds for a new DS decision.

The script opens the loopback paper Gateway at `127.0.0.1:4002` using client 100,
holds the application lock and records the DS decision that trading is suspended.
After the exact request is approved and `APPROVE` is entered, it cancels only
keeper 1692346938 through client 100. It requires a completed cancelled order with
zero fills, a completed position request still showing long 20, and a fresh empty
open-order book. It then sends one DAY market sell for 20 and requires correlated
executions and a completed flat book. An omitted BHP row establishes flatness
only with the verified sale. If any step fails, it logs the latest book and any
working orders if readable. No retry, extra cancellation, or replacement stop is
sent. The ascertained filled quantity may be less than 20 when the outcome is
uncertain, so the latest verified holding is recorded separately from any
omission.

Use a clean detached checkout of the reviewed commit and a new private output
path outside Git. The script requires continuous ASX trading and at least 85
seconds before the 15:45 Sydney cutoff before sending the cancellation. The
cancellation, sale and proof of flatness must complete before that cutoff. The
account evidence can be collected after a failure. No QAT application launch or
live configuration access is needed.

```powershell
& 'C:\Claude Programming\.venv\Scripts\python.exe' -B .\scripts\a02_paper_order_evidence.py close-only --approval 'A02 paper close existing BHP holding' --approved-commit $approvedCommit --output $privateEvidenceJsonl
```

A new Request C needs a fresh DS approval after the paper account is verified
flat.
