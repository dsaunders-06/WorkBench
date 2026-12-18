# Phase 5 item 1 — simplification re-baseline at c4083fe

18 December 2026. Reviewed commit **c4083fee50770542ef2ac07b6d6c57210112b12b**, in the clean local worktree on **codex/phase5-rebaseline**. This is a repository-only review. No application, project script, test, environment, broker connection or live record was used. No source change or removal is proposed as code.

## Basis, scope and evidence limits

The earlier verdicts are from `docs/audit/2026-09-design-recovery/20-simplification-candidates.md:25` (R20, measured 15 September), with its purpose and caveats at :78. Phase 4's current context is `docs/reviews/phase4-cancel-paths-c0dcbc9.md:1`, `phase4-booking-compensators-c8b1dce.md:1`, `phase4-code-437ae76.md:1` and `phase4-p408-rejected-status-1f36631.md:1` in that directory. They were read before this review. Their older source line numbers are not assumed to be current; references below are at c4083fe.

A read-only Git comparison found no differences in src/ or tests/ between 589cd4defbbd4f6ef0d682593e1d9c8fcba970be and c4083fe. The supplied CI record for that code is [run 50232291024](https://github.com/dsaunders-06/WorkBench/actions/runs/50232291024): 5,139 passed, 24 skipped. This review did not rerun tests or query that run. The local full-suite record is also in `docs/reviews/phase4-code-437ae76.md:79`.

The 24 supplied skips are not proof of coverage: 23 are declared undocumented settings in `tests/test_manual_documents_every_setting.py:33`, skipped at :113; one is the declared unread ClosedTrade.is_win property in `tests/domain/test_computed_values_have_readers.py:63`, skipped at :132. Relevant setting exceptions are database_url (:54), storage_backend (:76), equity_poll_seconds (:56), fred_series (:58), bar_interval_seconds (:40), regime_features (:42), and the IB connection/pricing settings (:60). In particular, the IB exception explanations still describe an unimplemented seam: they are stale explanations, not evidence that today's adapter is unused. No individual CI node outcome was established. Tests cited below are static pins; apart from the named setting/property exceptions they are outside that supplied skip set.

Searches covered tracked Python and PowerShell in src/, scripts/ and tests/, following definitions, imports, registrations, event subscriptions, direct calls and persistent-file readers. Appendix A records reference inventories for the larger graphs, including test fixtures and comments so a textual mention is not silently promoted to a production caller. No external plugin, private operator workflow or live use can be excluded by a static search.

For compact references: **OMS** is `src/qat/domain/oms/oms.py`; **IB** is `src/qat/data/broker/ib_adapter.py`; **runtime** is `src/qat/presentation/runtime.py`; **app** is `src/qat/app.py`; **bridge** is `src/qat/domain/oms/signal_bridge.py`; **ledger** is `src/qat/domain/performance/trades.py`; **events** is `src/qat/domain/events.py`; **CA** is `src/qat/domain/corporate_actions/monitor.py`; **governor** is `src/qat/domain/risk_engine/governor.py`; **regime engine** is `src/qat/domain/regime_engine/engine.py`. Each file:line below names repository text, not a live observation.

## Before values

| Check in C:\QAT\development | Observed | Expected |
|---|---|---|
| HEAD | c4083fee50770542ef2ac07b6d6c57210112b12b | Same |
| Porcelain status | Only the four untracked entries listed below | Same four entries |
| Origin work/qat-restart-20261211 | 589cd4defbbd4f6ef0d682593e1d9c8fcba970be | Same |

The entries were `?? .claude/`, `?? docs/ds-offline-review-2026-12-12/`, `?? docs/qat-offline-acceptance-matrix-2026-12-11.md`, and `?? docs/qat-watchdog-integration-review-2026-12-12.md`. Only their Git status names were observed; their contents were not read or used.

## Summary

“Candidate” means a subject for a separately approved change list, not approval to delete it. “No production caller” distinguishes app wiring from tests and deliberately invoked scripts.

| Candidate | R20 / Phase 4 verdict | Today's verdict and reason | Callers today | Test pins | What removal or consolidation touches | Safety effect |
|---|---|---|---|---|---|---|
| C2 store + two settings | REMOVE after authorisation | **STILL A CANDIDATE** — no app/script import; Parquet has tests | Store's internal calls only; two test modules | test_parquet_store.py:13,22; test_config.py:13; two manual skips | Four files, config, tests/allowlist, architecture/history; possible dependencies separately | No located trading persistence depends on this store |
| C10 FeatureEngine/Event | REMOVE after authorisation | **STILL A CANDIDATE** — event has no production subscriber, but engine is live | runtime:799,886,940; tests | test_feature_engine.py:15,43,68,88 | Runtime registration and WarmStart's third buffer, event, tests, prose | Remove only this unused output; preserve bridge/strategy bars |
| C34 version history | REMOVE comments after authorisation | **STILL A CANDIDATE** — comments differ from used build APIs | App, settings, build/deploy and manifest use APIs/constant, not history | test_version.py:17–83 | Comments and history cross-references, not MILESTONE/build stamp/APIs | Build provenance must remain |
| Rejection quantity fields | C22 / Phase 4 deferred | **CHANGED** — producer remains; no field reader remains | IB:2667–2668; OMS reads event identity/reason, not quantities | fill_authority:94; rejected-booking:49,69 | Event contract, publisher, constructors and stale docs | Keep rejection/status/identity handling and executions |
| M70/M71 correction graph | C22 / Phase 4 deferred | **CHANGED** — producer helper has no production caller; subscribers remain | OMS helper; bridge and ledger subscriptions; direct/injected tests | ib_order_identity:316,351; ledger corrections | Helper, events, handlers, private stamp state, tests; ledger amendment contract | Real execution accounting and other price recovery must remain |
| M160 remainder helper | C25 KEEP; Phase 4 deferred helper | **CHANGED** — no production call; reconciliation now uses executions/raw differences | Five direct test calls only | reconciliation_in_flight:81–148; active reconciliation :169–214 | Private helper and helper-only tests/prose | Do not remove active in-flight scan explanations or raw reconciliation |
| B OMS.cancel_order | Phase 4 deferred | **STILL A CANDIDATE** — no app caller, but a broker-facing public method | Tests; delegates to broker if transmitted | halt_policy_pins:192; OMS tests | Public API, tests and adapter boundary | No own halt guard; runtime IB guard matters |
| G quantity amend | Phase 4 deferred | **CHANGED** — public path unused in app and IB quantity-only call does not send | CA.reconcile_observed → helper → modify_order; mock tests | observed_share_delivery:125,163 | Public path, adapter quantity contract, tests/docs | Cannot claim delivered shares gained broker protection |
| C14 loss rails | CONSOLIDATE | **STILL A CANDIDATE** — -4% buy pause and -3% kill rail differ in scope/cadence | Gate/executor/account presentation; equity monitor | autonomy_gate:205,228; equity monitor:65 | Two settings, manual/UI, persistent equity/halt state, tests | Preserve reset interval and all-order halt semantics |
| C27 repairs | CONSOLIDATE | **CHANGED** — old incident tools coexist with newer evidence-bound repair | Explicit scripts and their tests; no runtime import | fill_basis_repair; historical_correction; repair_flat_book | Six scripts, two modules, evidence/provenance formats, historical docs | Avoid replaying historical assumptions on new defects |
| C28 cancel paths A–L | CONSOLIDATE | **CHANGED** — guards added; twelve distinct authority/transaction paths | Exit, reconciliation, selected recovery, CA; explicit script APIs | Phase 4 code and halt-policy tests | Multiple broker/OMS APIs, config, recovery journals, UI/manual, tests | Preserve halt checks and separately approved recovery exceptions |
| C29 decision records/heading | CONSOLIDATE | **STILL A CANDIDATE** — different counting/identity semantics and false heading remain | Risk/OMS/executor, reports/UI/replay/recovery/scripts | audit:16; journal:20; scorecard/reports:294 | Two CSV schemas/readers, dedupe/join semantics, reports/manual/tests | Preserve explanation and recovery evidence; do not infer missing sign-off from row counts |
| C33 prose | CONSOLIDATE | **STILL A CANDIDATE** — ten concrete misleading claims below | Text readers, tests and operators; executable paths separately traced | Current execution/halt pins, not prose correctness | Only individually verified prose; keep correct rationale/history available | False claims can mislead operational decisions |
| C1 data.validation | INVESTIGATE | **STILL A CANDIDATE** — test-only helpers; similarly named swing modules are different | test_validation only | test_validation:30–126 | Helpers/tests and documented validation intent | Deletion cannot settle the paper's missing pipeline requirement |
| C4 preflight | INVESTIGATE | **STILL A CANDIDATE** — manually invoked script, no automatic task/deploy/app call | scripts/preflight.py:34,62; tests | test_preflight and M125/settings tests | CLI, checks, docs/manual intent and tests | Removing loses explicit diagnostic checks; wiring at launch would add behavior |
| C6 IB hours parser | INVESTIGATE, unwired | **NO LONGER A CANDIDATE** on “unused parser” grounds — preflight reads it | preflight:582–583; parser tests | test_ib_hours:39–120; preflight:448–629 | Diagnostic session comparisons and tests | Still not the app's live session clock |
| C9b stop_all | INVESTIGATE | **STILL A CANDIDATE** — only tests call it; app lacks ordered teardown | Three test modules; no app/script call | orchestrator_lifecycle:43,69 | App shutdown, lifecycle/error handling, task draining and tests | Missing teardown is not a reason to delete lifecycle safety |
| C9c audit_closed_trades | INVESTIGATE, no app caller | **NO LONGER A CANDIDATE** as an unused checker — conditional startup migration uses it | Ledger migration; two repair modules/scripts; tests | trade_ledger:91,196; ledger-file-agreement:52–140 | Migration rollback/audit, repair gates, tests; no schema change required by retaining it | Not an audit on every ordinary startup |
| C11 DGS3MO/DGS10 | INVESTIGATE | **STILL A CANDIDATE** — not HMM inputs; generic macro context still reads them | Feed/WarmStart/replay; RegimeMonitor → AI macro context | macro_fred:32,57; macro cache/replay | Fetch set, UI/AI context, cache/replay and docs/tests | Removing changes advice/context, not just network traffic |
| C12 refit schedule | INVESTIGATE, never ran in measured runs | **CHANGED** — executable 20-new-bar path exists; actual occurrence unestablished here | Runtime and replay regime engines | regime_engine:40,431,458,575; no exact twentieth-boundary pin found | Fitting, scaling, settings/replay and tests | Changing fit cadence changes distributions and entry sizing |
| C18 + C31 size/launch label | INVESTIGATE | **STILL A CANDIDATE** — downstream trims and zero-initialised launch references remain | Risk → OMS → gate/sign-off; regime → strategies/UI/ledger | per_order_cap/spendable, regime mass/fusion/seed tests | Sizing/eligibility owners, settings/manual, CSV quantities and tests | Cash cap can mask size effects, not prove launch label harmless |
| C30 governor bases | INVESTIGATE | **STILL A CANDIDATE** — marked risk versus entry-based concentration remains | RiskEngine, delever, operational cards, displays | risk_at_stop_current_prices; portfolio_governor | Three concentration calculations plus risk snapshots, tests/docs | A common basis would change headroom; intention not established |

## C2 — store and storage settings

The four files are `src/qat/data/store/__init__.py` (empty; no line to cite), `db.py:11` (engine factory), `models.py:16` (Bar, Tick and MacroSeries at :29, :37), and `parquet.py:15` (feature/artifact path and read/write helpers). The factory reads storage_backend and database_url at db.py:12–13; the settings are `src/qat/config.py:217–218`. create_db_and_tables at db.py:16 is not called outside its definition. Model classes have no located importer. Parquet helper calls are internal to that module apart from `tests/data/test_parquet_store.py:5`, whose round trips call them at :16–17 and :25–26. `tests/data/test_config.py:13` pins the storage default. These are all located external executable references; neither runtime nor app imports the store.

Removing the unused store would not remove the ledger's CSV or OMS/bridge JSON stores. It would touch those four files, the two settings, the default test, Parquet tests, and the two manual-coverage exceptions (`tests/test_manual_documents_every_setting.py:54,76,121`). The manual does not document these two settings; that absence is explicitly excused. Architecture/history descriptions of persistence should be reconciled, not rewritten as though the store ever held production trading records. SQLModel and PyArrow are dependencies (`pyproject.toml:12,16`); dependency pruning is a separate caller inventory, not implied authorisation to remove either package. No existing store files were inspected: whether any external workflow retains SQLite/Parquet data is not established from the repository.

**STILL A CANDIDATE** — no located app or script consumer; test dependencies and the setting contract must be retired together after approval.

## C10 — FeatureEngine and FeatureEvent

`src/qat/data/feature_engine.py:20` constructs its own bar aggregator (:38), subscribes to MarketDataEvent (:43), computes and publishes FeatureEvent (:49–52), and unsubscribes at :45. The event is defined at events:36. No production subscriber to FeatureEvent was located. Its only event subscribers are `tests/data/test_feature_engine.py:22,75`; engine construction there is at :23,47,76,90. The four tests at :15,43,68,88 pin publication, OHLC behavior, unsubscribe and history caps.

This is nevertheless a running engine: runtime:37 imports it, :799–803 builds it, :940 registers it through :958, and app:114 starts that graph. WarmStart really receives FeatureEngine.bars as the **third** aggregator (runtime:886); `src/qat/domain/warm_start.py:51,91–92` seeds every supplied buffer. That is a write into the feature engine's buffer, not a downstream consumer of FeatureEvent. Generic seeding tests are `tests/domain/test_warm_start.py:75,95,109,134,144,155`; the runtime-wide seed/lifecycle test is `tests/safety/test_unattended_end_to_end.py:109,136`.

The dashboard does not read this third buffer. `src/qat/presentation/dashboard.py:617–640` reads signal_bridge.bars.frame_if_present; :626 mentions FeatureEngine only while explaining the seeding. StrategyEngine independently consumes MarketDataEvent and builds its own context (`src/qat/domain/strategies/engine.py:170,364–392`). Feature calculations also serve the regime matrix, so deleting the shared `src/qat/data/features.py` would be a different, harmful proposal.

Removal must detach the engine and its WarmStart argument, remove the unused event and tests, and correct runtime's serial-pipeline description and dashboard/features docstrings. No dedicated setting or persisted event schema was located. WarmStart's real-history requirements and the bridge/strategy bars remain safety-relevant. **STILL A CANDIDATE** — unused output, with live construction and seed wiring that must be explicitly included in its change list.

## C34 — version history, not build identity

`src/qat/version.py` has 2,166 lines; MILESTONE is at :2066, BuildInfo at :2072, Git helpers at :2086–2112, build_info at :2123 and stamp_module_source at :2154. Most preceding lines are milestone-history comments. No executable reader of those history comments was located.

The executable consumers are app:58,76 and `src/qat/presentation/settings.py:50,463`; `src/qat/domain/backtester/manifest.py:68` imports the Git helper. Build tasks use the milestone and stamp generator (`tasks.py:123,164,182`). Scripts parse the **MILESTONE assignment**, not comments: `scripts/deploy.ps1:76`, `scripts/handoff_state.py:231–232,264–270`. Tests import/check the API at `tests/test_version.py:14,17,26,44,58,73,83`; settings' build display is tested at `tests/presentation/test_settings_screen.py:110,125`.

Only history-comment removal remains the candidate. Preserve the constant, generated stamp contract, source/frozen fallback behavior, manifest helper, displayed identity and tests. Moving useful history to tracked records or relying on Git is a documentation decision; line-number references into the old history need adjusting. There is no trading-data-format change. **STILL A CANDIDATE** — comments can be separated from the used provenance API.

## Deferred: OrderRejectedEvent quantities

The event contract remains at events:250–284. IB:2663–2668 publishes ordered and reported executed quantities. Its only production event handler, OMS:2589–2599, uses order identity and reason, marks an order rejected unless already filled, and persists terminal identity through :2601. It reads neither booked_quantity nor executed_quantity. No source or script read of either field was found.

External test constructors are `tests/domain/oms/test_a_rejected_order_gives_its_booking_back.py:49–50,69–70`, `tests/safety/test_fill_authority.py:94–95`, and `tests/safety/test_durable_order_identity.py:221–222`. They exercise retained executions/rejection semantics; the old filename is not evidence that reversal still happens.

Deleting the two fields would require a coordinated event, publisher, constructor-test and prose change. It does not authorise removal of OrderRejectedEvent, the error classifier, rejection/status persistence, or execution accounting. No durable CSV/JSON column uses these field names in the located graph. The event's current prose and IB's reversal commentary are stale (C33). **CHANGED** — execution authority removed the former reader; the remaining contract is published but unread.

## Deferred: M70/M71 price-correction graph

OMS:3997 has **no production or script caller**. Its only direct external calls are `tests/data/broker/test_ib_order_identity.py:316,351`. It can publish EntryPriceCorrectedEvent (events:136; OMS:4064) or ExitPriceCorrectedEvent (events:164; OMS:4083).

Subscriptions still run: bridge:456 subscribes entry correction, :1271 unsubscribes, and :1433 handles it; ledger:866–867 subscribes both, :874–875 unsubscribes, :879 and :912 handle them, with closed-row amendment at :971. Runtime constructs ledger:591 and bridge:598 and registers them at :937,950. These handlers are reachable from an injected event but no located production call initiates this legacy producer graph.

Tests import/inject the events in `tests/domain/oms/test_entry_price_source.py:19,116`, `tests/domain/performance/test_ledger_charges.py:21,98,112`, `tests/domain/performance/test_trade_ledger.py:21,774,800,832,841,912,942,1015,1060`, and `tests/safety/test_live_entry_price_correction.py:17,118,380,387`. The last suite also tests real execution-price behavior: it must not be discarded wholesale because its legacy event setup is removable. Test-only subscriptions are ib_order_identity:299,337. Simulated-broker copy isolation remains independently relevant; its references to this helper (`src/qat/data/broker/simulated_broker.py:279,319`; tests/data/broker/test_simulated_broker.py:188,271,297) do not call it.

The helper alone writes/deletes _own_partial_fill_stamps (OMS:4030–4032), initialized at :320 and read by the fill-query floor at :3475. Any removal list needs this private dead state/branch, the two events, subscriptions, handlers, amendment-only helper/tests and stale comments. Those consumers can rewrite entry JSON and closed-trade CSV contents; schema columns themselves need not change. Real receipt absorption (OMS:3733), execution accounting (:2235), startup entry-price reconciliation (bridge:478), and historical correction (C27) are separate and remain.

**CHANGED** — a dormant producer now leaves a subscribed legacy correction graph; its entire dependency bundle must be reviewed, not just one method.

## Deferred: M160 in-flight buy remainders

OMS:4141–4182 defines the helper and reads open orders to return working-buy remainders. No production or script caller exists. Direct tests are `tests/domain/oms/test_reconciliation_in_flight.py:84,106,120,129,148`, in tests beginning :81,88,110,124,133.

Current reconciliation absorbs actual executions and compares raw quantities (OMS:4323–4367); it does not invoke this helper to subtract an acceptance-time booking. The tests at :169,183,195,214 in the same file exercise that active reconciliation and must remain. The **different**, still-used resting-scan explanation is explain_entries_in_flight (OMS:72,4558–4560). Its presence is not a caller of the M160 helper.

Removing the private helper/helper-only tests has no located setting, manual control or persisted-format effect. Preserve active reconciliation and its strict response to unexplained quantity differences. **CHANGED** — R20's blanket “in-flight tolerance KEEP” does not establish a use for this now-disconnected helper.

## Deferred: path B, public OMS.cancel_order

OMS:2468–2478 calls broker.cancel_order for transmitted orders, otherwise cancels locally. No production UI, engine or script call to **OMS.cancel_order** was located. Calls to **adapter/broker.cancel_order** in scripts are other paths, not calls to this OMS method.

Its complete located test call sites are `tests/domain/oms/test_oms.py:204,214,278`, `tests/safety/test_no_order_without_signoff.py:102`, `tests/domain/oms/test_an_autonomous_exit_cancels_its_legs.py:379`, and the Instruction 1 pin at `tests/safety/test_phase4_halt_policy_pins.py:207` (test begins :192). That pin demonstrates delegation while halted with its test broker; it does not demonstrate an exemption in the shipped IB adapter.

The public method has no own kill-switch check. Phase 4 added IB's last-moment generic-cancel guard (IB:2268–2326), wired to current kill-switch state at runtime:567. `tests/safety/test_phase4_code_changes.py:93,111,133,164` pins late halt, survivor retry, unguarded-adapter compatibility and runtime wiring. Thus a runtime-wired IB cancellation is not equivalent to the fake-broker pin; a non-runtime adapter without that guard preserves its older behavior.

Removal touches the public OMS surface and callers/tests, not generic IB cancellation used by exit/orphan paths. Retention needs an explicit public-API halt policy, not inference from apparent redundancy. Identity/recovery files written by other paths must remain. **STILL A CANDIDATE** — no production caller, but broker-facing semantics exclude it from an unqualified dead-text cleanup.

## Deferred: path G, observed corporate-action quantity extension

CA:223–282 exposes reconcile_observed, which explains an observed position-ratio change, records the anomaly/basis information and calls _cover_whole_holding at :279. That helper at :292–334 calls broker.modify_order with quantity at :317 in act mode. Runtime builds/registers the monitor (runtime:622,949), whose ordinary start/refresh is CA:146,167; neither that path nor any other source/script caller invokes reconcile_observed.

All direct callers are `tests/domain/corporate_actions/test_observed_share_delivery.py:105,118,130,143,155,170,182,194`. The quantity promise is tested with a mock at :125 and the shadow refusal at :163. These are not wire-quantity tests.

IB.modify_order at :1834 checks writable/synchronization, writes supplied attributes into the local Order (:1849–1850), and sends only touched price legs (:1869–1885). A quantity-only call never sets the IB leg's totalQuantity and never enters that send loop. CA:327–331 can consequently log “extended” without a wire quantity amendment. No claim about actual broker protection follows from that log. Phase 4's halt check at CA:446–455 guards the separate **price** path F; it does not add a quantity-path halt policy.

A future decision must distinguish retiring an unused public path from implementing a real broker amend. The latter needs separate approval and broker-facing tests, quantity/ownership/OCA evidence and halt policy; this review implements neither. The current path also records anomaly/basis state, so deleting it is more than a label change. **CHANGED** — no app caller and a mock-only extension promise; completion or retirement remains a separate safety decision.

## C14 — day-loss buy pause and kill-switch

The pause is `src/qat/config.py:149`, default -4%; `src/qat/domain/autonomy/gate.py:274–278` refuses a new autonomous buy at or below it. The half-size threshold at config:150 is -2% and is not the same control. The daily-loss kill setting is config:260, default +3% loss; `src/qat/domain/autonomy/equity_monitor.py:134–150` invokes KillSwitch.check_daily_loss and publishes a newly tripped event. The kill check is `src/qat/domain/risk_engine/kill_switch.py:488`. Runtime constructs both monitor and gate (:660,700) and starts the monitor (:934).

The monitor saves its trading-day equity basis (equity_monitor:115–117,155,204), on configured polling cadence; the executor obtains fresh account equity and asks for day P&L before each gate evaluation (`src/qat/domain/autonomy/executor.py:161–171`). The gate's kill-switch refusal also blocks sells; its -4% pause is buy-only, with protective-sell handling earlier in that gate. Account/verdict presentation reuses these quantities (`src/qat/presentation/advisory_account.py:158,340–360`, symbol_verdict.py:245; balances_panel.py:441). BookRiskMonitor is a separate live daily-risk reader, not a reason to remove either rail.

All constructors/readers and test modules are inventoried in Appendix A. Direct pins are `tests/safety/test_autonomy_gate.py:111,119,205,211,228`, `tests/safety/test_equity_monitor_lives_the_rails.py:65,94,126,134,145`, `tests/test_m111_trading_day.py:41,80`, and `tests/domain/risk_engine/test_kill_switch_visibility.py:46,75`. The polling setting's manual test is skipped; the thresholds are not excused. The daily-loss settings UI reads it at `src/qat/presentation/settings.py:536,848`; manual descriptions include `scripts/manual_body.py:2181,2227,3261`.

Consolidation changes settings, UI/manual promises, poll/reset behavior, persistent equity and kill-switch state and tests. The pause can matter after an operator reset and before the next loss poll, or with changed thresholds. The repository does not establish that it is unreachable for the current account. **STILL A CANDIDATE** — seek one coherent policy without deleting a live control because another usually acts first.

## C27 — repair tools: historical records versus reusable repair

None of the six scripts or either repair module is imported/started by runtime or app. Reading their text does not establish whether any private data still needs repair. R20's old count of seven is not treated as today's deletion list.

| Tool, current source | Located callers and tests | Historical scope / possible future use |
|---|---|---|
| `scripts/repair_entry_price_precision.py:54,64` | Its CLI :115; no src/other-script/test importer found | Repairs loss from four-decimal entry storage using the row's stored gross result; writes only entry value, backup :104. Historical cause; could only be reused if that specific derivation remains valid for a new proven rounding defect. Not a general price repair. |
| `scripts/repair_fill_basis.py:162` + `src/qat/domain/performance/fill_basis_repair.py:111,221,287,385` | Script imports module at :35; tests/domain/performance/test_fill_basis_repair.py:20,603–604,721 | Explicit once-before-M175 migration. prior_repair refuses backup/stamped-entry evidence or any M175-or-later launch (:111–145); script :180 explains the refusal. Historical record, not a tool to run again for an arbitrary commission defect. |
| `scripts/repair_flat_book.py:152,284,309` | CLI :325–326; tests/scripts/test_repair_flat_book.py:13,151,185,196,203 | Newer evidence-bound repair of named entry/recovery/in-flight/ledger/pending-leg stores (:29–35). Exact flat inventory/source hashes and separately approved plan required; backups/verification :284–305. A future flat-book defect could need this structure, with fresh evidence and approval. Not tied solely to the LOV or M175 incident. |
| `scripts/repair_impossible_closed_trades.py:6,54` | Its CLI; no importer/test found | Written for 24 August impossible chronology. Filters only demonstrably pre-entry closes, reports suspicious rows and backs up. Can express the same invariant for a future defect, but deleting historical rows is a new evidence/approval decision, not routine cleanup. |
| `scripts/repair_lov_partial_absorb.py:12,68,73` | Its CLI :174; scripts/handoff_state.py:109 is a historical text mention | Pins LOV order 1216552509, 3,217 filled, 374 absorbed, 2,843 missing. Updates ledger and absorption watermark together (:159–168). One incident; cannot safely generalise its constants or incomplete commission fields. |
| `scripts/apply_historical_correction.py:22,39` + `src/qat/domain/performance/historical_correction.py:148,252` | Script imports module :14; tests/domain/performance/test_historical_correction.py:15–16,206,239,273 | CLI pins one approved proposal SHA. Module validates exact source/statement/proposal/row and broker arithmetic (:158–208), writes backup/journal and audits (:252–338). The correction ID still names TNE/3 September (:210). Its safety structure could support a newly approved correction, but today's CLI and naming are historical, not an unrestricted generic repair API. |

Module functions are used internally or by the listed script/tests only. The fill-basis suite exercises evidence, partial allocation, prior-repair refusal, staged audit and failure cleanup; historical-correction pins begin at :103,126,135,142,149,173,182,203,236,301,311,360,381; flat-book tests pin exact record scope, nonflat refusal, source hashes and broker-P&L agreement at the lines above. No direct regression suite was found for the precision, impossible-trade or LOV CLIs. That is a limit, not permission to run them.

Consolidation would touch scripts, both modules, tests, tracked incident/deploy/repair records, application-lock requirements, backups, JSON source hashes, correction journal provenance and CSV semantics. Manual data/export descriptions also depend on retained file names. Current eligibility and safe replay of any old tool are **not established from the repository**. **CHANGED** — classify historical executables separately from reusable, evidence-bound repair mechanisms; preserve how prior repairs were made.

## C28 — cancellation/replacement after Phase 4

R20's “two implementations” is too small a model. The Phase 4 A–L map remains the basis, updated with the guards now present at c4083fe. The complete located direct cancel/amend/binding/renewal references in src/scripts/tests are in Appendix A. Protocol declarations, MockBroker and SimulatedBroker implement interfaces but do not send IB wire requests. No production reqGlobalCancel call was found; scripts with read-only denial methods are not global-cancel callers.

| Path | Current entry/call chain and runtime use | Current safety distinction / pins |
|---|---|---|
| A exit release | Dashboard close → PositionCloser, Blotter sign-off or executor → OMS.sign_off (:1649) → _release_protective_legs (:713) → generic IB cancellation | Target before stop, durable captured recovery, current holding/session, repeated halt checks and last-moment IB guard. Pins: tests/domain/oms/test_an_autonomous_exit_cancels_its_legs.py:322,368,390; tests/safety/test_exit_recovery.py:647,859; Phase4 code :93,111,141. |
| B public cancel | OMS:2468; no app caller; test calls listed in its section | No OMS halt guard; runtime IB guard applies only when wired. Halt pin :192 is the separate fake-broker case. |
| C orphan sweep | Reconciliation monitor → OMS.check_resting_orders (:4497) → broker.cancel_order (:4688) | Explicit cancel-orphans setting, fresh flat reads, client ownership constraints and now halt refusal (:4680). tests/safety/test_phase4_code_changes.py:25 preserves detection while refusing cancellation. |
| D selected protection cancel | Risk Console → OMS.resolve_duplicate_stop (:4476) → duplicate_stop_resolution.py:676,745,768 → IB.cancel_selected_orders (:2107) | Named selection/confirmation, scope/ownership/session and durable authorisation. Explicit recovery may pass a halt/hold; generic-cancel guard does not silently prohibit it. halt_policy_pins:171; duplicate-stop-resolution suite. |
| E manual binding | Risk Console → OMS.preview/confirm_manual_stop_binding (:4460,4466) → resolver :623 → IB scoped client-0 binding (:1934 onward) | Binding can cancel/resubmit exchange-side; separately confirmed whole scope, readback and authority. Explicit client-0 exception survives validation by a scoped settings copy. halt_policy_pins:45; test_ib_open_orders.py:431. |
| F CA price amend | Runtime monitor start/refresh → CA._place (:440) → IB.modify_order (:1834) | Act/shadow and price checks; now halt refusal at CA:446–455. tests/safety/test_phase4_code_changes.py:52 and corporate-actions/test_monitor.py:99,157,180,200. |
| G CA quantity amend | Public CA.reconcile_observed (:223) → :317; no app caller | No IB quantity wire update; mock-only promise and no new halt policy, as above. |
| H GTC renewal | IB's named plan/apply renewal APIs (:1541,1545), explicit paper-probe script; not a runtime timer | Exact plan/hash/operator/holding and durable intent, in-place stop amendment. Not an ordinary fresh stop proposal. halt_policy_pins:94; tests/data/broker/test_ib_gtc_renewal.py:59,78,111,123,137. |
| I captured restore | OMS exit failure/recovery/adoption → captured recovery (:1234,1318,1324) → internal restoration sign-off (:1734) | Exact captured protection and freshly verified remaining holding, durable stage and recovery ID; may restore through halt/hold. halt_policy_pins:122; exit_recovery tests :635,859,1052,1062. |
| J watchdog restore | OMS._recover_approved_leg_locked (:1356) → recovery sign-off; normal runtime does not enable watchdog restoration | Separate enable/approved role, identity/terms, absent leg/siblings and same holding. Do not enable it as “consolidation.” tests/safety/test_exit_recovery.py:276,392,523,1122. |
| K ordinary re-arm/new stop | Bridge protection sweep (:1166,1225) → OMS.submit_protective_stop (:3009) → pending proposal/sign-off → IB | Human/auto sign-off and ordinary halt refusal remain; not the captured-recovery exemption. halt_policy_pins:145; exit_recovery:1020,1052; test_ib_brackets.py:216. |
| L ordinary client-0 connect | Runtime BrokerConnection → IB connection/reconnection with settings client ID | config.py:230 now refuses nonpositive normal IDs. Explicit scoped binding is E, not a general bypass. Phase4 code :65,71,75 pins validator/exception. Actual exchange-side implicit binding is not established from repository tests. |

Current lower-level cancellation is at IB:2268–2326; every initial/group/retry send is checked by the injected guard. Runtime:567 supplies that guard, but a separately built adapter may omit it. Selected cancellation/binding and captured restore have deliberately different authority. CA quantity extension still is not a wire implementation. Settings include orphan cancellation, corporate-action mode, client ID, and watchdog enable boundaries; documents/manual and tests distinguish automatic action, human sign-off and explicit recovery. Exit recovery, durable order identity, GTC authorisation and duplicate-stop decision journals are persisted evidence, not duplicate utility code.

The historical Phase 4 review's script catalogue (`docs/reviews/phase4-cancel-paths-c0dcbc9.md:155` onward) must also be retained: explicitly armed paper probe/unwind scripts are separate broker clients, and read-only probes deny mutations. The current text inventory in Appendix A includes their current call sites; no script was executed.

**CHANGED** — consolidate only after preserving each path's approval, ownership, ordering, session, rollback and halt contract. A single generic “cancel” must not erase those distinctions.

## C29 — risk decisions, order journal and “blocked”

`src/qat/domain/risk_engine/audit.py:29,36,62,78` defines risk_decisions.csv, its schema, AuditLog and append-per-evaluation record path. `src/qat/domain/risk_engine/engine.py:26,114` constructs/uses it, including approved, resized and refused decisions. `src/qat/domain/decision_journal.py:34,36,85,94,115` defines decision_journal.csv, its different schema and per-symbol suppression of unchanged outcome/reason. OMS._record (:4777–4799) and `src/qat/domain/autonomy/executor.py:37` produce journal entries; runtime:571 constructs the shared journal and passes it into the execution graph (:577,682,729). ReplaySession independently builds the same record types for replay.

Actual production readers are Risk Console (risk_console.py:640,659,886), advisory account (:253), blotter (:232), PerformanceReporter (reporter.py:216,225), evaluation.refusals/approvals, replay manifest (:318), run comparison, session export (:33–34), and closed recovery's dated journal evidence (closed_recovery.py:157–166). Appendix A lists all script/test imports/readers and textual file-name dependencies. Export/backup/session-check/research tools and manual_body.py:1417,1422 name the files; their formats cannot be silently collapsed.

The misleading heading is **still present** in `src/qat/domain/performance/reports.py:239`. summarise_blocked_reasons (:363–399) omits only outcomes starting auto_signed; manual signed_off, pending and other reason-bearing outcomes can therefore be counted. Reporter:216 uses that function, not the risk CSV. Risk Console's separate sizing-refusal summary instead reads risk CSV approved flags (`src/qat/domain/evaluation/refusals.py:255–276`), so its number is not the report heading's number.

Pins include `tests/domain/risk_engine/test_audit.py:16,23,32,41`, `tests/domain/test_decision_journal.py:20,31,44`, `tests/domain/oms/test_signoff_rejection_is_journalled.py:32,71`, and `tests/domain/performance/test_scorecard_and_reports.py:294,320,343,376`. Existing tests pin filtering/deduplication/format; they do not turn every counted manual row into an autonomy refusal.

CE-029 (`docs/audit/2026-09-design-recovery/backfill/00-backfill-register.md:107`) records the false missing-sign-off conclusion. R7 #59 is `07-design-drift-map.md:144`; C29's older distinction is `15-accidental-complexity.md:120`. OMS:2533–2587 registers broker aliases and changes an order's ID; OMS:2187 records the transmitted result. A missing join on an original proposal ID does not establish a missing sign-off, and per-evaluation counts cannot be compared with the deduplicated per-symbol journal as if they were execution counts.

Consolidation must specify event grain, stable identity/aliases, outcomes, time/market scope, repeated decisions, historical CSV interpretation and all consumers. These are record semantics used for explanation and recovery, with no automatic retention migration authorised here. **STILL A CANDIDATE** — two different records and an untruthful report heading remain; neither file is simply redundant.

## C33 — ten misleading prose claims in Phase 4 paths

This is a bounded list, not a percentage measurement or a request to strip all rationale. The truths below come from current code and the Phase 4 execution/status review. No replacement code is supplied.

| # | Current text location / claim | What is true instead |
|---|---|---|
| 1 | IB:2572–2575 says “the order will not fill either way” for REJECT and HALT | The handler assigns rejected for both, but HALT is not terminal broker evidence. A later execution can exist and is accounted; see OMS:2235,3733 and the P4-08 review. |
| 2 | IB:2584–2589 describes reversing optimistic sign-off booking using both quantities | OMS:2589 reads neither quantity and does not reverse executions. Current fills are authoritative. |
| 3 | events:251–281 describes OrderRejectedEvent as proof of no future fill, ordered-size booking and signed reversal | It is a status/reason notification in the current consumer. The quantities are published but unread; a rejection label does not erase confirmed executions. |
| 4 | OMS:4000–4018 says _announce_fill publishes at transmission and quantity was counted at sign-off | Legacy narrative; the correction helper has no production caller, and execution accounting is at OMS:2235–2246. |
| 5 | OMS:4144–4163 describes the sign-off-ahead position and a live no-evidence/no-tolerance rail | The helper is disconnected; current reconciliation compares actual execution quantities. Keep the actual raw reconciliation and separate scan explanation. |
| 6 | runtime:2 describes FeatureEngine → StrategyEngine as a serial pipeline | Both consume MarketDataEvent independently; nothing production-subscribes to FeatureEvent (C10). |
| 7 | runtime:215–218 and :924–927 imply broker-last teardown follows from registration order | That order holds only if stop_all is called. App:112–122 does not call it. |
| 8 | CA:327–331 reports that the stop was extended to the delivered count | Quantity-only IB.modify_order mutates the local model but sends no quantity amendment (IB:1849,1869–1885). |
| 9 | IB.recent_fills docstring at :1008–1015 describes executions the app did not transmit and ties their delivery to the legacy price helper | Current receipt absorption also handles the app's own orders; _correct_announced_price is not called by the production receipt path. The method is not foreign-fills-only. |
| 10 | OMS:3955–3978 presents own-order completion while saying IB never writes filled and treating rejection/cancellation as a final outcome | The implementation only changes transmitted orders (:3983). A real late execution can be booked while the object remains rejected; the blanket completion/status narrative hides that limit. Placement translation can also already map a Filled status; it is not a universal “IB never filled” guarantee. |

Static evidence is strengthened by actual-execution tests (`tests/safety/test_fill_authority.py:1`, `tests/safety/test_phase4_code_changes.py:1`) and P4-08's current status trace; none is a general assertion that all comments are correct. Prose correction touches explanations/tests that assert text and tracked design/history references, not settings or persistent schemas by itself. Correct broker guards and rationale must be retained. **STILL A CANDIDATE** — correct each demonstrably false claim with a separately approved text-only change list.

## C1 — data.validation is not swing validation

`src/qat/data/validation.py:41,45,60,97,109` provides deduplication, outlier rejection, gap filling, timezone alignment and corporate-action adjustment. Its only external importer in the searched trees is `tests/data/test_validation.py:8`; tests at :30,40,58,77,90,108,126 exercise those functions. Neither runtime nor app nor any script imports it.

The name overlap does not establish wiring: `src/qat/domain/backtester/swing_validation.py` is a separate research module. `src/qat/domain/backtester/swing_method_audit.py:26` imports its PartitionWindow; `tests/domain/backtester/test_swing_validation.py:20` tests that module. These are not calls to qat.data.validation.

Removal would retire the tested helpers and their documentation/claimed validation coverage. It would not prove the live pipeline has dedupe/outlier/gap/corporate-action guarantees. R20:27 explicitly leaves the paper's validation intent open; whether to wire these exact helpers or reject them is **not established from the repository**. No persisted format or setting was found owned by this module. **STILL A CANDIDATE** — test-only implementation, with a design obligation that deletion cannot decide.

## C4 — preflight is manual, not an automatic launch/deploy gate

`src/qat/preflight.py` defines its verdict/checks at :85,109,124,157,406,450,482,557,683,734,793,820. Its sole executable non-test importer is `scripts/preflight.py:34`; the CLI runs _run at :62 and main at :162. It constructs diagnostic settings (:52–59), checks settings/port/session/feed and uses a separate read-only broker connection (:118 onward). No import/call from tasks.py, scripts/deploy.ps1, runtime or app was found. Do not confuse other scripts whose names contain “preflight” with this module.

All test import/read sites are `tests/test_preflight.py:26,28,159,168,176,188,207,226,239,260,283,294,403,421,448–629`; `tests/test_preflight_book_states_its_limit.py:21`; `tests/test_m110_untrue_statements.py:28`; `tests/test_m125_gateway_startup.py:26`; `tests/test_open_items_are_still_open.py:53,109`; `tests/safety/test_legacy_swing_retirement.py:22,124`; and `tests/presentation/test_regime_monitor_levels.py:251,264,282,296,314,330`. These cover settings/source checks, read failures, session/contract hours, held-book limits and explicit retired-strategy behavior.

Removing loses a manually callable diagnostic, not an app-startup gate that already runs. Automatically wiring it would add network/startup behavior, and would need a clear policy for UNKNOWN versus FAIL, sampling coverage and held-only book limitations. Settings, operator workflow/manual intent, tests and diagnostic docs need review; it owns no trading data format. Actual operator use/frequency is **not established from the repository**. **STILL A CANDIDATE** — decide/document manual scope or integration; do not call it dead merely because deploy and app do not invoke it.

## C6 — IB hours parser has a diagnostic consumer

`src/qat/data/broker/ib_hours.py:51` parses IB session strings with its timezone helper (:32). `src/qat/preflight.py:29,582–583` is the only source importer/caller: compare_session_hours (:557) compares trading/liquid intervals against the model. The only direct external test importer is `tests/data/broker/test_ib_hours.py:19`, with calls at :39,51,64,73,81,82,91,96,105–107,120. Indirect diagnostic pins are `tests/test_preflight.py:448–629`.

No runtime/app consumer was found; live market-session decisions still come from the application's calendar/session components. Removal would damage diagnostic timezone/overnight/auction-tail comparisons and their tests; it would not simplify the live clock. No own setting or persisted format is introduced by this parser. **NO LONGER A CANDIDATE** on the original unused-parser premise — a real manual diagnostic caller exists; automatic session integration remains a different, unestablished design decision.

## C9b — shutdown and what stop_all would actually do

`src/qat/domain/orchestrator.py:36–50` starts in registration order and stops in reverse, but sets _running only after all starts succeed. A partial startup failure leaves _running false, so even calling stop_all afterwards would return at :45 unless startup teardown semantics were changed.

No production/script shutdown caller of stop_all was found. The complete callers are `tests/domain/test_orchestrator_lifecycle.py:49,74`, `tests/safety/test_unattended_end_to_end.py:136`, and `tests/safety/test_legacy_entry_quantity_migration.py:380`. Runtime:928–958 registers engines, but app:112–122 runs startup/the loop then logs/releases the marker without invoking engine teardown. `src/qat/presentation/main_window.py:140–174` handles unsaved settings and delegates closing; it adds no engine teardown. A window close or propagated startup exception therefore does not establish ordered engine shutdown.

What is left without the stop path is **unperformed lifecycle cleanup**, not a proven list of unsaved trades: bridge:1265–1281 unsubscribes and cancels/awaits sweep tasks; `src/qat/data/market_data.py:150–156` cancels/awaits feed tasks; `src/qat/domain/performance/reporter.py:90–96` cancels/awaits its scheduled task; equity_monitor.py:88–94 does likewise; runtime:233–237 would disconnect the broker. Ledger:871–877 only unsubscribes; it has no final-flush operation there. Equity saves on polling (:117), and trading stores/journals write during operations. The stop methods do not themselves promise a final full queue drain or final daily report either.

Which receipt, queue item, report or file write was in flight at a particular shutdown, and whether any durable bytes were lost, is **not established from the repository**. No live data was inspected. Tests at orchestrator_lifecycle:43,69 pin reverse/no-op lifecycle behavior, not Qt exception teardown or a final flush. A future change must define partial-start cleanup, in-flight operation completion, broker disconnect order, truthful terminal status and marker meaning. **STILL A CANDIDATE** for lifecycle investigation; deleting an unused teardown method would not solve missing shutdown.

## C9c — audit runs in a conditional startup migration

ledger:1791–1842 compares stored derived values against values recomputed from each readable CSV row, and reports unreadable/missing/disagreeing values. It is a file-consistency check, not broker verification.

The distinction matters: ledger construction loads closed rows at :662,671–707 and does **not** generally audit them. start (:863) subscribes events. During bridge.start (:445), after a usable replay snapshot, :463–472 prepares a schema-migration plan and conditionally applies it. ledger.prepare_schema_migration (:709–717) returns none for an unchanged header. Only an actual apply calls audit_closed_trades at ledger:757, with verified backup/atomic replacement and rollback on failure (:719–775). Thus there **is** a startup audit when that migration runs; there is **not** an audit on every ordinary launch.

All other located production/module/script audit callers are `src/qat/domain/performance/historical_correction.py:273,305`, `scripts/apply_historical_correction.py:20,70` and `scripts/repair_fill_basis.py:46,144,277`. The complete test-reference files are `tests/domain/performance/test_trade_ledger.py:91,134,136,227`, `test_historical_correction.py:21,162,193,402–407`, `test_fill_basis_repair.py:30,250,303,812,830`, and `test_the_ledger_file_agrees_with_itself.py:25,56,66,80,89,113,122,133,140` in that directory. Migration failure/rollback pins include test_trade_ledger:196; bridge startup stability gates are in `tests/safety/test_legacy_entry_quantity_migration.py:144,179`.

Removal would weaken guarded migrations and repair validation, touching their rollback tests and documented evidence integrity; it would not remove a duplicate check performed elsewhere on every startup. The current ledger file's consistency or migration eligibility is **not established from the repository**. **NO LONGER A CANDIDATE** as an unused app checker — it now protects conditional startup migration and repairs; universal startup checking remains a separate policy question.

## C11 — DGS3MO and DGS10 readers

The default five FRED series are `src/qat/config.py:20`, exposed through fred_series (:712). Runtime resolves/builds MacroFeed (:807) and supplies macro_series to WarmStart (:888). `src/qat/data/macro_fred.py:179,239` fetches/publishes each configured series; `src/qat/domain/warm_start.py:119–135` loads its historical series. Replay and macro cache read them through the same generic data structures (Appendix A).

The HMM feature builder does **not** use DGS3MO or DGS10: `src/qat/domain/regime_engine/feature_matrix.py:76–82` accepts the chosen VIX, T10Y3M and BAA10Y only. RegimeEngine._on_macro (:319–320) passes series onward, but passing an ignored name is not a computed input. In contrast, RegimeMonitor subscribes all MacroEvent values (`src/qat/presentation/regime_monitor.py:153,590`), keeps the generic macro map (:511) and supplies it to compute_macro_signal (:312,449). `src/qat/domain/macro_analysis/signal.py:429,475` preserves that map. `src/qat/domain/ai_advisory/service.py:106` transfers it into `context.py:33,140–141` for the macro prompt. The two series therefore have readers even without named mathematical terms in the HMM.

Tests include `tests/data/test_macro_fred.py:32,57,117`, macro-cache tests (`tests/domain/backtester/test_macro_cache.py:45,75,121,163`), replay regime's five-series fixture (`tests/domain/backtester/test_replay_regime.py:30`), and macro signal/assessment/context suites listed by the map-to-prompt chain. The fred_series manual-setting case is one of the supplied skips (:58); it does not assert which series a model uses.

Removing changes configured fetches, historical caches/replay comparability and AI context; relabelling needs to distinguish context series from HMM drivers. It does not directly change a DGS coefficient in the HMM, because none exists. Actual availability, publication lag and influence on today's generated advice are **not established from the repository**. **STILL A CANDIDATE** — R20's context-versus-driver distinction still matters.

## C12 — twenty-bar refit is reachable

RegimeEngine defaults refit_interval_bars to 20 (regime engine:68,86), logs the cadence (:137–145), subscribes live data (:147), and tracks one benchmark bar boundary (:328–343). A tick within the same bar replaces the latest row; a new boundary increments _bars_since_fit (:342). Once enough rows exist, an unfitted model or a counter at least the interval enters _fit (:356–360), resetting the counter only on success. The feature rows are an accumulating list (`src/qat/domain/regime_engine/feature_matrix.py:51,122`), not a fixed-length count whose constant length prevents the counter advancing.

Runtime constructs it at :865 and registers it at :951; WarmStart seeds (:886; warm_start.py:135), but seeding does not fit or increment that counter (regime engine:176–218). The first eligible live classification fits; later refits need twenty **new benchmark bar boundaries**, not twenty market-data ticks. With daily bars, one intraday launch need not reach another refit. ReplaySession also constructs/starts its regime engine. Research script and all importer/event-consumer test sites are in Appendix A.

Static pins cover archetype sequences (`tests/domain/regime_engine/test_regime_engine.py:40,78–149`), seeded first live classification (:386), intrabar replacement (:431,458), fit failure (:254,490), and fit-warning accounting (:575). Feature selection/runtime/replay wiring and HMM scaling have separate suites. No located test explicitly counts refits at exactly the twentieth subsequent live boundary and excludes the nineteenth; do not substitute a logger test for that assertion.

A refit changes scaler/model state, probabilities and downstream regime/size decisions. Removing the cadence affects settings/research controls, runtime/replay parity, tests, manual explanations and reproducibility, even though the model state is process-local. Whether an actual deployed process survived twenty new daily bars and refitted is **not established from the repository**. **CHANGED** — “never runs” is not a dead-code conclusion supported by today's executable path; the historical measured-run observation and actual occurrence are separate.

## C18 with C31 — size ownership and the launch label

There is still a chain of ceilings, not one final share-count owner. `src/qat/domain/risk_engine/sizing.py:18–40` takes the smaller Kelly/ATR-risk-based size. RiskEngine.evaluate (`src/qat/domain/risk_engine/engine.py:202–280`) applies the stop budget, regime scalar, spendable-cash/no-leverage bound and governor; later risk/cost checks remain. OMS:619–654 applies max_order_pct_of_cash (config.py:300, default 10%) to cash after the reserve and can trim again; :659–670 applies the separately configured broker share ceiling (config.py:374). Sign-off rechecks current account/cash, and the autonomy gate can halve/refuse. `src/qat/operational/cards.py:334–340,382` also computes the operational-card ceilings/governor outcome. These live paths cannot be replaced by the claim that the engine alone selected the transmitted quantity.

The launch artefact's inputs remain: regime engine:109–110 initialises previous curve slope and SMA to zero; seed (:154–218) does not initialise them from the seeded history. Fusion (`src/qat/domain/regime_engine/fusion.py:174–180`) compares current with those prior values for recovery; hysteresis (:204–207) takes its first winning label immediately, before later margin/persistence tests (:213–224). The first classification then stores actual previous values (regime engine:390–391). This is still a launch-reference artefact mechanism; today's actual label/duration is not established here.

The label and mass have **different readers**: RegimeEvent carries label, probabilities and scalar (events:49); risk engine:139–142 takes the scalar/label; StrategyEngine:235–247 stores both label and distribution, and :254–295 uses suitable-regime probability mass for eligibility. Fusion uses the label for exposure_scalar_for (regime engine:387–400; `src/qat/domain/regime_engine/fusion.py:65`); ledger:1203 retains regime context. Dashboard, RegimeMonitor, Workbench and AI advisor subscribe (Appendix A). Deleting the label because entry eligibility uses mass would still alter sizing, presentation and recorded regime context.

Pins include `tests/domain/oms/test_per_order_cap_uses_spendable.py:86,102,116`, `test_order_notional_cap.py:32–56`, `test_broker_share_ceiling.py:51,75,105`, `tests/domain/risk_engine/test_kelly.py:21`, `tests/domain/strategies/test_regime_mass_gate.py:42`, regime seed/first-classification tests (:386 above), and fusion/hysteresis suites. None establishes that the current account's cash cap always binds, or that every launch artefact is harmless.

R20's historical “18 of 20” trims and six launch-related approvals remain historical evidence (`docs/audit/2026-09-design-recovery/12-regime.md:95–105`), not a current ratio. A binding cash cap can conceal a regime-size effect for one order; eligibility, refusal/cost behavior and nonbinding orders still matter. Consolidation must specify the final size authority while preserving all ceilings, stop/cost constraints, cash fail-closed behavior, replay comparability and truthful audit/journal quantities. Persisted regime/quantity columns and manual explanations would be affected. **STILL A CANDIDATE** — investigate both mechanisms together without deleting independent constraints.

## C30 — governor still values holdings on two bases

governor.snapshot (:95–163) values existing holdings using an explicit override, otherwise current_price, otherwise avg_price (:132). It computes marked gross exposure and marked risk to the stop; absent/above-market stops conservatively imply full notional risk (:264). Pending buys count committed exposure (:138–155); pending sells do not reduce it before filling.

The concentration arithmetic is different: single-name held value (:354–357), sector (:386–389), and correlated-cluster (:428–431) use an explicit prices override or avg_price. They do **not** fall through to current_price when that override is absent. RiskEngine.evaluate calls the governor without an explicit prices map (risk engine:268–280); therefore the two bases can diverge inside a real entry decision. This is not merely a display difference or two names for the same input.

All current callers/importers are inventoried in Appendix A. Production callers include RiskEngine, DeleverSweep (`src/qat/domain/risk_engine/delever.py:139,145`), operational cards (:382), dashboard (:599), advisory_account (:372) and adopted-position display (`src/qat/domain/oms/adopted.py:199–200`). governor.delever_fraction (:537) uses snapshot, hence marked risk; it does not reuse the entry-based concentration sums. No script imports the governor directly in the located inventory.

`tests/domain/risk_engine/test_risk_at_stop_current_prices.py:36,47,59,68,86,96` pins mark/fallback/override risk behavior. `tests/safety/test_portfolio_governor.py:67–324,386–756` pins concentration, aggregate, pending and delever behavior; `tests/domain/risk_engine/test_foreign_position_identity.py:13,24` and `tests/domain/oms/test_sector_rail_is_wired.py:170,208,250` cover identity/wiring. These do not establish that the mixed basis is DS's intended policy.

Changing to one basis changes live headroom and trim/refusal/delever results; it needs marked/entry/override tests for every concentration branch, settings/manual explanations of what limits mean, and historical report comparability. No new persistent schema is inherently required, but resulting decisions/quantities would differ. **STILL A CANDIDATE** — intended valuation policy is not established from the repository; preserve each current control until that decision.

## DS's 18 December launch observations — static trace

DS supplied the observation of six refused attempts and a raw PyInstaller “Unhandled exception in script” dialog with Gateway closed. No launch or log was reproduced/read for this review.

IB's M125 intent is explicit at IB:269–272: six attempts over roughly one minute, enough for login, then bounded failure. IB.connect calls _connect_session at :499; _connect_session awaits connectAsync at :626 and disconnects/rethrows on failure (:634–636). connect retries exceptions (:500–512), logs exhausted retries (:609–614), and raises the last exception (:615). BrokerConnection.start simply awaits connect (runtime:226–231); Orchestrator.start_all awaits each start without an exception handler (orchestrator.py:36–42); app:114 runs that coroutine without an exception handler. The exception therefore propagates out of startup. The outer app entry has no general startup-error presentation handler; the raw packaged dialog is consistent with this path, but its exact packaging/UI presentation is **not established from the repository**.

`tests/test_m125_gateway_startup.py:68,82,97,111` pins delayed success, bounded retries raising the real ConnectionRefusedError, immediate success, and no heartbeat after failure. Thus **bounded retry and propagation of the real cause match M125's tested adapter intent**. A polished operator startup-failure dialog is not established as M125's implemented app behavior. The line numbers :257–260 in the instruction are no longer the retry comment; the current intent is :269–272.

The shutdown log is unconditionally in app's finally (:116–122). It says “Quant Advisory Terminal stopped - shutdown reached normally” and releases the run marker even while a startup exception is propagating. Reaching finally is not proof of successful startup, normal shutdown, completed reconciliation or ordered engine teardown. C9b explains the missing stop path and partial-start flag issue.

A truthful report would distinguish: startup never completed versus running-session failure versus normal user close; the attempted endpoint, attempt count and preserved underlying error; which engines actually started and which were stopped; whether any broker connection/receipt processing remained; whether cleanup succeeded; and whether a marker release means a normal exit or merely an observed failure. A fatal failure should remain visibly failed while giving the operator an actionable connection explanation. This is a reporting/lifecycle requirement in words, not code or an approved implementation. Actual file/queue loss in DS's launch is **not established from the repository**.

## Groups

The groups concern future **change lists**, not execution permission. No safety control is removed merely because another control appears redundant.

### (i) No production caller and no reachable broker-facing behavior: eligible to review together

- **C2**: the four unused store files plus their two settings/test/allowlist dependencies.
- **C34, comments only**: history prose, with active build identity APIs/constant kept.
- **M160, helper only**: no production caller and therefore no operational broker read/effect; include helper-only tests/prose, preserve live execution reconciliation and the different resting-scan explanation.

These are eligible for a single DS-reviewed observation group because they have no located reachable trading behavior. This does not include dependency-package removal, persisted-file deletion, or acceptance of the C1 validation design. Merely sharing a source directory is not enough.

### (ii) Live controls, behavior or broker-facing contracts: change one at a time

- **C10** still runs and is seeded; removing its unused output entails runtime wiring changes.
- **Rejection fields and M70/M71 graph** are published/subscribed production event contracts. Even with unread fields/a dormant producer, retire the precise producer/consumer/test bundle, not execution accounting or live price reconciliation.
- **B and G** expose broker-facing operations, although no app caller exists; their public behavior and the mock-versus-runtime distinction need an explicit decision.
- **C14, C28, C29, C12, C18+C31 and C30** affect live risk, execution authority, evidence, refit cadence or sizing.
- **C9b** is missing lifecycle cleanup; implementing or removing shutdown behavior needs a separate failure/teardown decision.
- **C27's reusable flat-book and correction mechanisms** can write trading records when explicitly invoked; any consolidation must preserve evidence/approval/rollback contracts.
- **C11 and C4** have real context/diagnostic readers. Relabelling/fetch changes or changing manual preflight into an automatic gate is behavior, even without placing an order.
- **C33** is suitable for a separately bounded prose-only change, checked against these live paths; it must not become an excuse to rewrite logic.

### (iii) No longer candidates on the stated unused-code premise

- **C6 parser** is used by the explicit diagnostic preflight. It is not the app's session clock.
- **C9c checker** is a real startup-migration and repair safety gate. It is not a universal startup audit.

Neither conclusion says the surrounding design is finished. It rejects the particular unused-code justification for removal.

### (iv) Not established / requires an intent or external evidence decision

- **C1**: wire the required validation or explicitly retire that design promise; no caller alone cannot decide it.
- **C27 historical incident tools**: whether all surviving records are repaired and which executable evidence DS wants archived/retained.
- **C9b**: actual unflushed writes/data loss; **C9c**: current ledger consistency/migration eligibility and desired every-start audit.
- **C12/C18+C31/C14/C30/C11**: actual refit occurrence, current trim/launch impact, threshold reachability, intended valuation policy and actual series/advice availability.
- DS launch dialog/reproduction and any actual cleanup loss.

These are unresolved portions of the corresponding candidates, not extra authorised tasks.

## Removal is not proposed as code

This commit contains this review and one wiki-index line only. No function, field, event, guard, setting, test, script or history comment is removed. Every subsequent change returns to DS as an explicit change list with its dependency bundle, safety effect, test requirements and observation grouping. No Phase 5 follow-on item is started by this review.

## Not established from the repository

1. External/private callers or operator frequency of any public API/CLI; the exact protected untracked files were not sources.
2. Whether any SQLite/Parquet artefact is retained outside the tracked app, or whether dependency packages can be removed globally.
3. Whether the paper's validation requirement should use C1's helpers or be explicitly retired.
4. Actual current account, holdings, live halt state, repair eligibility/completion, journal/ledger contents or consistency, or current publication/market-data availability.
5. Whether any deployed process reached twenty subsequent daily benchmark bars and refitted; the exact-twentieth-boundary regression assertion was not located.
6. Today's sizing/trim ratios, launch label/duration and decision impact; historical September measurements were not remeasured.
7. Whether DS intends marked or entry-based concentration, a unified size owner, an every-start file audit, automatic preflight or changed loss thresholds.
8. Any live IB quantity-extension success or exchange-side client-0 binding effect; current mock/local-model tests do not prove those wire effects.
9. Which operation/queue/report was pending or unflushed at an actual shutdown, or whether any durable record was lost.
10. The exact packaged exception dialog and six-attempt event sequence as an independently reproduced observation; supplied by DS, code-consistent, not rerun.
11. Individual CI node outcomes beyond the supplied total and the statically identified skips; no tests or CI query were run for this review.

## Appendix A — complete located reference inventories for the larger graphs

The inventories below group every matching tracked Python/PowerShell reference by file, with line numbers at c4083fe. They include import/type/declaration sites, test fixtures and explanatory comments as well as active calls. They are **reference inventories**, not claims that each line executes or is a production caller. The candidate sections above distinguish actual production construction, call/subscription/reader sites, deliberate script entry points and tests. Unrelated milestone-history mentions in version.py are excluded here and classified in C34. Internal calls and generic object aliases were followed in the described source trace; this inventory does not purport to rule out dynamically supplied external callers.


### C14 — gate, equity monitor and daily-loss readers

Application and research source:

- `src/qat/config.py:111, :149, :260`
- `src/qat/data/broker/adapter.py:432`
- `src/qat/domain/autonomy/__init__.py:17, :21, :31, :33`
- `src/qat/domain/autonomy/equity_monitor.py:54, :135, :136, :155`
- `src/qat/domain/autonomy/executor.py:4, :34, :35, :57, :59, :171`
- `src/qat/domain/autonomy/gate.py:67, :274, :277`
- `src/qat/domain/backtester/replay_session.py:58, :234`
- `src/qat/domain/oms/signal_bridge.py:379`
- `src/qat/domain/risk_engine/book_risk.py:280`
- `src/qat/domain/risk_engine/engine.py:98`
- `src/qat/domain/risk_engine/kill_switch.py:488`
- `src/qat/presentation/advisory_account.py:19, :47, :158, :168, :169, :340, :349, :350, :392`
- `src/qat/presentation/balances_panel.py:441`
- `src/qat/presentation/runtime.py:55, :57, :472, :480, :660, :700`
- `src/qat/presentation/settings.py:536, :848`
- `src/qat/presentation/symbol_verdict.py:39, :112, :163, :245, :294, :308`

Explicit scripts (read as text only):

No matching importer/call found.

Tests:

- `tests/domain/autonomy/test_absent_price_refusal.py:24, :53, :54, :171`
- `tests/domain/oms/test_oms_clock.py:10`
- `tests/domain/risk_engine/test_book_risk_monitor.py:5, :217`
- `tests/domain/risk_engine/test_kill_switch.py:18, :25, :74`
- `tests/domain/risk_engine/test_kill_switch_visibility.py:46, :75`
- `tests/presentation/test_ai_advisor_framing.py:274, :276, :293, :313, :314, :320`
- `tests/presentation/test_balances_day_pnl_fallback.py:7, :8, :9`
- `tests/presentation/test_book_risk_monitor_is_wired.py:27`
- `tests/presentation/test_settings_risk_limits.py:145`
- `tests/presentation/test_symbol_verdict.py:18, :62, :146`
- `tests/presentation/test_verdict_day_pnl_source.py:13, :14, :25, :30, :36, :42`
- `tests/safety/test_autonomous_executor.py:18, :107`
- `tests/safety/test_autonomy_gate.py:1, :17, :65, :66`
- `tests/safety/test_equity_monitor_lives_the_rails.py:17, :53, :66, :79, :107, :130, :141, :151, :161`
- `tests/safety/test_kill_switch_trips_and_blocks_orders.py:47`
- `tests/safety/test_legacy_swing_retirement.py:14, :90, :243, :249, :265`
- `tests/safety/test_manual_close_end_to_end.py:2, :14, :42, :224`
- `tests/safety/test_pending_orders_are_retried.py:24, :88, :124`
- `tests/safety/test_promotion_evidence_enforced.py:21, :91, :107`
- `tests/safety/test_promotion_evidence_gate.py:16, :59, :60, :131`
- `tests/test_logging_redaction.py:7`
- `tests/test_m111_trading_day.py:13, :41, :80, :83, :112`
- `tests/test_m136_symbol_verdict.py:113, :136`


### C28 — cancellation, amendment, binding and renewal references

Application and research source:

- `src/qat/data/broker/adapter.py:469, :471`
- `src/qat/data/broker/ib_adapter.py:1580, :1834, :2102, :2105, :2107, :2266, :2276, :2300, :2309, :2326`
- `src/qat/data/broker/ib_client_protocol.py:41`
- `src/qat/data/broker/mock_broker.py:205, :211`
- `src/qat/data/broker/simulated_broker.py:418, :426`
- `src/qat/domain/corporate_actions/monitor.py:223, :317, :457`
- `src/qat/domain/oms/oms.py:1281, :1356, :2468, :2471, :4688`

Explicit scripts (read as text only):

- `scripts/a02_paper_gateway_evidence.py:52`
- `scripts/a02_paper_order_evidence.py:548, :553, :830`
- `scripts/phase1_exit_readiness_du_check.py:40`
- `scripts/phase3_close_unwind.py:257, :266, :350, :398, :402, :685`
- `scripts/phase3_gtc_renewal_paper_probe.py:223, :250`
- `scripts/phase3_paper_stop_lifecycle_probe.py:490, :498, :690, :703`
- `scripts/unwind_in_tranches.py:82`

Tests:

- `tests/data/broker/test_a_cancel_in_flight_is_not_a_survivor.py:99, :160, :173, :185, :208, :222`
- `tests/data/broker/test_ib_adapter.py:78, :210, :216, :239, :512`
- `tests/data/broker/test_ib_brackets.py:103, :250, :264, :282, :296, :310, :323`
- `tests/data/broker/test_ib_cancel_resolves.py:56, :133, :144`
- `tests/data/broker/test_ib_contracts.py:92`
- `tests/data/broker/test_ib_open_orders.py:254, :258, :385`
- `tests/data/broker/test_ib_order_identity.py:111, :167, :182, :201, :245`
- `tests/data/broker/test_ib_order_resolution.py:16, :17, :90, :174, :185, :197, :210, :224`
- `tests/data/broker/test_ib_permid_wait.py:58, :75`
- `tests/data/broker/test_ib_probe.py:115`
- `tests/data/broker/test_ib_protective_orders.py:158`
- `tests/data/broker/test_ib_recent_fills.py:115`
- `tests/data/broker/test_ib_resting_stops.py:111`
- `tests/data/broker/test_ib_tick_rounding.py:121`
- `tests/data/test_mock_broker.py:56`
- `tests/domain/corporate_actions/test_monitor.py:67`
- `tests/domain/corporate_actions/test_observed_share_delivery.py:65, :105, :118, :130, :143, :155, :170, :182, :194`
- `tests/domain/oms/test_an_autonomous_exit_cancels_its_legs.py:113, :379`
- `tests/domain/oms/test_oms.py:204, :214, :278`
- `tests/domain/oms/test_own_fill_identity.py:141`
- `tests/domain/oms/test_position_closer.py:176, :371`
- `tests/domain/oms/test_resting_order_reconciliation.py:43, :244`
- `tests/safety/test_autonomous_executor.py:63, :66`
- `tests/safety/test_cash_check_fails_closed_without_a_price.py:46, :49`
- `tests/safety/test_delever_sweep.py:53, :56`
- `tests/safety/test_duplicate_stop_resolution.py:74`
- `tests/safety/test_durable_order_identity.py:71, :255`
- `tests/safety/test_equity_monitor_lives_the_rails.py:39, :42`
- `tests/safety/test_exit_recovery.py:51, :677, :678, :695, :697, :722, :723, :756, :818`
- `tests/safety/test_manual_close_end_to_end.py:137, :190`
- `tests/safety/test_no_order_without_signoff.py:102`
- `tests/safety/test_partial_fill_at_signoff.py:74, :77`
- `tests/safety/test_phase4_code_changes.py:101, :126, :135, :173, :176`
- `tests/safety/test_phase4_halt_policy_pins.py:207`
- `tests/safety/test_reconciliation_adoption.py:53, :56`
- `tests/scripts/test_a02_paper_gateway_evidence.py:34`
- `tests/scripts/test_phase3_close_unwind.py:93, :107, :108, :127, :165, :174, :175, :369, :460, :462, :466, :549, :560, :564, :579, :589, :804, :820, :821, :822`
- `tests/scripts/test_phase3_gtc_renewal_paper_probe.py:100, :264`
- `tests/scripts/test_phase3_probe_guards.py:845`


### C29 — decision record imports/readers and named-file dependencies

Application and research source:

- `src/qat/domain/autonomy/__init__.py:25`
- `src/qat/domain/autonomy/executor.py:37`
- `src/qat/domain/backtester/manifest.py:11, :24, :44, :67, :158, :318`
- `src/qat/domain/backtester/replay_session.py:62`
- `src/qat/domain/backtester/run_comparison.py:54, :151`
- `src/qat/domain/decision_journal.py:34, :85`
- `src/qat/domain/evaluation/approvals.py:21`
- `src/qat/domain/evaluation/refusals.py:40, :292`
- `src/qat/domain/oms/closed_recovery.py:15, :157, :166`
- `src/qat/domain/oms/oms.py:45, :941, :1217`
- `src/qat/domain/oms/signal_bridge.py:722`
- `src/qat/domain/performance/__init__.py:30, :65`
- `src/qat/domain/performance/reporter.py:28, :35, :216, :217, :225`
- `src/qat/domain/performance/reports.py:363`
- `src/qat/domain/performance/session_export.py:33, :34`
- `src/qat/domain/risk_engine/audit.py:29, :67`
- `src/qat/domain/risk_engine/engine.py:26`
- `src/qat/presentation/advisory_account.py:26, :253`
- `src/qat/presentation/ai_advisor.py:305`
- `src/qat/presentation/blotter.py:232`
- `src/qat/presentation/risk_console.py:34, :640, :659, :886`
- `src/qat/presentation/symbol_verdict.py:18`

Explicit scripts (read as text only):

- `scripts/analysis/correct_entry_strategies.py:14`
- `scripts/analysis/g1/run_g1.py:11, :313`
- `scripts/backup_data_dir.py:100`
- `scripts/manual_body.py:1417, :1422`
- `scripts/phase3_close_unwind.py:1261`
- `scripts/research/run_asx_replay.py:78, :298`
- `scripts/session_check.ps1:24, :451, :453, :454, :474`

Tests:

- `tests/domain/backtester/test_ablation.py:20, :157`
- `tests/domain/backtester/test_manifest.py:26`
- `tests/domain/backtester/test_replay_portfolio.py:105, :110`
- `tests/domain/backtester/test_run_comparison.py:37`
- `tests/domain/evaluation/test_approvals.py:7`
- `tests/domain/evaluation/test_refusals.py:3, :4, :17, :223, :227, :234`
- `tests/domain/oms/test_oms_entry_permitted.py:96, :117`
- `tests/domain/oms/test_sector_rail_is_wired.py:13`
- `tests/domain/oms/test_signal_bridge_policy.py:19, :101`
- `tests/domain/oms/test_signoff_rejection_is_journalled.py:32, :71`
- `tests/domain/performance/test_reporter_schedule.py:56`
- `tests/domain/performance/test_scorecard_and_reports.py:26, :267, :294, :317, :332, :338, :371`
- `tests/domain/risk_engine/test_audit.py:3`
- `tests/domain/risk_engine/test_risk_engine.py:126, :163`
- `tests/domain/test_decision_journal.py:9, :28, :40, :50`
- `tests/presentation/test_ai_advisor_framing.py:33, :49`
- `tests/presentation/test_blotter_reasons_and_levels.py:34`
- `tests/presentation/test_risk_console_approval_wording.py:8, :23, :36`
- `tests/presentation/test_risk_console_refusals.py:56, :125, :130, :197`
- `tests/presentation/test_risk_tiles_read_the_live_book.py:3, :15, :69`
- `tests/safety/test_autonomous_executor.py:20, :126, :154, :180, :194, :238, :279, :304, :317, :334`
- `tests/safety/test_closed_exit_recovery.py:69, :197`
- `tests/safety/test_entries_refused_on_pending_action.py:24, :118`
- `tests/safety/test_entry_strategy_attribution.py:24`
- `tests/safety/test_exit_recovery.py:18, :190`
- `tests/safety/test_manual_close_end_to_end.py:44`
- `tests/safety/test_pending_orders_are_retried.py:26`
- `tests/safety/test_phase4_halt_policy_pins.py:9, :162`
- `tests/safety/test_position_anomaly_seam.py:21, :203`
- `tests/safety/test_unattended_end_to_end.py:4, :5, :143`
- `tests/test_m127_equity_eras.py:13, :28, :128, :153, :163, :171, :177`
- `tests/test_m136_symbol_verdict.py:149, :188`
- `tests/test_m137_log_rotation_survives.py:7`
- `tests/test_paths_and_migration.py:92, :108`
- `tests/test_session_record.py:23, :26, :111, :175, :198, :208, :238, :264`


### C11 — macro feeds, series and event consumers

Application and research source:

- `src/qat/config.py:20, :714`
- `src/qat/data/bar_series_feed.py:1, :6, :40, :63, :118, :169, :172`
- `src/qat/data/macro_fred.py:23, :47, :102, :142, :173, :176, :179, :239`
- `src/qat/domain/backtester/replay_session.py:63, :97, :380`
- `src/qat/domain/events.py:43`
- `src/qat/domain/regime_engine/engine.py:2, :29, :31, :148, :152, :157, :319`
- `src/qat/domain/regime_engine/feature_matrix.py:60`
- `src/qat/domain/warm_start.py:36, :119`
- `src/qat/presentation/regime_monitor.py:38, :153, :328, :590`
- `src/qat/presentation/runtime.py:40, :504, :807`

Explicit scripts (read as text only):

- `scripts/research/axvi_control.py:51`
- `scripts/research/compare_axvi_feature.py:82`

Tests:

- `tests/data/test_bar_series_feed.py:4, :25, :52, :53, :55, :58, :148, :222, :225, :243, :246`
- `tests/data/test_macro_fred.py:12, :13, :16, :19, :32, :35, :51, :53, :56, :57, :62, :85, :87, :90, :91, :105, :107, :116, :117, :121, :130, :132, :135, :147, :173, :186, :193, :200, :246, :259`
- `tests/domain/backtester/test_macro_cache.py:45, :56, :75, :86, :88, :92, :93, :94, :103, :109, :121, :163, :166, :178, :180, :181, :193, :195`
- `tests/domain/backtester/test_replay_regime.py:30`
- `tests/domain/regime_engine/test_regime_engine.py:15, :18, :46, :47, :48, :277, :324, :347, :368`
- `tests/domain/regime_engine/test_the_vix_source_is_not_hardcoded.py:15`
- `tests/scripts/test_watch_session_rules.py:146`


### C12/C31 — regime engine and regime event consumers

Application and research source:

- `src/qat/domain/backtester/ablation.py:34`
- `src/qat/domain/backtester/replay_session.py:68, :130, :217, :319`
- `src/qat/domain/events.py:49, :310`
- `src/qat/domain/macro_analysis/friction.py:5`
- `src/qat/domain/macro_analysis/matrix.py:329`
- `src/qat/domain/macro_analysis/signal.py:38`
- `src/qat/domain/performance/trades.py:62, :868, :876, :1203`
- `src/qat/domain/regime_engine/engine.py:4, :6, :31, :59, :68, :86, :102, :145, :342, :356, :360, :397`
- `src/qat/domain/risk_engine/engine.py:7, :9, :25, :116, :134, :137, :139`
- `src/qat/domain/strategies/engine.py:1, :5, :32, :83, :185, :190, :235, :254, :289, :302, :304, :333`
- `src/qat/domain/warm_start.py:37, :52`
- `src/qat/presentation/ai_advisor.py:31, :225, :227`
- `src/qat/presentation/dashboard.py:13, :45, :266, :388, :690, :706`
- `src/qat/presentation/regime_monitor.py:38, :152, :530, :560`
- `src/qat/presentation/runtime.py:3, :75, :484, :761, :865`
- `src/qat/presentation/symbol_verdict.py:273`
- `src/qat/presentation/workbench.py:51, :224, :228`

Explicit scripts (read as text only):

- `scripts/build_manual.py:47, :253, :286`
- `scripts/research/axvi_control.py:74, :80, :81, :84, :117, :259, :285, :290, :295, :442`
- `scripts/research/compare_axvi_feature.py:129`
- `scripts/research/compare_standardisation.py:18, :135, :149`
- `scripts/research/run_ablation.py:71, :111, :114`
- `scripts/session_check.ps1:216`

Tests:

- `tests/data/test_bar_series_feed.py:254, :257, :259`
- `tests/data/test_quote_freshness.py:23, :159`
- `tests/domain/backtester/test_ablation.py:70, :165, :173, :175, :177, :198`
- `tests/domain/backtester/test_feature_ablation.py:185, :211, :214, :219`
- `tests/domain/backtester/test_replay_starts_every_engine.py:4`
- `tests/domain/macro_analysis/test_regime_hysteresis.py:9`
- `tests/domain/performance/test_trade_diagnostics.py:22, :67, :90, :94, :177`
- `tests/domain/regime_engine/test_feature_selection.py:127, :130, :138, :140, :169, :173, :179`
- `tests/domain/regime_engine/test_hmm_scaling_integration.py:135, :150, :159`
- `tests/domain/regime_engine/test_regime_engine.py:20, :24, :32, :34, :36, :39, :40, :84, :256, :258, :261, :262, :354, :366, :390, :392, :395, :396, :413, :435, :459, :477, :500, :528, :565, :581, :598`
- `tests/domain/risk_engine/test_risk_engine.py:11, :98, :162, :182`
- `tests/domain/strategies/test_engine.py:15, :44, :72, :96, :111, :137, :188`
- `tests/domain/strategies/test_regime_mass_gate.py:19, :48`
- `tests/domain/test_warm_start.py:14, :107, :154`
- `tests/presentation/test_regime_matrix_panel.py:25, :274, :294`
- `tests/presentation/test_regime_monitor_levels.py:23, :47, :60, :62, :69, :71, :133`
- `tests/presentation/test_regime_note_acknowledgement.py:11, :30, :63, :65, :114`
- `tests/presentation/test_smoke.py:92, :99`
- `tests/presentation/test_symbol_verdict.py:114`
- `tests/safety/test_unattended_end_to_end.py:23, :122`
- `tests/test_m112_breadth_alignment.py:33, :49, :62, :82, :96, :112, :119`
- `tests/test_open_items_are_still_open.py:88`


### C18/C31 — sizing ceilings and eligibility references

Application and research source:

- `src/qat/config.py:300, :374, :878`
- `src/qat/data/broker/ib_adapter.py:755, :759, :766`
- `src/qat/domain/oms/oms.py:211, :251, :252, :253, :254, :255, :628, :636, :648, :659, :663`
- `src/qat/domain/risk_engine/kelly.py:18`
- `src/qat/domain/risk_engine/sizing.py:15, :37`
- `src/qat/domain/strategies/engine.py:64, :107, :295, :360`
- `src/qat/operational/cards.py:335, :340`
- `src/qat/presentation/regime_monitor.py:555`
- `src/qat/presentation/runtime.py:857`

Explicit scripts (read as text only):

- `scripts/research/axvi_control.py:92, :143`

Tests:

- `tests/data/broker/test_the_broker_audits_the_configured_ceiling.py:3, :34, :81`
- `tests/domain/oms/test_broker_share_ceiling.py:51, :75, :105`
- `tests/domain/oms/test_oms.py:32, :39, :146, :163, :178, :179`
- `tests/domain/oms/test_order_id_survives_rekeying.py:78`
- `tests/domain/oms/test_order_notional_cap.py:33, :40, :44, :45, :53, :61`
- `tests/domain/oms/test_per_order_cap_uses_spendable.py:67, :140`
- `tests/domain/oms/test_reconciliation_in_flight.py:77, :144`
- `tests/domain/oms/test_sector_rail_is_wired.py:52`
- `tests/domain/oms/test_signal_bridge_policy.py:43`
- `tests/domain/oms/test_signoff_cash_recheck.py:60`
- `tests/domain/risk_engine/test_cash_rule.py:50`
- `tests/domain/risk_engine/test_kelly.py:5, :21, :23, :26, :27`
- `tests/domain/strategies/test_regime_mass_gate.py:42`
- `tests/operational/test_recommendation_cards.py:52`
- `tests/safety/test_autonomous_executor.py:106`
- `tests/safety/test_broker_accepts_our_orders.py:85`
- `tests/safety/test_cash_check_fails_closed_without_a_price.py:79`
- `tests/safety/test_delever_sweep.py:65`
- `tests/safety/test_durable_order_identity.py:99`
- `tests/safety/test_edge_estimator.py:148, :153, :154`
- `tests/safety/test_fills_reach_the_ledger.py:42`
- `tests/safety/test_foreign_holding_gate.py:43`
- `tests/safety/test_kill_switch_trips_and_blocks_orders.py:40`
- `tests/safety/test_manual_close_end_to_end.py:220`
- `tests/safety/test_no_order_without_signoff.py:69`
- `tests/safety/test_partial_fill_at_signoff.py:98`
- `tests/safety/test_portfolio_governor.py:350, :366`
- `tests/safety/test_positions_are_protected.py:50`


### C30 — governor imports and call sites

Application and research source:

- `src/qat/domain/backtester/ablation.py:4, :9`
- `src/qat/domain/oms/adopted.py:7, :27, :164, :177, :199, :200`
- `src/qat/domain/oms/oms.py:2784, :2855`
- `src/qat/domain/oms/position_view.py:221`
- `src/qat/domain/risk_engine/delever.py:32, :52, :139, :145`
- `src/qat/domain/risk_engine/engine.py:27, :93, :110, :268`
- `src/qat/domain/risk_engine/governor.py:89`
- `src/qat/operational/cards.py:382`
- `src/qat/presentation/advisory_account.py:372`
- `src/qat/presentation/dashboard.py:599`

Explicit scripts (read as text only):

No matching importer/call found.

Tests:

- `tests/domain/backtester/test_ablation.py:4`
- `tests/domain/oms/test_adopted_positions.py:14, :78`
- `tests/domain/oms/test_sector_rail_is_wired.py:157, :160, :170, :196, :199, :208, :235, :238, :250`
- `tests/domain/risk_engine/test_binding_pairs.py:21, :41, :54, :65, :76, :92, :110, :127, :139`
- `tests/domain/risk_engine/test_foreign_position_identity.py:5, :9, :13, :21, :24`
- `tests/domain/risk_engine/test_risk_at_stop_current_prices.py:3, :29, :32, :33, :106, :107`
- `tests/safety/test_delever_sweep.py:19, :68`
- `tests/safety/test_messages_that_were_checkably_wrong.py:84, :94`
- `tests/safety/test_portfolio_governor.py:21, :63, :67, :80, :84, :110, :111, :116, :117, :124, :125, :133, :142, :147, :148, :156, :157, :171, :173, :189, :191, :204, :206, :221, :223, :240, :242, :257, :259, :274, :275, :291, :292, :298, :302, :306, :314, :318, :324, :384, :386, :402, :404, :422, :431, :447, :455, :478, :480, :503, :505, :526, :528, :546, :548, :568, :570, :629, :636, :658, :665, :685, :688, :708, :712, :732, :734, :751, :756`
- `tests/safety/test_protection_level_drift.py:6`
- `tests/safety/test_protection_pending_is_not_unprotected.py:12`


Additional sizing definition/import pins: `src/qat/domain/risk_engine/engine.py:30,90,108`; `src/qat/domain/risk_engine/sizing.py:18`; `tests/domain/risk_engine/test_risk_sizing.py:5,9,19,30,35,40`. These name KellyVolTargetSizer explicitly; they supplement the ceiling/eligibility inventory above.
