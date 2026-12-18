# Phase 5 item 2 — D2: making the methodology swing operational

18 December 2026. Repository-only design scoping at **28c19836fa110b43dc8a61b8de721f3882e44e1c**, on **codex/phase5-d2-scoping**. No behavior change, implementation, application run, script, test, broker connection or live-data inspection was performed. The only outside-repository subject read was DS's explicitly permitted methodology file. No authority, operational root or sealed outcome was opened.

## Summary

**The intended route is the operational adapter/cards path, not adding the pure engine to default_strategies.** The engine and operational components exist, including a later read-only IBKR history client and optional daily shadow runner. Ordinary startup leaves the runner disabled and provides no actionable card service. Enabling shadow produces observations and potentially cards, with no approval controls; it does not turn on order placement.

CardService already supports fixed one-percent, cost/liquidity-aware paper sizing, current Phase 1 reductions/refusals, expiry/correction checks, individual human approval and deterministic reserved order identities. Approval currently returns manual TWS instructions. Submission always refuses. It does not insert a live OMS order or manage broker exits.

**Recommend the existing cards architecture as the target for DS-approved QAT paper execution, preceded by a separately approved shadow/readiness review.** It preserves the pure engine, explicit provenance and human decision. Restoring I-1 requires verified next-open-only limit capability, durable card-to-OMS-to-execution attribution, protection/partial-fill lifecycle integration and full observation records. Registering a wrapper in the legacy tick-driven StrategyEngine would introduce different data, regime and sizing semantics.

The strategy remains **“unvalidated strategy, no demonstrated edge.”** METHOD_INADEQUATE rejected the promotion inference procedure, not the strategy's returns. Operational engineering can proceed only under explicit DS decisions and later paper observation; it cannot be represented as validation or real-money approval.

## Evidence and before values

The required first reads were wiki/index.md, wiki/architecture.md, the Phase 5 re-baseline, Phase 2 closure, all nine tracked phase-3-*.md documents, R18 and the methodology. The re-baseline was authored/read in the preceding task and remains unchanged at this base. The nine Phase 3 documents are individually cited below; their older status paragraphs are not assumed to supersede later source/history.

| Check in C:\QAT\development | Observed | Expected |
|---|---|---|
| HEAD | 28c19836fa110b43dc8a61b8de721f3882e44e1c | Same |
| Status | Exactly the four untracked names below | Same |
| Origin work/qat-restart-20261211 | 589cd4defbbd4f6ef0d682593e1d9c8fcba970be | Same |

The names were `?? .claude/`, `?? docs/ds-offline-review-2026-12-12/`, `?? docs/qat-offline-acceptance-matrix-2026-12-11.md` and `?? docs/qat-watchdog-integration-review-2026-12-12.md`. Their contents were not read.

A Git comparison found src/ and tests/ unchanged from 589cd4d. This task did not rerun or query CI; the supplied tested-code baseline is 5,139 passed and 24 skipped. As recorded in `docs/reviews/phase5-rebaseline-c4083fe.md:9`, the skips concern 23 manual-setting exceptions and the declared unread is_win property; they are not strategy conformance evidence.

**Source shorthand:** AS means `src/qat/domain/strategies/authoritative_swing/`; BT means `src/qat/domain/backtester/`; OP means `src/qat/operational/`; T-AS means `tests/domain/strategies/authoritative_swing/`; T-OP means `tests/operational/`. Runtime is `src/qat/presentation/runtime.py`; OMS is `src/qat/domain/oms/oms.py`; bridge is `src/qat/domain/oms/signal_bridge.py`; IB is `src/qat/data/broker/ib_adapter.py`. All repository file:line references are at 28c1983. Assertions were read as text, not executed.

The methodology was read in full at **C:\ShareTrader\Swing Trader methodology.md**, 692 lines, SHA-256 **86CF492A9F99993A640B7B04C4047881243E9EE5949B1E6DDCE177C7ABCDF750**. **M:n** below refers to that file's line n. Its examples, alternatives and claims are distinguished from mechanically specified rules; this review does not endorse its performance or guaranteed-loss claims.

## (a) What exists today

### The twelve authoritative_swing modules

| File and source anchor under AS | Function today |
|---|---|
| __init__.py:1 | Exports the pure engine, model and deterministic-evidence API. |
| bull_flag.py:276 | Detects the frozen five-session pole/three-to-eight-session flag and completed breakout, with volume/trend/weekly evidence. |
| double_bottom.py:165 | Detects confirmed paired lows, neckline and first completed breakout, with frozen spacing/depth/volume rules. |
| ema_pullback.py:52 | Evaluates EMA20 touch, bullish rejection, daily trend and completed-week filter. |
| engine.py:136,168 | Orchestrates patterns, resistance, confluence, raw order terms and fixed-risk/capacity sizing into one immutable setup. |
| evidence.py:38,51 | Canonicalizes exact domain values and derives stable content-based evidence IDs. |
| indicators.py:26,47,100 | Calculates seeded EMA, Wilder ATR and official-session completed weekly OHLCV. |
| lifecycle.py:206,293,343 | Reduces confirmed entry/target fills and completed closes into banked/runner protection and one scheduled exit. |
| model.py:13,56,122 | Defines immutable quality/bar/history/pattern/rule/setup evidence shapes. |
| numeric.py:13,33,54 | Defines fixed Decimal policy, exact split factors and raw/analytical conversions. |
| resistance.py:90,176,192 | Finds historical resistance zones and a three-calendar-year, resistance-constrained entry ceiling. |
| sizing.py:117,145,192,267 | Computes complete-cost stop risk, prior-volume capacity, cash feasibility and whole-share quantity. |

The engine is not a legacy Strategy implementation. The latter protocol requires a name, suitable_regimes, on_features and params (`src/qat/domain/strategies/base.py:71`); the authoritative API takes immutable history, official sessions, exact balances/cost/liquidity and an evaluation session. Merely adding the class to a list would not supply that contract.

### The twelve backtester swing_* modules

These are research/engineering infrastructure, not runtime recommendation wiring.

| File under BT, source anchor | Function today |
|---|---|
| swing_artifacts.py:1,34 | Writes deterministic append-only evidence bundles and manifests/reports. |
| swing_dataset.py:1,55 | Loads signed, partition-scoped historical capabilities without opening other sealed observations. |
| swing_events.py:1 | Represents immutable historical daily market/corporate-action events. |
| swing_fills.py:1,25 | Models conservative daily-bar fills, costs and ambiguous stop/target precedence. |
| swing_method_audit.py:1,30 | Defines synthetic inference-method size/power/feasibility audit machinery. |
| swing_portfolio.py:1 | Accounts exact cash-funded replay holdings, marks and corporate actions. |
| swing_promotion.py:1 | Applies structural portfolio feasibility and non-promotional verdicts. |
| swing_reference.py:1 | Calibrates field-limited, support-matched reference incidence. |
| swing_replay.py:1 | Runs ordered deterministic setup/fill/position lifecycle replay. |
| swing_results.py:1,161 | Holds immutable replay/trade/equity/corporate-action result records. |
| swing_statistics.py:1,127 | Summarizes signal outcomes and frozen cluster inference, separated from order decisions. |
| swing_validation.py:1,212 | Constructs chronological partition and outcome-tail boundaries using catalog metadata. |

None grants production or promotion authority. The runtime calls the operational pure-engine adapter, not these promotion/research loaders. Sealed histories, holdout outcomes and external pilot archives were not read.

### The twelve operational files

| File under OP, source anchor | Function today |
|---|---|
| __init__.py:1 | Package marker; its old “no application wiring” description is no longer a complete description of the package. |
| history.py:141,1140,1668 | Parses dated authorities and maintains append-only versioned OPERATIONAL bars, quality checks and three-year decision views. |
| adapter.py:177,238,408 | Freezes/version-hashes operational inputs, invokes the unchanged pure engine after finality, returns qualified candidates or abstentions. |
| cards.py:246,454,561,617 | Produces Phase 1-constrained paper recommendation cards, records decisions and manual instructions; refuses broker submission. |
| exit_alerts.py:46,171,227,263 | Applies approved methodology lifecycle to supplied confirmed fills/closes and records exact manual exit/protection alerts. |
| consolidations.py:139,144 | Checks authority-predicted consolidation quantity against broker holdings and records/freeze-reconciles basis/cash-in-lieu. |
| ibkr_history.py:73,127,330 | Provides read-only IBKR daily history and a raw probe, with account checks, recorded repeat reads and exact conversion. |
| shadow.py:75,178,358 | Runs the optional 17:30 Sydney shadow workflow, records abstentions/cards and exposes read-only cards. |
| shadow_record.py:1 | Appends/fsyncs hash-chained shadow observations separately from trade records. |
| authority_attestations.py:146,305,532 | Verifies/appends consecutive authority-validity attestations and explicitly pinned catch-up ranges. |
| continuity.py:111,212,232 | Verifies independently pinned DS continuity evidence and restriction-only successor membership. |
| membership_scope.py:1 | Validates explicit immutable active membership; provides no unverified raw-universe fallback. |

### Normal startup with the flag false or true

Checked starting facts: default_strategies lists fifteen legacy Strategy objects (runtime:111–128), including the old SwingStrategy, **not** AuthoritativeSwingEngine. The stored key swing is retired (`src/qat/config.py:18`); runtime skips its configured deployment (:837) and StrategyEngine.deploy independently refuses it (`src/qat/domain/strategies/engine.py:141`). It remains research/history material, not the methodology implementation.

Runtime imports CardService and Phase3ShadowRunner (:99–100), but **does not directly construct an actionable CardService**. recommendation_service defaults to none (:513) and is not supplied by build_demo's return (:973–1005). With phase3_shadow_enabled false (config:57), the conditional at runtime:967–971 constructs/registers no shadow runner. `src/qat/presentation/main_window.py:119–129` passes no service to the cards panel; `cards_panel.py:52` displays “No finalised operational recommendation cards loaded.” Thus the default normal path supplies no actionable methodology recommendations.

With the flag true, runtime:968 builds the shadow runner and registers it last. App:114 starts the graph. Settings validation (`src/qat/config.py:77–96`) requires non-demo IBKR paper Recommend mode and explicit operational/authority directories; liquidity values must be all supplied or all absent. It does not certify the contents or correctness of any file.

The runner needs these inputs before useful output:

- A separate outside-Git OPERATIONAL root for history, raw observations, quality audit, card events, card order reservations, managed-position records, authority attestations and shadow records (OP/shadow.py:180–183,331–338; cards.py:270–273). Namespace/research separation is enforced by the HistoryStore, not a licence to use a research root.
- An authority directory containing calendar.json, membership.json, halts.jsonl and actions.json, matching **all four** configured DS-approved SHA-256 values. They must be non-fixtures, valid through the relevant session, cover required history and the next open, and pass a second hash read during loading (shadow.py:113–168,185–200).
- A current attestation chain where fixed authority validity has expired. Catch-up continuity requires independently pinned approval and hash, optional paired membership-successor file/hash, and audit evidence where the approved record requires it (`config.py:64–68`; OP/continuity.py:212–227; authority_attestations.py:305,412). These are conditional evidence requirements, not permission to invent or advance a ledger.
- The current continuity implementation has a **specific MFG restriction boundary**: after 30 October, a verified successor is required; from 2 November it removes the approved MFG entry (continuity.py:20–21,256–272). It is not a generic full-index rebalance updater. Today's December eligibility cannot be inferred from four base hashes alone.
- Complete required IBKR history and current stable/final bars; available account equity/cash; exact configured costs; and an operator-configured, non-provisional liquidity profile. Absent liquidity yields no qualified sized setup (shadow.py:170–176,309–325; AS/sizing.py:267; T-AS/test_sizing.py:151).

The loop considers ASX trading days from 17:30 until 20:00 Sydney and retries incomplete source work in five-minute intervals (shadow.py:358–380). It uses a read-only historical client, filters request-margin data, freezes accepted bars, blocks symbols pending revision review, evaluates the adapter and appends abstentions. If candidates exist, it constructs CardService **inside run_once** (shadow.py:331), publishes sized cards and appends shadow card observations (:339–341). The service is not exposed as recommendation_service. The main window passes no service and sets read_only true; the panel omits approval/decline controls (main_window.py:119–129; cards_panel.py:121–142).

Normal flag-enabled startup therefore can show **shadow cards**, not action-enabled recommendations. Qualification, authority freshness, available balances and risk can still leave it empty or a card quantity blocked. Actual current configuration, authorities, history contents or cards are **not established from the repository**.

The runner does not instantiate ExitAlertService or feed it live fills/completed closes. Its shadow observations do not implement the full hypothetical replay lifecycle promised in Phase 3 step 5. Tests pin default-off/read-only wiring (`tests/presentation/test_shadow_wiring.py:11,16`), but do not prove a current real operational run.

## (b) Phase 3 status: implementation is distinct from authorisation

The original plan at `docs/phase-3-recommend-mode-integration-plan.md:3–54` is a document-freeze record. Later implementation exists; its old “not authorised yet” labels must not be silently treated as current code inventory. Equally, a merged implementation is not evidence that DS authorised its use.

| Plan step | Built at 28c1983? Commits/evidence | Located DS-authorisation record and limit |
|---|---|---|
| 1 operational contract | **Document complete.** fd852daf8950f4af3d0fbe43f2ffdad05662f106, 8 October; later intent/source/price amendments. | Plan:9–16 calls it operator-frozen; spec:3,62–77 records the frozen contract and 13 October rulings. INTENT.md:3 records DS acceptance on 10 October. This authorises no implementation or trading by itself. |
| 2 three-year store | **Built engineering boundary**, 2de343c496eda2642c214af5e855c3a571adf963, 9 October; 4e2f309 retry/finality and ff6e393 split/halt hardening; 8988903 exact derived volume; 82104a0 price ruling. Later ac97137 and October fixes add the real read-only source. Real current completeness is unestablished. | docs/phase-3-step2-history.md:3–6 explicitly records operator authorisation on 9 October for steps 2–3 only. Source-basis approval is in phase-3-split-factor-source-proposal.md:3; it expressly grants no connection/backfill. |
| 3 pure-engine adapter | **Built**, 666a3dfd3e9490c6a38a2105bc6a5d8569e002cc, 9 October; same later data/price fixes. | The same explicit steps 2–3 record; phase-3-step3-adapter.md:3–5 limits that stage to an offline adapter. Actual external operational authority use needs separate permission/evidence. |
| 4 cards/risk/OMS | **Partially built in a revised advisory form.** 0f414d7 records the capability stop; 8f7aee0f597947983a34b0b64897feceb2277cb2 adds fail-closed auction intent; 2c1dd79949e9250b05c59611d5830ac69899c71e, 10 October, adds cards/alerts; c33de63 records intent; 82104a0 applies rulings. No executable card-to-OMS transmission exists. | phase-3-step4-capability-review.md:3 records conditional DS authorisation on 9 October and the stop. INTENT.md:3–12 and advisory-cards.md:10–13 record the accepted target/temporary advisory deviation. **Separate authorisation for the resumed advisory code build is not established from the repository** by these records; neither that build nor the accepted intent proves broker-use authorisation. |
| 5 full shadow lifecycle | **Partial observations implemented, full plan not complete.** ac971373c4450fa326b6ea7bcfcb15cc6aa1cca4, 21 October, adds read-only source/runner; a024bec/f1ea586 revision handling; d8cbdcc attestations; b111437 actions coverage; bc90f63 continuity. No runtime hypothetical entry-to-terminal replay, permanent backup/read-access implementation established. | advisory-cards.md:66–67 says the full lifecycle remains step 5. The attestation design is a review proposal (PHASE3_AUTHORITY_ATTESTATION_DESIGN_2026-10-23.md:3). **Authorisation not established from the repository** for completion/use of full step 5; code/embedded DS hash checks do not supply the missing instruction. |
| 6 paper integration review/rehearsal | **Not established as completed for authoritative card trades.** Fake-adapter and panel tests exist. Tracked October legacy-book unwind rehearsals concern closing prior holdings, not a methodology entry/runner lifecycle. | Plan:40–47 requires separate review/rehearsal and real-money decision. phase-3-paper-broker-inventory-and-unwind-draft-2026-10-15.md:3–5 and phase3-close-unwind-rehearsal-2026-10-16.md:1–7 are bounded/draft legacy work. **Authorisation not established from the repository** for a full methodology-card paper rehearsal or release. |

Commits are historical build evidence, not new approval. Historical documents asserting “no production operational client” (step3-adapter.md:13–16; spec:65–67) predate ac97137 and are superseded as **inventory statements** by OP/ibkr_history.py:73 and shadow wiring. The disabled-by-default, read-only restrictions remain real.

This task authorises only this scoping document. It does not renew an old execution permission or promote any plan step to approved.

## (c) Gap to normal Recommend-mode recommendations DS can act on

### Two routes are architecturally different

The existing intended integration is stated in `docs/phase-3-recommend-mode-integration-spec.md:8–37,130–136`: versioned operational snapshot → pure engine → qualified candidate → separate Phase 1 hand-off → DS decision → OMS. AS/engine.py has no UI, broker, scheduler or live Strategy protocol.

A default_strategies wrapper would instead put it in the tick-driven StrategyEngine, using FeatureSnapshot/pandas/fundamentals and legacy regime eligibility, then SignalEvent → bridge → RiskEngine sizing. That loses none of these differences merely by naming its strategy authoritative_swing. It would need a separately specified adapter and must not bypass completed bars, exact evidence, card expiry or methodology sizing. It is not the design's intended shortcut.

### Data and authorities: code exists, usable inputs are not established

Three complete calendar years of finalized daily history are required (OP/history.py:1041–1045,1668–1712; AS/resistance.py:176). It is more than the generic runtime's roughly 300-bar WarmStart. The operational IBKR client now exists: ibkr_history.py:127–161 opens a read-only connection, verifies the exact configured account before requests, requests four years of one-day TRADES with all-hours data, and retains two observations. Its finality interpretation is matching observations plus time/quality gates, not an independently observed exchange guarantee in this review. Four years provide request margin; the required decision window remains three years. Its conversion/finality gates are at :174–324. Tests include T-OP/test_ibkr_history_client.py:108,136,149,222,231,271,279,287.

IBKR is the sole primary source; Yahoo cross-checks cannot substitute. Raw and split-only representations, exact action ratios, receipt/source hashes, calendar sessions, finality and the post-split volume embargo must remain. OP/adapter.py:408 enforces finality/expiry and qualified-only output; its later split handling follows docs/phase-3-step3-adapter.md:49–58. No claim of current history availability, data permissions, finality reliability or current source correctness follows from the existence of that client.

The four dated authorities, daily validity/attestation evidence and December membership successor must be explicitly approved and usable. A source returning data does not extend reference validity. Today's root/files/hashes/liquidity values and any catch-up approval were not read. Providing these is a separate DS decision/access task. Scaling a controlled ten-symbol scope to the full current ASX 200 would require explicit scope/authority and source-capacity review.

### Display/action service and durable session ownership

For actionable cards, normal runtime would need an explicitly owned current CardService, source/session scheduling and a panel bound to that service. The existing runner discards the local service after publishing and deliberately supplies a read-only panel. A usable path must reconstruct status, evidence, expiry and prior dispositions across restart, revoke on accepted corrections, preserve all cards/abstentions and avoid presenting yesterday's read-only objects as currently actionable. Existing tests at T-OP/test_recommendation_cards.py:137,157,185,197,221,238,250,290 and tests/presentation/test_recommendation_cards_panel.py:100,110,134,168 pin portions, not a complete normal-start lifecycle.

### How approval could become an order — and why it cannot today

CardService._size (cards.py:311–452) does not call edge-based RiskEngine.evaluate_order. It starts from fixed one-percent modeled stop-risk sizing, then applies current Phase 1 cash cap, broker ceiling, reduce-only regime scalar, foreign-holding refusal, governor, portfolio checker, stop budget and cost rail. Approve (:561–615) reads fresh paper equity/cash, re-sizes and requires explicit reconfirmation if quantity/risk changed. It requires a named operator, reserves a deterministic CardOrderStore intent with strategy authoritative_swing (:586–599), and appends approval/whole-exit-plan evidence.

That reservation is **not** registration in OMS._orders or a broker acknowledgement. CardService.submit (:617–624) always raises TransmissionDisabled, including if the constant were toggled. OMS.sign_off refuses opening_auction_limit at OMS:1665–1671; both IB translators refuse it (`src/qat/data/broker/ib_translate.py:131,216`). A DAY/GTC limit or ordinary market order is not the frozen next-open-only limit. A flag flip or manual call to the usual submit path cannot safely implement the missing semantics.

Restoring QAT execution would need a reviewed exact auction/session/limit capability, no-after-open eligibility, deterministic durable identity, Phase 1 risk/halt and explicit DS sign-off, lost-ack/reconnect/partial-fill handling, and proof that the Gateway preset cannot alter the intent. It must preserve fixed-risk sizing rather than accidentally re-running edge/Kelly sizing and replacing the card quantity. Existing fail-closed tests are `tests/safety/test_phase3_auction_contract.py:1`; current card tests prove no transmission, not auction capability.

### Attribution and exits

A reserved card ID does not attribute a manually entered TWS order. OMS execution publication uses a known order's strategy, otherwise none (OMS:2345–2355); bridge._on_fill records that attribution (:1333). A manual fill must not be matched to a card by symbol/price/time alone. A reviewed mapping must prove card approval, account/conId, app/broker/permanent/execution identities, actual filled quantities and the associated exit plan, persist it across restart, and refuse ambiguity.

This matters immediately: bridge:1610 exempts authoritative_swing entries from the generic time stop, and `src/qat/domain/oms/position_view.py:175` suppresses its warning. Unattributed manual orders receive neither assurance; they remain under the generic backstop. Correctly attributed orders lose that backstop, so the methodology's ten-session management must actually run. `tests/safety/test_legacy_swing_retirement.py:200–236` pins this distinction.

ExitAlertService produces **instructions**, not protection. It needs approved card identity plus supplied confirmed fills/holdings (OP/exit_alerts.py:171–225), target fills (:227), final closes and indicators (:263–318), action/halts and broker reconciliation. It is not wired to the runtime fill bus or daily scheduler. Its initial alerts are a banked stop/OCA +1R target and independent runner stop. It records breakeven/trailing and one next-open due exit while protection remains. Real broker orders must be separately identified and verified; a text alert or local saved plan does not establish their existence.

The pure entry reducer requires the submitted whole quantity at once (AS/lifecycle.py:219), and ExitAlertService verifies the approved holding before calling it (:173–182). Incremental/partial auction fills and late commission/receipt delivery need a reviewed bridge into that full-position lifecycle, not an invented quantity adjustment or an unprotected interval. Cancel/replace must retain Phase 4 target-first release, captured-stop recovery, ownership/OCA and halt distinctions. Multiple due triggers must never produce duplicate sales; pending/declined/unanswered actions must leave known protection.

### Size and regime

There are several size owners already: the pure fixed-risk/cost/liquidity quantity; CardService's cash/reserve, broker ceiling, regime and portfolio reductions; fresh approval-time sizing; and, in a future OMS route, final send-time checks. Current max_order_pct_of_cash defaults to ten percent (`src/qat/config.py:300`), applied by cards.py:333–339 and separately by ordinary OMS:619–654. D2 needs one transparent final approved quantity and an audit of each reduction, not removal of the cap on the theory that it masks C18/A29. A proposed route must prevent both bypass and unintended double reduction.

The pure engine does **not** gate on a regime label: analysis_regime is stored in evidence, not used for qualification/size (AS/engine.py:176,370). T-AS/test_engine.py:168–194 explicitly asserts bull/bear output invariance. But CardService **does** read RiskEngine.regime_scalar and can reduce quantity (cards.py:344–347). Hence C31/A26's launch label can affect actionable size even though it cannot change the pure setup. Legacy regime mass gating would be a further behavioral addition if default_strategies were used. DS needs to distinguish strategy evidence, permitted Phase 1 reductions and optional context. FRED/fundamentals/news do not become approved methodology signals merely by appearing nearby (docs/phase-3-card-path-contributions-2026-10-21.md:10–20).

## (d) Specification conformance

### Classification boundary

**TESTED AGAINST THE SPECIFICATION** below means an assertion independently checks the stated methodology property; it does not establish statistical edge, live wiring or all possible implementations. **TESTED AGAINST THE CODE ONLY** means tests pin a later numeric interpretation, reference implementation or engineering choice which the methodology itself does not specify. Those choices can be legitimate under the frozen Phase 2 specification, but must not be presented as verbatim requirements of M.

**NOT IMPLEMENTED** is scoped to the named end-to-end capability, even where a pure helper exists. **DIFFERS** identifies an alternative/narrowing/addition, not an automatic instruction to “fix” it. The methodology itself gives alternatives and contains an intrabar breakout versus wait-for-close tension. Later DS-frozen Phase 2/3 choices and I-8 must be kept distinct from M.

| Methodology rule and source | Current implementation and test evidence | Classification / limit |
|---|---|---|
| Liquid large-company shares, ASX 200 or S&P 500 examples; avoid penny illiquidity (M:35–37) | Dated membership and active scope: OP/history.py:209; membership_scope.py:1; continuity.py:238. Capacity uses preceding twenty verified share/dollar-volume medians, AS/sizing.py:192–235; T-AS/test_sizing.py:83,94,106,115. | **TESTED AGAINST THE CODE ONLY** for liquidity thresholds/universe mechanics: M supplies no participation coefficient or penny-price cutoff. Current ASX-only scope is supported by later I-8; no short/US trading inferred. |
| Daily trend chart, EMA20/EMA50 ribbon (M:49–51) | AS/indicators.py:26; ema_pullback.py:94–115; T-AS/test_ema_pullback.py:174,182 and test_indicators.py:52. | **TESTED AGAINST THE SPECIFICATION** for using the named daily averages/trend in the continuation/pullback rules; five-session rising threshold and seeding are additional code-pinned definitions. Double-bottom reversal does not require daily EMA20 above EMA50 (T-AS/test_double_bottom.py:221). |
| Daily and four-hour chart alternatives, 30–60 minute daily review (M:95,99) | Operational source is daily; engine builds daily/weekly bars. No four-hour authoritative route or review-time guarantee located. | **NOT IMPLEMENTED** for a four-hour alternative/review-time guarantee; daily is the deliberately selected route. |
| Buy support/EMA pullback with bullish rejection (M:63,227) | AS/ema_pullback.py:132–180; T-AS/test_ema_pullback.py:143,153,164 assert missing touch/bullish recovery fails. | **TESTED AGAINST THE SPECIFICATION** for touch and bullish recovery. |
| Exact rejection-tail/strong-trend definition (M:223–227 is qualitative) | Lower wick at least twice body, upper-third close, EMA20 above EMA50 and rising: ema_pullback.py:94–180; tests :102,111,122,174,182. | **TESTED AGAINST THE CODE ONLY** — M does not specify these exact numerical conditions. |
| Bull-flag pole, low-volume downward flag, breakout (M:151–155) | AS/bull_flag.py:205–274,276; tests/test_bull_flag.py:119,129,172,195,205,217. Flag high is the price barrier; five-session pole/three-to-eight flag and retracement bounds are frozen definitions. | **TESTED AGAINST THE CODE ONLY** for exact geometry/length thresholds; flat slope is accepted (:231; test :158), broader than literal downward slope. |
| Bull-flag breakout at the exact moment versus wait for daily close (M:155 and :243) | Completed-bar breakout, followed by next-open instruction; bull_flag.py:267; BT/swing_fills.py:1. Tests/test_bull_flag.py:217 and T-OP/test_operational_adapter.py finality tests. | **DIFFERS** from literal intrabar entry; follows M's later wait-for-close rule and frozen Phase 2/3 next-open choice. DS must retain the resolved choice explicitly. |
| Bull-flag stop below flag low (M:157) | Flag invalidation: bull_flag.py:312–354; raw stop placed a tick below invalidation: AS/engine.py:43–62. T-AS/test_bull_flag.py:227–234, test_engine.py:214. | **TESTED AGAINST THE SPECIFICATION** for structural floor and lower stop; exact tick conversion is additional execution policy. |
| Double bottom and decisive neckline breakout (M:191–197) | AS/double_bottom.py:164–234,310–352; T-AS/test_double_bottom.py:104,173,183 test completed first breakout. | **TESTED AGAINST THE SPECIFICATION** for paired-low/neckline breakout; not an intrabar execution guarantee. |
| Double-bottom spacing, two-percent similarity, depth, confirmation and expiry | AS/double_bottom.py:69–123,218–234; tests :122,132,141,150,160,193,201,234. | **TESTED AGAINST THE CODE ONLY** — these exact thresholds are not stated in M. |
| Double-bottom stop below Bottom 2 (M:197) | Candidate structural invalidation and AS/engine.py:52–62 raw stop; T-AS/test_double_bottom.py:104 and test_engine.py:214 pin evidence/conversion. | **TESTED AGAINST THE SPECIFICATION** for structural direction; future broker execution remains unwired. |
| High breakout volume for flag/double bottom (M:239) | AS/bull_flag.py:279 and double_bottom.py:168 set 1.5 times prior twenty-session mean; raw-volume evidence excludes current baseline. T-AS/test_bull_flag.py:139–155; test_double_bottom.py:210. | **TESTED AGAINST THE CODE ONLY** for the numeric meaning of “high”; no 1.5 multiplier appears in M. Split windows are an acknowledged limitation, operationally embargoed. |
| Check weekly chart first; refuse if crashing (M:241) | All patterns use completed weekly filter; EMA implementation :194–224 rejects only when close below EMA20 **and** EMA20 below EMA50. Tests/test_ema_pullback.py:195,205; test_indicators.py:77,92,122. | **TESTED AGAINST THE CODE ONLY** for “crashing” and fifty-week sufficiency; M does not specify that Boolean threshold. |
| Fully closed candle before execution; EMA entry next open (M:227,243) | Pure as-of prefix AS/engine.py:155–166,192–214; lifecycle.py:217; OP/adapter.py:408. T-AS/test_ema_pullback.py:213, test_engine.py:234; T-OP finality/expiry tests. | **TESTED AGAINST THE SPECIFICATION** for pure/adapter timing and future-data exclusion. Actual next-open-only QAT execution is separately **NOT IMPLEMENTED**. |
| Stop just below support/EMA (M:79,229) | Structural invalidation → previous raw tick in AS/engine.py:52–62; EMA candidate ema_pullback.py:243–268. T-AS/test_ema_pullback.py:225; test_engine.py:214. | **DIFFERS** in the exact EMA case: it uses the lower of signal low and EMA20, then one raw tick below, not simply a tick below the EMA line. The below-support property is tested; M does not specify this lower-of-two refinement. |
| Risk no more than one to two percent; size from entry-stop distance (M:77,263–279) | AS/sizing.py:145–181 fixes one percent, chooses largest whole quantity within modeled total risk, then capacity/cash can reduce. T-AS/test_sizing.py:57; T-OP/test_recommendation_cards.py:66–80 asserts risk no more than 1,000 for the 100,000 fixture and excludes the edge sizer; tests/domain/backtester/test_swing_reference_parity.py:30,55 uses independent one-percent arithmetic. | **TESTED AGAINST THE SPECIFICATION** for modeled one-percent ceiling and fixed-fractional sizing. Tests do not guarantee realised gap loss or a selected risk of exactly one percent. |
| Include brokerage; do not move stop closer to fit larger size (M:333–335) | AS/sizing.py:117–142 includes entry/stop-exit charges and impact; quantity changes, structural stop does not. Tests/test_sizing.py:57,115; test_engine.py:214. | **TESTED AGAINST THE SPECIFICATION** for costs/structural-stop preservation; exact impact model is a later code-defined assumption. |
| Aggregate open risk below five to six percent (M:337) | Phase 1 governor aggregate cap via OP/cards.py:382–401; governor.py:322; config.py:519. tests/safety/test_portfolio_governor.py:171,189; card test suite exercises Phase 1 constraints. | **TESTED AGAINST THE SPECIFICATION** for the existing aggregate-risk rail in isolation; full methodology broker portfolio behavior is not established. |
| Entry limit; protective bracket at entry/fill; GTC; prefer stop-market (M:359–389) | Card intent cards.py:588–599; alert plan exit_alerts.py:187–224; translator/OMS refuse the opening-auction intent. T-OP/test_exit_alerts.py:51; tests/safety/test_phase3_auction_contract.py:1. | **NOT IMPLEMENTED** end to end for QAT card execution/protection. Tests pin advisory intent and refusal, not a placed methodology bracket. |
| “Guaranteed” stop / exact maximum loss (M:79,319,399) | Cost budget is modeled; BT/swing_fills.py models adverse fills and integration reports include gap losses beyond planned one percent (tests/integration/test_authoritative_swing_engineering_replay.py:77). | **NOT IMPLEMENTED** as a guarantee. No reviewed code can treat a risk estimate or alert as guaranteed execution. |
| Sell at resistance; minimum two-R target with clear resistance path (M:65,421,493–495) | AS/resistance.py:176–240 and engine.py:85–125 constrain entry so a two-R path clears the zone; tests/test_resistance.py:116,123,142,151 and test_engine.py:197. | **TESTED AGAINST THE SPECIFICATION** for the two-R clearance check; it is **not** a resting whole-position two-R profit order. |
| Whole-position two-R/three-R profit-target examples (M:447–463) | Lifecycle instead banks half at one R, leaving a runner; lifecycle.py:226–256. test_lifecycle.py:84–108. | **DIFFERS** from this alternative; implements the later combined partial-profit alternative. Choice must remain explicit, not claim all alternatives at once. |
| Never lower live stop; do not activate trail immediately (M:411,513–517,583) | lifecycle.py:293–313 breakeven after target, :385–389 ratchets only on later completed closes; test_lifecycle.py:191,210,327. | **TESTED AGAINST THE SPECIFICATION** in the pure lifecycle; live broker amend/protection verification remains missing. |
| Fixed-dollar/percentage and EMA20 manual trailing alternatives (M:527–571) | No selectable authoritative implementations of those alternatives; current lifecycle selects two-ATR trailing. | **NOT IMPLEMENTED** as alternative modes; no instruction to add them without a new DS choice. |
| ATR14, two- or three-ATR trail (M:599–619) | indicators.py:47; lifecycle.py:387–389 selects two ATR below highest high, constrained upward. test_indicators.py:66; test_lifecycle.py:210. | **TESTED AGAINST THE SPECIFICATION** for the selected two-ATR alternative and ratchet; three-ATR choice is not implemented. |
| Half at one R, remaining half breakeven then ATR runner (M:627–681) | lifecycle.py:228–256,293–313; exit_alerts.py:183,187–224. test_lifecycle.py:84,191 and T-OP/test_exit_alerts.py:46,51,100 assert target/half/breakeven. | **TESTED AGAINST THE SPECIFICATION** for the pure/advisory combined lifecycle. Odd-share rounding up and full-tick target rounding are later DS rules; not live order management. |
| Few days to several weeks (M:7); no exact maximum specified | lifecycle.py:382 imposes ten completed sessions then next-open exit; test_lifecycle.py:268–280. Generic thirty-day backstop exempts only attributed authoritative entries. | **DIFFERS** by adding a precise ten-session maximum; this has separate operator support in R18's Q2 holding condition, not a literal ten-session rule in M. |
| Earnings/sector/news mentioned as drivers (M:97) | They are not authoritative pattern qualifiers. INTENT.md:22–29 permits earnings as reduce-only risk and sourced reference authorities; contribution report :10–20 leaves context roles to DS. | **NOT IMPLEMENTED** as methodology signal inputs; mentioning a driver is not a frozen executable rule or authority to add a score. |
| Claimed five-to-fifteen-percent targets, reduced stress/cost, and profitable win-rate examples (M:17–21,469–483,627–629) | No strategy-return validation/promotion result; closure says unvalidated. | **NOT IMPLEMENTED** as demonstrated properties; these are aspirations/examples, not tested guarantees. |

The later frozen specification at `docs/superpowers/specs/2026-10-01-phase-2-authoritative-swing-strategy-design.md:197–257,270–347,368–511` supplies precise weekly/volume/pattern/resistance/sizing choices. A test can be specification-based against **that** approved refinement while still being code-only relative to the more general methodology in M. The classification above deliberately preserves that distinction. A complete conformance sign-off would need a DS-approved mapping of ambiguous alternatives and independent example/negative/boundary oracles; matching code to itself or getting green aggregate CI is insufficient.

### METHOD_INADEQUATE and operational use

`docs/phase-2-closure.md:3–32` closes promotion because no candidate inference procedure met every mandatory size cap. The final aligned-block Holm candidate passed all 28 one-sided confidence-size cells but failed six family-size cells with exactly one true null: upper limits 6.04–6.19% exceeded the fixed 6.00% cap. The confidence gate's worst upper limit was 3.19% versus 3.25%. It is not permissible to retrofit the method/thresholds after seeing those results.

No promotion development/validation/holdout strategy outcomes were opened. This is a **method-audit failure, not a strategy profitability test**. The strategy has neither demonstrated an edge nor been shown to fail. Engineering engine, replay, accounting/artifact tests and Phase 1 safety work remain useful; dormant security groundwork is not promotion approval. Every operational recommendation must keep the unvalidated/no-edge label (closure:34–48).

Closure permits future Recommend use only through explicitly approved human/Phase 1 boundaries, paper default; it grants no present real-money or autonomous release. Reopening promotion requires a separately versioned blinded protocol and an economic effect chosen before feasibility/outcome use. Shadow observations must not be repurposed to pick that effect or retrospectively claim validation. The raw-volume split limitation is recorded at closure:81; the operational post-split embargo mitigates new-card windows, not a revision of old research conclusions.

## (e) R18 — principal strategy and path to an order

R18 (`docs/audit/2026-09-design-recovery/18-original-intent-architecture.md:10–18,31–65,103–121`) requires swing first/principal, based on DS's methodology; other strategies are future possibilities, not necessarily forbidden. It places validated data/features/regime/matrix before strategy-informed AI recommendation, risk controls, manual or autonomous fulfilment of the same recommendation, OMS sign-off, broker protection, reconciliation/audit and consent before strategy shifts. It records ten working days initially and sixty only after machinery is proven. Its unknowns include the exact AI role and live-trading design (:69–99).

Today's pure methodology engine and later operational contract meet important pieces: deterministic strategy-specific evidence, structural protection intent, fixed-risk sizing, explicit source quality/chronology and human-facing explanation. Phase 1 supplies real OMS/risk/reconciliation/halt infrastructure. The old swing's retirement prevents passing its EMA20/EMA50 strategy off as the methodology.

The normal app misses the principal-strategy outcome: authoritative_swing has no actionable default integration, and QAT does not place/manage a card-approved trade. Shadow is not fulfilment. The existing AI service is not connected as a creator/confirmer of authoritative cards; automatic regime activation and pure-engine regime independence are different designs. Central validation/features in R18 are not established merely by the unused FeatureEvent pipeline (re-baseline C1/C10). Generic Yahoo/legacy feed paths also do not satisfy the operational IBKR-only contract by proximity.

Later explicit DS decisions constrain how R18 may be realised. INTENT.md:7–35 now makes individual DS approval/whole-trade QAT management the target, defers autonomy, requires paper first/no edge claims/Phase 1 controls and narrows to ASX. Its I-6 exceptions cannot be widened by interpreting R18's older diagram. The roles of AI and regime in D2 should be reconciled explicitly with DS; neither silently add them as setup qualifiers nor silently discard their intended role. Sixty sessions is not authorised by making the strategy principal.

## (f) Trading/broker behavior that activation would change

This is a boundary inventory for a future change list, not a list of files authorised to edit now. Some boundaries already have defensive code; activating new callers still changes behavior.

| Boundary / current source | What would change or need an explicit retained contract |
|---|---|
| Runtime scheduling and panel — runtime:967; shadow.py:358; main_window.py:119 | Off/read-only observation becomes a normal current, actionable service; service lifetime, restart status and error visibility need ownership. |
| Historical broker traffic — OP/ibkr_history.py:127–208 | Enabled operation makes extra read-only connections and repeated four-year requests for the selected scope, with account/pacing/finality failures. No claim that arbitrary scope/pacing is operationally approved. |
| Filesystem/authorities — history.py:1140; authority_attestations.py:305; continuity.py:238 | Normal runs create/append operational history, card/shadow/position/identity records and depend on pinned authority currency. Scope/continuity changes must not invent membership or repair evidence. |
| Pure setup activation — AS/engine.py:168 | The three methodology patterns begin generating operational candidates instead of dormant/fixture-only evidence. Exact numeric refinements and alternative choices remain binding. |
| Recommendation risk — OP/cards.py:311–452 | Fixed-risk/capacity quantity passes real account/portfolio/halt/cost gates; C18/A29 cash cap and broker ceiling can bind. Preserve final quantity/risk and reconfirmation; avoid edge-sizer substitution or double regime/cash reduction. |
| Regime/AI/context — AS/engine.py:176; cards.py:344 | Pure qualification stays regime-independent unless DS changes the declared strategy. Existing Phase 1 regime reductions can affect size; R18 AI/context roles need an explicit decision. |
| Entry ownership — cards.py:586; OMS.card_orders; OMS:1649 | Reserved intent would become durable, uniquely signed OMS transmission. Must retain operator attribution, card/session/hash identity, correction revocation and lost-ack idempotency. |
| Auction capability — cards.py:617; OMS:1665; ib_translate.py:131,216 | A current refusal would become a verified next-open-only, at-or-below-limit broker operation. Ordinary GTC/DAY substitution, timed cancellation or enabling auto is a strategy change, not an equivalent implementation. |
| Fill and attribution — OMS:2345; bridge:1333 | Correlate actual receipts/partial fills to approved card/order and persist authoritative_swing attribution. Manual TWS buys currently arrive unmatched; do not relabel historical records heuristically. |
| Initial/partial protection — exit_alerts.py:171; AS/lifecycle.py:219 | Instructions would become verified broker stops/OCA target/runner orders. Partial entries, OCA residuals, changing holdings and gaps need explicit safe treatment, not full-fill assumptions. |
| Runner/exit management — exit_alerts.py:227,263; lifecycle.py:343 | Due alerts would become target fills, breakeven/upward-only amendments and one close/time-stop exit. Retain old protection while waiting; prove one sell per share under competing fills, no-response, decline and halt. |
| Existing cancel/recovery controls — re-baseline C28; OMS:713,1234,1734; IB:2268 | New order/exit flows encounter target-first cancellation, current holding/session checks, captured restoration and selective halt exceptions. No blanket halt bypass for “methodology safety.” |
| **P4-08** — OMS:1577,2917; IB:2633; review phase4-p408-rejected-status-1f36631.md:49 | A rejected-but-broker-live buy is excluded from has_live_buy and pending exposure. Halt initially blocks normal action, but reset without terminal broker evidence can expose duplicate entry/headroom. Cards also use pending_orders (cards.py:359). A new source must account for that unresolved live intent before reapproval; do not assume a rejected label proves dead or silently fix P4-08 in D2. |
| **Retired old swing** — config.py:18; strategies/engine.py:141; gate.py:128 | Keep stored swing attribution/research intact and live retirement enforced. Enabling authoritative_swing must not reactivate, rename or aggregate the old strategy's evidence. DS chooses what other live strategies, if any, coexist with the principal one. |
| **A35 exemption** — bridge:1610; position_view.py:175 | Correct attribution removes the generic backstop/warning. This is safe only with functioning methodology ten-session lifecycle/protection; manually placed unattributed orders remain on the backstop. |
| **C9b shutdown** — app.py:112–122; orchestrator.py:36–50; shadow.py:104 | More scheduled/read/write/fill work makes absent ordered teardown consequential. No app stop_all caller exists, and partial startup leaves its running flag false. Define cleanup/reporting and receipt recovery rather than assuming “shutdown normally” proves it. |
| Records and promotion separation — OP/shadow_record.py; cards.py:104; BT/swing_dataset.py | Preserve every card/disposition/revocation and hypothetical versus actual fills, backups and review access; none becomes sealed promotion evidence or demonstrated edge. |
| Paper/live/autonomy boundary — config.py:77; cards.py:256–259; INTENT.md | Retain paper Recommend/human sign-off. A real-money or autonomous variant requires additional explicit approval and design; it is not included in “operational principal.” |

P4-08 is a recorded existing defect/risk interaction, not a claim that this documentation fixes it. The full review's R4–R6 readers explain how status filtering loses committed exposure. Any future readiness decision must explicitly resolve or bound it before a methodology entry rehearsal.

## (g) Candidate routes and recommendation

All four routes require a concrete DS-approved change list. Under the Phase 5 rule (`docs/audit/2026-09-design-recovery/23-remediation-sequence.md`, Phase 5/7), a trading-behavior change is observed in **Phase 7 paper sessions**. A source-only review, green fixture tests or read-only shadow observation cannot substitute for that. No route is started here.

| Route | Change and prerequisites / DS decisions | Safety effect and specification tests needed | Observation |
|---|---|---|---|
| 1. Approved shadow recording/readiness only | Use the existing disabled-by-default runner with separately approved roots, current pinned authorities/continuity, liquidity and read-only source scope. Complete durable card/abstention/correction and hypothetical lifecycle/backup review without enabling actions. | Lowest immediate execution exposure; still broker reads and operational writes. Test finality, three-year coverage, active scope, stale/missing authorities, split embargo, revisions, deterministic cards, no order/approval capability, restart and permanent-record integrity. Does not meet I-1 or make DS-actionable trading recommendations. | Independent shadow/read-only evidence first if DS approves; any later trading activation still requires Phase 7 paper observation. |
| 2. Action-enabled advisory cards with manual TWS entry | Own/expose CardService and approvals in normal Recommend startup, retaining submit refusal. DS must expressly accept continued temporary I-1 deviation and decide manual execution/attribution/exit responsibilities; source/authority/liquidity readiness as above. | DS sees sized evidence and fresh-risk reconfirmation, but manual entries bypass QAT transmission identity and automated whole-plan protection. Need independent spec examples, expiry/revocation/restart tests, manual identity ambiguity/partial fills and broker-proof-of-protection/exit rehearsal. Do not label manual TWS fills authoritative merely because a card was approved. | Phase 7 paper sessions must observe DS action, exact manual order/attribution/protection and later lifecycle. Not a safe “just enable buttons” shortcut. |
| 3. Existing operational cards architecture, QAT fulfilment through Phase 1 — **recommended target** | Preserve pure engine and data isolation; build the missing verified auction/session/limit and durable OMS hand-off, exact card/receipt attribution, partial-fill/exit-plan integration and full records. DS chooses D2, frozen interpretations/universe, final risk overlays, whole-exit-plan approval semantics, AI/regime roles and readiness treatment of P4-08/C9b. No real-money or auto permission implied. | Meets I-1 while retaining explicit per-order DS authority and Phase 1 controls. Required tests: independent methodology examples/negatives plus exact open-only expiry/limit/no-substitute behavior, send-time risk/approval, lost acknowledgement/reconnect/restart/idempotency, rejected-but-live intent, partial receipts/commissions, two-half protection/OCA, target/runner/time-stop/halt/correction races, shutdown recovery and no autonomy. | One behavior change at a time; reviewed fixture evidence first, then supervised Phase 7 paper entry-to-flat lifecycle with actual receipts, protection and reconciled records. Stop/review uncertain state; do not infer readiness from a single successful order. |
| 4. Wrap/register in legacy default_strategies | A new Strategy adapter would translate snapshots/signals, wire completed history/timing and risk/attribution, and decide regime gates, size ownership, other strategies and AI role. Cannot insert AuthoritativeSwingEngine directly. DS must approve a changed architecture and account for Phase 2/3 contract changes. | Greatest semantic drift: tick/timeframe, Yahoo/generic buffers, regime eligibility, edge sizing and ordinary order types can differ from methodology. Needs full operational-card-equivalent specification tests and parity proof against frozen exact engine, plus all execution lifecycle tests in route 3. | Separately reviewed strategy/architecture behavior change, observed in Phase 7. Existing legacy backtests or old swing results do not establish parity. |

**Recommendation:** route 3 is the target because it restores DS's explicit QAT placement/management intent while preserving the existing pure engine and operational evidence architecture. Route 1 is an appropriate separately approved prerequisite/readiness activity, not a substitute for that target. Route 2 is a bounded temporary deviation only if DS chooses it with attribution/protection responsibilities made explicit. Route 4 would recreate an integration already designed around cards and introduce avoidable semantic decisions.

## Decisions DS would need to make

1. Confirm that “live principal” means operational **paper Recommend** use first; real-money and autonomous operation remain separate.
2. Select the target route and any temporary manual-TWS deviation, with its end condition. Confirm whether other strategies may coexist and what principal means in presentation/order priority.
3. Adopt an explicit conformance mapping: daily completed bars/next-open limit, exact numeric pattern/weekly/volume interpretations, selected half-at-one-R/two-ATR lifecycle and ten-session maximum. Decide any alternative before modifying code.
4. Approve the operational universe and individually pinned, maintained authorities, source scope, history/backfill access, continuity/catch-up evidence and liquidity model. None was inspected or approved by this task.
5. Decide how the one-percent methodology size, cost/volume capacity and Phase 1 cash/regime/portfolio reductions determine the final approved quantity. Retain all safety controls pending that decision.
6. Resolve the AI/regime/context role relative to R18 and later I-6; no new signal factor or presumed edge by proximity.
7. Approve the exact next-open broker capability work and identity contract; decide how partial fills, lost acknowledgements and manual orders are attributed without heuristic adoption.
8. Confirm the scope of entry approval for all later protection/exit management, and what needs fresh approval. Specify safe protection while actions are pending/declined/unanswered or the account is halted.
9. Decide the prerequisite handling of rejected-but-live P4-08 intent and missing ordered shutdown/recovery, with separate bounded changes where necessary.
10. Authorise completion of the full shadow/actual lifecycle, permanent retention/backups/read-only review and any Phase 3 step 5/6 work not already evidenced.
11. Approve a concrete Phase 7 paper observation protocol and stop criteria after implementation/specification review. Do not treat this document, source existence or historical unwind work as that approval.

## Not established from the repository

- Actual effective settings, private OPERATIONAL roots, authority hashes/content/currency, catch-up approval, audit evidence, usable liquidity assumptions or current December membership.
- Whether complete real history exists for the intended scope, its licensed/access scope, current finality/corporate-action reliability, or present broker/source availability.
- Separate resumed advisory-build authorisation beyond the conditional step-4 record, completion/use authorisation for the full step-5 lifecycle, or a completed authorised methodology-card step-6 paper rehearsal.
- Real next-open-only limit capability under the Gateway preset; any filled methodology card order, verified partial-entry protection or completed live methodology exit lifecycle.
- A durable trusted attribution path from manually placed TWS orders to approved cards; the reserved card UUID alone does not prove that relationship.
- Whether current P4-08 uncertain orders exist, whether resetting would be safe, or actual shutdown data loss/cleanup state. No live account/records were examined.
- DS's final conformance choices, full-index versus bounded scope, size/AI/regime policy, other-strategy coexistence and release decisions.
- Full permanent backup/read-only review implementation and hypothetical entry-to-terminal shadow wiring meeting every original step-5 requirement.
- Profitability, economic edge, guaranteed fills/maximum losses or statistical validation. METHOD_INADEQUATE leaves strategy outcomes unvalidated and sealed under the closed protocol.
- Individual CI node outcomes or current dynamic behavior; this review ran no tests, app, script, broker operation or external research.

This commit contains only the requested scoping review and the single dated wiki-index entry. No follow-on work is begun.
