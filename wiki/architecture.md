# System Architecture & Trading Rules

## 1. Overview
- **Goal:** Solo Python quantitative share trading application.
- **Core Stack:** Python, pytest, Pandas/NumPy.

## 2. Data & Broker Integration
- *Data Source:* [TBD - update when chosen]
- *Broker API:* [TBD - update when chosen]

### IBKR execution evidence

The OMS retains the IBKR acknowledgement and order identity, then accounts
the execution using the UTC timestamp from `reqExecutions`. Streamed fill
times serve as diagnostics because the paper probes observed a difference of
11 hours between the two paths.

An IBKR execution scan retains its stored replay boundary because a newer
execution does not establish that earlier reports were delivered. The OMS
retains cumulative receipts for that window, rechecks available executions
on retry and accepts valid rows alongside rejected data. The boundary and
receipts survive restart. Historical execution scopes require separate
review before changing the boundary.

At startup the OMS separates cumulative fills across the position read. The
shares on each execution show how much of the cumulative total must precede
it. A row whose earlier shares are missing waits for those reports. If a
fill overlaps adoption, the OMS compares the current broker holding with the
quantities implied by each possible prefix of the overlapping executions. A
unique match allows it to refresh only that holding and its position-read
window. A later report already reflected in that newer holding is written
to the ledger without increasing tracked shares again. An unresolved
difference halts order flow.

An order-status acknowledgement identifies the order and reported quantity.
Every IBKR execution timestamp and fill receipt comes from `reqExecutions`.
Unexplained position differences or acknowledgements above the approved size
trip the kill switch.

When an IBKR execution is late enough to overlap or precede the position
baseline, the OMS corroborates the holding with a completed position request.
Startup replay also obtains this evidence before writing a fill receipt.
A temporary failure leaves the fill eligible for replay. A retry waits for
the earlier position request to finish before issuing another on that session.

The OMS combines pending deliveries with newly requested executions in
time order. It keeps buy increments separate when a pending sell needs an
earlier lot. Before combining cumulative rows, it verifies that the
execution's shares follow the previous total and that the total traded value
increases. Therefore a missing prefix waits and a malformed row or
impossible increment leaves unrelated valid orders available for accounting.

An acknowledged buy and an omitted sell can leave the same net holding after
a position refresh. If a later difference matches the unreceipted buy, the OMS
latches a halt against the symbol and order. Acknowledgement quantity serves
only to identify the case. An existing exit handoff can still restore its
captured protective stop.

To enable an operator reset, requested executions must corroborate durable
fill receipts for the acknowledged buy and account for the net change on
each side of the refresh. An earlier buy may require the missing offsetting
sell and the later movement. A buy reported after the refresh can account for
that movement directly. A completed position request must then agree with
the OMS. Restart or a subsequent fill scan invalidates the verification and
requires fresh evidence.

When `reqExecutions` can no longer return the disputed history or the stored
hold cannot be decoded, DS can approve an offline override from independent
evidence. The operator cites the evidence, supplies its SHA-256 and the
SHA-256 of the reviewed hold state, and records how all affected fills and
positions reconcile. The override journal is durable before the hold is
removed. Order flow stays halted until a separate operator reset. Restart
requires the journal record to corroborate a stored override.

### Watchdog integration review

The protective-stop watchdog is disabled in normal application wiring.
A saved watchdog restoration plan stays held during restart recovery.
An existing exit handoff can still restore its captured stop after a halt.
A timed-out account-wide open-order request must drain before another is
issued, so its late completion cannot present an empty book to recovery.
Startup and reconnect leave the open-order stream to the adapter's
account-wide request. Order actions and inventory reads stay blocked while
the connection is synchronizing and after failed synchronization. A fresh
connection fences off callbacks from the old transport.
A02 exit release and captured-stop recovery keep their order inventory
and position checks within the same broker session. A reconnect during
preflight forces a fresh read before any order may be sent.
A captured recovery plan can clear for flatness only after a completed
same-session position request reports one QAT-owned zero for the symbol.
An omitted, foreign or ambiguous holding keeps the plan pending.
The approved in-place GTC renewal path continues to require exact broker
terms and human sign-off. [Watchdog design and scope](../docs/PROTECTION_WATCHDOG.md)

## 3. Risk & Execution Guardrails
- No look-ahead bias in signal or indicator calculations.
- Explicit handling for missing bars (`NaN`), zero-volume bars, and market gaps.
- All live execution logic must pass `pytest` unit tests and paper-trading validation first.
## Duplicate protective stops

The resting-order scan shows a persistent alert when more than one working sell stop exists for a symbol or its working stop quantity exceeds the known QAT holding. The position remains under the existing resting-order quarantine. Detection leaves the kill switch and broker orders alone. The open-order read has the configured broker timeout, and its failure is visible in QAT until the next successful read.

In the Risk Console, the operator sees each stop's broker permanent ID, quantity, price and any known QAT origin. A unique covering stop whose identity matches a durable QAT leg is recommended. The operator chooses a specific retained stop and a specific cancellation, or records a decision to leave the stops in place. The alert contains no default decision.

Before transmission QAT checks the selected stop against a fresh account-wide order book and a completed position request in the same session. It refuses a stale or partly filled choice, a missing or inadequately sized survivor, and any linked cancellation it cannot isolate. The single-stop action can be used while halted. It leaves the halt and quarantine in place. QAT checks broker cancellation evidence and confirms exactly one matching covering stop. If it cannot, it retains the alert, trips the switch and offers a read-only recheck. The append-only local journal records the shown orders, decision and evidence for each operator action, and restores pending alerts on restart.

By DS's decision of 18 December 2026, manual-order binding and approved GTC renewal may also proceed while halted under their own explicit approvals. Neither action clears the halt. These policies are pinned by `tests/safety/test_phase4_halt_policy_pins.py`.

Phase 4 (P4-02, P4-03 and P4-05, 18 December 2026) makes the orphan sweep, corporate-action repricing and the exit release's broker cancellation refuse while halted. The chosen-stop cancellation, manual-order binding and approved GTC renewal remain permitted under DS's explicit approval rules. The normal connection requires a positive client ID (P4-04), preserving client 0 for the separately approved binding route. Regression coverage is in `tests/safety/test_phase4_code_changes.py`.

A retained stop may move between `Submitted` and `PreSubmitted` at send time
or between cancellations. Each check requires one live record for that
permanent ID and identical order terms. The projected book must still contain
exactly one covering sell stop. If the retained order changes terms or leaves
those working states, QAT refuses before any send or stops the batch after an
earlier send and marks the result uncertain.

Before each later cancellation in a batch, QAT validates the projected book
again from the latest open trades. It matches each still-visible selection
to a unique broker identity before excluding it from the remaining sell
exposure. That includes an earlier cancellation still showing `PendingCancel`
or `Submitted`. If QAT cannot verify the latest book,
or the projected book would leave unsafe sell exposure or affect an unselected
linked order, QAT stops the batch, journals the result as uncertain and trips
the kill switch.

## IBKR ownership for individual protective cancellations

IBKR's individual API cancellation uses the client ID that owns the order. An account-wide order view or the master client ID supplies visibility. An order owned by a different positive API client ID can be handled from that original client ID on the same Gateway username when the ID is available. QAT uses a temporary owning connection and checks the scoped order snapshot, permanent identity, account and contract before sending. It refuses unavailable owners or a batch with no common owning client session. [IBKR individual cancellation](https://www.interactivebrokers.com/docs/tws-api/doc/orders/cancel-order) · [IBKR account-wide and client-scoped reads](https://interactivebrokers.github.io/tws-api/open_orders.html)

A manual TWS order can be individually cancelled by API client 0 after IBKR has assigned a nonzero bound API order ID for the current username. Account-wide reads do not bind orders. The documented binding calls affect sets of manual orders and can cancel and resubmit working exchange orders. QAT opens an owning client-0 connection without automatic binding, accepts an already-bound order when its exact identity is proved, and refuses an unbound order. It does not use global cancellation. [IBKR manual-order binding and exchange-side effects](https://interactivebrokers.github.io/tws-api/modifying_orders.html)

An alert can close after a completed order and position read in the same session shows the duplicate or excess stop condition is gone. An explicit zero row can establish a closed holding, while an omitted row leaves it unproved. The next verified clean scan can lift the reconciler's quarantine. This resolves the duplicate-stop condition and leaves the ordinary missing-protection checks in force.

For cancellation, QAT shows the connected order group and lists every selected order and the retained stop in one confirmation with Cancel selected by default. The projected remaining book must contain one fully covering stop and no excess total working sell quantity. No working parent may be cancelled. Each listed cancellation requires independent broker confirmation with an explicit zero cumulative fill and the originally shown keeper's terms still in effect. An uncertain action stays halted with a recheck that sends no cancellations.


## A02 decision-only operations

A duplicate-stop alert can close as `condition-cleared-no-working-sells` when completed same-session order and position reads show an omitted holding and no nonterminal sell order for the symbol. Missing protection is checked separately. A later completed clean scan can lift the reconciler quarantine.

### Client-0 binding

The current IBKR Campus TWS API documentation confirms that client 0 can bind currently open manual TWS orders with `reqOpenOrders`. IBKR reports each bound permanent ID and assigned API ID. The call affects the current unbound manual scope, and binding a working exchange order causes cancellation and resubmission with possible loss of queue priority. QAT cannot undo that effect. The app shows the account-wide scope and these effects, requires an affirmative decision, checks the scope again, and verifies the resulting mappings. IBKR provides no atomic per-order binding call, so the confirmation also shows the race with a newly arrived order. A mismatch stays halted. Binding itself sends no cancellation. The normal selected-cancellation confirmation applies afterwards. [IBKR Campus tutorial](https://www.interactivebrokers.com/campus/?p=234566) · [Current API open-order and binding documentation](https://www.interactivebrokers.com/docs/tws-api/doc/order-management/open-orders) · [IBKR exchange-side effect](https://www.interactivebrokers.com/docs/tws-api/doc/orders/modify-order)

IBKR documents TWS-created manual orders. Published documentation does not establish that IBKR Mobile, Client Portal, or IBKR Desktop origin orders can be bound by TWS client 0. QAT does not infer that capability from account-wide visibility. An unidentifiable candidate or unsupported route is refused with the source shown. The Web API documents a separate authenticated individual-order endpoint, which does not establish TWS binding rights. QAT does not use global cancellation. [IBKR Web API trading](https://www.interactivebrokers.com/campus/ibkr-api-page/web-api-trading/)

### Closed recovery and paper evidence

QAT anchors new exit recovery plans to the broker account, contract, and capture time. The closed-position review verifies the order book in the same session and reconciles executions across the entire plan window. It uses a completed Gateway request for the Sydney execution day and dated Activity Flex evidence for every earlier day. It checks execution ID, account, contract, side, quantity and UTC time for Gateway fills without a permanent order ID, on collection and again just before clearance. A gap, missing corroboration or conflicting data leaves the plan open. The Flex client rejects DTDs before using XML as recovery evidence. [Closed exit recovery](../docs/reviews/a02-flat-position-operator-path.md)

Request A succeeded on its approved retry. B and C are separately named scripted paper workflows that perform the API steps after DS decisions. Neither has been approved or run. [Request A review](../docs/reviews/a02-request-a-0e8ab69.md) · [Paper evidence runbook](../docs/reviews/a02-paper-gateway-evidence-plan.md)


### Legacy exit recovery and paper fixture cleanup

New broker exit plans attach the account, qualified contract and capture time even when the position row disappears between reads. A capture error rejects the exit and runs protection recovery. Legacy reviews qualify the symbol, use the configured account, and display the exact surviving timestamp source and weaker attribution. QAT uses TWS executions first and reads the OS-keyring Flex configuration when it needs dated historical coverage or independent corroboration. The Flex settings test is read-only. [Closed exit recovery](../docs/reviews/a02-flat-position-operator-path.md)

The revised paper fixture cancels unconfirmed orders only through the owning client and records the terminal evidence and final book. Request C automatically cancels a verified working keeper only if the completed holding is explicitly zero or its remaining sell quantity exceeds the verified long holding. Remaining quantity must agree with filled quantity. QAT compares the approved and observed stop prices after applying the existing ASX sell tick rule to both. A missing or changed keeper is left in place and flagged as possible missing protection. A fresh wire callback must confirm the keeper is parentless, has no OCA linkage and is a DAY order. An omitted position does not authorize cancellation. Any close using live order IDs requires a fresh DS decision. If QAT cannot verify working keeper coverage or terminal evidence, the close cannot send a sale. Request B's separate approval remains fixed to its exact clean checkout. [Paper evidence runbook](../docs/reviews/a02-paper-gateway-evidence-plan.md)

### Request C working-state recheck and close-only recovery

For selected cancellations, QAT treats `PreSubmitted` and `Submitted` as the
same working state from operator preview through the broker send checks. The
order identity, account, contract, owner, size, order terms, linkage and fill
evidence must still match. For the standalone paper keeper, an empty OCA group
establishes that the order has no OCA linkage even if the Gateway reports a
populated OCA type. Fresh wire status, quantity, price, TIF and parent checks
still apply.

The close-only paper request uses a separate named DS approval. It checks the
existing 20-share BHP long and sole keeper against an account-wide read, requires
completed cancellation evidence with zero fills, and rechecks the holding and
order book before one market sale. If the account-wide final book omits BHP, the
completed sale must independently prove the 20 shares closed. The mode records
the last verified holding on failure. [Paper evidence runbook](../docs/reviews/a02-paper-gateway-evidence-plan.md#close-only-approval-for-the-existing-request-c-holding)

## A02 dependency compatibility bounds

- `ib_async==2.1.0` matches the SDK used for the A02 paper evidence. Version
  2.2.0 removed `Wrapper._futures`, `_results`, `tickers`, and `startReq`.
  The A02 paper script and tests use those private interfaces. QAT's open-orders
  gate and resting-orders logic were reasoned from 2.1.0 behavior. The earlier
  2.x range admitted 2.2.0 and caused eight test failures (CE-077). Version 3.1.0
  also moved `LimitOrder` out of `ib_async.order`, where QAT's translator imports
  it. [Upstream changelog](https://ib-api-reloaded.github.io/ib_async/changelog.html)
- `pandas-stubs>=2.2,<3.1.2.261202` excludes the first failing published stub
  release. With 3.1.2.261202, mypy infers `Any` for `pd.Timestamp(ts)` in
  `bars.py` and reports `no-any-return` in `as_utc`. Stubs 3.1.0.261029
  preserve the `Timestamp` and `datetime` types with the same pandas and
  mypy versions. Changing mypy to 2.3.0 or pandas to 3.0.5 alone leaves
  the error.

Review after A02 release: weekly newer-versions CI check, ib_async 2.2/3 evaluation, and reducing reliance on ib_async private internals.


### A02 settings-only start

The **QAT Settings** desktop shortcut uses the application lock and a restricted window. The flag is handled before importing the trading runtime, main window or broker. Saves require a confirmation and affect one store at a time. The token, Activity query ID and reporting timezone go into the OS keyring. Recommend goes into the normal settings file, and the dialog reloads the effective setting with process-environment precedence. Only a click on the Flex test can request a report, through the fixed IBKR reporting service. [Operator checklist](../docs/reviews/a02-flex-portal-setup.md#qat-settings-only-start)

Use **Save IBKR account** to set the paper account from the settings-only window. QAT normalises surrounding spaces and case, then requires a DU account of 5 to 12 ASCII letters or digits. The confirmation shows the old account, the new account and the settings file. QAT reloads the effective account after writing, reports any override and uses the effective value on the next explicit Flex test. The account save is local. Changing the effective account clears the previous Flex status, and an in-flight result for another account is discarded.

## Legacy swing retirement and generic time-stop backstop

Decision A09/A34/A35 (17 December 2026, Checkpoint B D2). The original
EMA20/EMA50 pullback-and-reclaim strategy retains the key `swing` for research
and historical records. The live engine skips it when it is configured, and
no direct deployment or autonomous approval can activate it. The Workbench
offers the strategy for backtests and walk-forward analysis. Its display name
is **Legacy swing (research only)**. Reports retain historical evidence under
the original key and promotion uses only trades belonging to the strategy
being assessed. The generic replay constructs its own simulated broker,
explicitly granting only that replay gate permission to evaluate legacy
orders under the simulated execution rules.

The generic time stop is a **backstop** for entries other than those explicitly
attributed to `authoritative_swing`. It counts elapsed trading days using the
existing bridge calculation. When the count reaches the configured threshold
(default 30) it asks the broker for the position and proposes the existing
time-stop exit if shares remain. Unknown attribution and the historical
`swing` key still fall under the backstop. The authoritative methodology uses
its own ten-completed-session lifecycle. Applying the generic stop to these
entries would duplicate the methodology's exit timing, which DS chose to
resolve using the recorded attribution only.

Approving an authoritative recommendation card does not itself attribute a
manually placed TWS order to the bridge. An unmatched broker buy received by
OMS carries no strategy, so the resulting generic entry is subject to the
backstop unless separately attributed. Existing records and attribution are
preserved. See [the build review](../docs/reviews/swing-retire-option2-build.md)
for the evidence and limits of manual-fill absorption.
