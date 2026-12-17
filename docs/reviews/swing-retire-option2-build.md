# Option 2 build — legacy swing retirement and A35

Decision: Checkpoint B D2, 17 December 2026. Local branch
`codex/swing-retire-option2`, based on
`12e5696831b9bad0824139d050a10b8854cec700`. No integration or push.

## Before

The following expected and measured values matched before the worktree was
created.

| Check | Expected | Measured |
| --- | --- | --- |
| Development HEAD | `12e5696831b9bad0824139d050a10b8854cec700` | Same |
| Development branch | `work/qat-restart-20261211` | Same |
| Remote branch | `9ace007812db44e8b4077af903c18e5f9f472eab` | Same |
| Development porcelain status | Four untracked entries below | Exact match |

```
?? .claude/
?? docs/ds-offline-review-2026-12-12/
?? docs/qat-offline-acceptance-matrix-2026-12-11.md
?? docs/qat-watchdog-integration-review-2026-12-12.md
```

The build uses a separate worktree and its own virtual environment. The
wiki index was read before planning. The existing stored strategy key
`swing` and its algorithm remain intact. No migration was written.

## Implementation by file

| File | Change |
| --- | --- |
| `src/qat/config.py` | Constant naming the retired strategy. |
| `src/qat/domain/strategies/swing.py` | Research status in the docstring and the single shared `strategy_display_name` function. Strategy name, parameters and signals remain unchanged. |
| `src/qat/presentation/runtime.py` | Startup logs an ERROR and skips retired deployment names, deploys remaining valid names, and excludes retired names from the promoted-strategy diagnostic. |
| `src/qat/domain/strategies/engine.py` | Direct deployments of retired names are refused and logged at ERROR. Direct construction continues to serve research. |
| `src/qat/domain/autonomy/gate.py` | Refuses a retired strategy's orders in auto mode for both sides. The optional keyword-only simulated-broker argument is explicit and validated. Effective live promotion lists exclude retired names. |
| `src/qat/domain/backtester/replay_session.py` | Passes the replay's own `SimulatedBroker` to its gate. Its constructor creates that broker and cannot accept an injected broker. The broker also serves the replay's OMS. |
| `src/qat/presentation/workbench.py` | Shows a friendly label with the original name in combo item data, preserves research runs, blocks direct deployment and disables the deploy control for legacy swing, including after changing selection. The advisory note uses the display label. Explicit NumPy array conversion fixes an existing mypy return-type diagnostic in the chart-date helper. |
| `src/qat/presentation/settings.py` | Omits retired strategies from the promotion choices. |
| `src/qat/preflight.py` | Reports retired deployment/promotion names and evaluates effective promotions using the existing severity scheme. |
| `src/qat/domain/performance/scorecard.py` | Retired strategies are historical, ineligible and unpromoted. Only trades with the exact assessed strategy key contribute to its scorecard. Raw keys remain intact. |
| `src/qat/domain/performance/reports.py` | Historical strategy display labels in the Markdown report and opened-position descriptions. Raw grouping keys stay intact. |
| `src/qat/presentation/performance.py` | Historical verdict and strategy display labels in the scorecard and closed trades table. |
| `src/qat/presentation/advisory_account.py` | Excludes the retired strategy from the configured live strategy verdict candidates. |
| `src/qat/presentation/main_window.py` | Banner names only the effective promoted strategies. |
| `src/qat/domain/oms/signal_bridge.py` | Sole-deployed fallback cannot return a retired name. Existing attribution is preserved. The generic time stop exempts precisely `authoritative_swing`, remains at its configured threshold for all other entries, and logs BACKSTOP. |
| `src/qat/domain/oms/position_view.py` | Suppresses the generic time-stop note for the exact authoritative attribution and supplies a display-only strategy label for the exit-distance tooltip. |
| `wiki/architecture.md`, `wiki/index.md` | Records the decision, rationale, replay boundary, and generic backstop in plain English. |

### Additional presentation display-only allowance

These files are outside the original source list and changed under DS's
display-label permission only.

| File | Reason |
| --- | --- |
| `src/qat/presentation/blotter.py` | Order strategy column and historical “proposed by swing” reason display use the shared label. Order and journal values are unchanged. |
| `src/qat/presentation/symbol_verdict.py` | Render strategy names in the human-facing rule descriptions through the shared function. The `StrategyRules.strategy` field retains its original key. |
| `src/qat/presentation/dashboard.py` | Exit-distance cell tooltip includes the recorded strategy's display label, preserving the status/blocker notes. |
| `src/qat/presentation/regime_monitor.py` | Render strategy names in permission and probability-mass explanatory text through the shared function. |

No settings field, environment setting or runtime constructor argument can
activate the retired strategy in production. The single source caller
passing `research_broker` is ReplaySession. The gate rejects any non-simulated
broker supplied to that argument.

### Preflight severity

A retired configured name warrants WARN so it remains visible, whether
the mode is recommend or there are other valid promotions. When auto mode
has no remaining effective promotions, the existing empty-autonomous-list
FAIL also applies. If a valid name remains, the existing auto autonomy OK
still applies to that list. Recommend retains its existing WARN. This uses
the same severity criteria as before retirement.

## Step 2 — test-first record

On the unmodified parent, the new regression file
`tests/safety/test_legacy_swing_retirement.py` and untouched
`tests/domain/backtester/test_replay_session.py` were run using pytest with
Qt offscreen and an isolated null keyring. Exit 1: **20 failed, 4 passed**
(23 warnings, 8.83 s). The table records the failing assertion or error
reported before implementation.

| Behaviour | New test name | Failing output |
| --- | --- | --- |
| 1 | `test_startup_refuses_retired_name_but_deploys_other_valid_names` | `assert ['swing', 'breakout'] == ['breakout']` |
| 2 | `test_direct_live_engine_deploy_refuses_legacy_swing` | `assert ['breakout', 'swing'] == ['breakout']` |
| 3 | `test_legacy_workbench_backtest_and_walk_forward_are_research_only` | `assert not True` — deploy button remained enabled after the successful research runs. |
| 4 | `test_gate_without_research_permission_refuses_swing_in_auto[buy]` | `AssertionError: assert not True` — all autonomy preconditions met. |
| 4 | `test_gate_without_research_permission_refuses_swing_in_auto[sell]` | `AssertionError: assert not True` — risk-reducing exit allowed. |
| 4 | `test_runtime_gate_refuses_configured_legacy_auto_permission` | `AssertionError: assert 'retired' in 'bhp.ax has no price at all this session, so there is nothing current to size against - absent, not stale'` |
| 4 | `test_promotion_choices_exclude_legacy` | `AssertionError: assert 'swing' not in ['trend_following', 'momentum', 'can_slim', 'growth', 'value', 'garp', ...]` |
| 4 | `test_preflight_reports_retired_names_and_effective_autonomy[auto-swing-Status.FAIL]` | `assert False` — no FAIL naming retired swing. |
| 4 | `test_preflight_reports_retired_names_and_effective_autonomy[auto-swing,breakout-Status.WARN]` | `assert False` — no WARN naming retired swing. |
| 4 | `test_preflight_reports_retired_names_and_effective_autonomy[recommend-swing-Status.WARN]` | `assert False` — no WARN naming retired swing. |
| 5 | `test_legacy_scorecard_is_historical_and_never_qualifies_another_strategy` | `AssertionError: assert not True` — the legacy scorecard showed currently promoted. |
| 5 | `test_report_labels_historical_strategy_without_mutating_key` | `AssertionError: assert 'Legacy swing (research only)' in ...` — absent from Markdown. |
| 6 | `test_stale_legacy_deployment_does_not_attribute_unknown_entries` | `AssertionError: assert 'swing' is None` |
| 7 | `test_generic_time_stop_excludes_methodology_only_at_threshold[authoritative_swing]` | `AssertionError: Expected mock to not have been awaited. Awaited 1 times.` |
| 7 | `test_generic_time_stop_excludes_methodology_only_at_threshold[breakout]` | `assert 'backstop' in ...` — order fired as expected, generic log lacked the backstop label. |
| 7 | `test_generic_time_stop_excludes_methodology_only_at_threshold[swing]` | `assert 'backstop' in ...` |
| 7 | `test_generic_time_stop_excludes_methodology_only_at_threshold[None]` | `assert 'backstop' in ...` |
| 8 | `test_replay_explicitly_grants_only_its_simulated_broker_permission` | `assert [None] == [<qat.data.broker.simulated_broker.SimulatedBroker object ...>]` |
| 8 | `test_research_permission_refuses_non_simulated_broker` | `TypeError: AutonomyGate.__init__() got an unexpected keyword argument 'research_broker'` |
| Display | `test_blotter_displays_legacy_label_without_changing_order` | `AssertionError: assert 'swing' == 'Legacy swing (research only)'` |

All four unmodified replay-session tests passed on the baseline and after
the change. In particular, `test_a_signal_becomes_an_order_at_the_broker`
still uses the original SwingStrategy and produces an order at its simulated
broker. The other three tests pin daily bars, end-of-series advance, and
warm buffers. No separate injected-broker case is applicable because
ReplaySession has no such constructor parameter. The new non-simulated
broker argument test nevertheless covers explicit gate rejection.

The first focused run after the change passed 343 cases, including the
20 new cases and the untouched replay tests. One end-to-end fixture failed
because the replacement breakout's risk distance was too narrow for the
unchanged transaction cost rail. Its synthetic history was adjusted to give
the genuine breakout sufficient risk distance while remaining close to the
mock quote. All three tests in that file subsequently passed.

### Existing fixture changes

The following files use a permitted strategy in place of ordinary active
legacy fixtures. Every existing assertion retains its purpose.

- `tests/domain/autonomy/test_absent_price_refusal.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/presentation/test_execution_banner_halt.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/presentation/test_feed_down_banner.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/presentation/test_execution_mode_ui.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/test_preflight.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/presentation/test_no_strategy_banner.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/safety/test_autonomy_gate.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/safety/test_autonomous_executor.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/safety/test_manual_close_end_to_end.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/safety/test_promotion_evidence_gate.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/safety/test_pending_orders_are_retried.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/safety/test_promotion_evidence_enforced.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/presentation/test_symbol_verdict.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/test_m136_symbol_verdict.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/presentation/test_settings_strategy_picker.py` — growth for ordinary choices; exact set and count now assert 14 permitted strategies.
- `tests/presentation/test_regime_down_banner.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/domain/performance/test_scorecard_and_reports.py` — growth in place of swing in ordinary promotion, deployment or evaluation fixtures.
- `tests/presentation/test_regime_monitor_levels.py` — momentum, with low-vol probability in place of sideways to preserve the tested mass.
- `tests/presentation/test_regime_matrix_panel.py` — momentum as the ordinary deployed fixture.
- `tests/safety/test_unattended_end_to_end.py` — breakout, with higher-volume breakout history and unchanged real order/journal assertions.
- `tests/safety/test_broker_side_fills.py` — growth for fallback attribution; explicitly attributed historical swing rows remain swing.
- `tests/safety/test_entry_strategy_attribution.py` — growth for fallback and recovery, retaining the originally attributed VRTX swing record and its preservation assertion.
- `tests/presentation/test_performance_levels.py` — growth for ordinary performance verdict tests.
- `tests/presentation/test_blotter_reasons_and_levels.py` — existing proposal reasons assert the new display name, retaining the full reason text assertions.

## Step 3 — manual TWS card order

**Conditional entry, no automatic authoritative attribution.** A card approval
reserves an order with strategy `authoritative_swing` in the separate
CardOrderStore (`src/qat/operational/cards.py:270, :561–599`). The card
submit method explicitly disables transmission (`:617–623`); manual TWS
placement does not create that OMS order identity.

The OMS fill watch set comprises tracked quantities, OMS orders, entry
hints, pending fill deliveries and holds
(`src/qat/domain/oms/oms.py:3691–3732`). An entirely new manual card buy may
not initially be in that set. IBAdapter returns no fills for an empty watch
set and filters executions to watched symbols
(`src/qat/data/broker/ib_adapter.py:1027–1030, :1055–1062`). A managed
holding can become watched through startup adoption. If the broker buy is
available and successfully absorbed, OMS emits an OrderFilledEvent containing
`strategy=order.strategy if order is not None else None`
(`src/qat/domain/oms/oms.py:2345–2355`). A new position entry copies
that event strategy (`src/qat/domain/oms/signal_bridge.py:1305–1341`).
With no matched order its strategy is None. An existing attributed entry
keeps its attribution. On restart, the sole-deployed fallback may resolve
an unknown entry to a sole non-retired configured strategy
(`src/qat/domain/oms/signal_bridge.py:698–739, :1056–1069`).
The card's reservation supplies no attribution to that path.

The generic time stop checks recorded entries and exempts exactly
`authoritative_swing`
(`src/qat/domain/oms/signal_bridge.py:1598–1626`). If the manual fill
is absorbed and remains unattributed, the backstop can see it and still
applies. If no entry was captured, it skips that symbol. A missing-entry
startup restoration also does not invent a buy or an opening time
(`src/qat/domain/oms/signal_bridge.py:951–954, :1004–1008`).
Thus neither card approval alone nor placing the instructed order by hand
guarantees the methodology-specific exclusion. No operational code was
changed for this finding.

## Step 4 — CI verification

Python 3.12.10; ib_async 2.1.0. All tools run from the worktree's own
virtual environment with Qt offscreen for pytest. The normal live
runtime, broker, keyring and live QAT data were untouched. Independent
read-only review found the stale promoted names in a refusal message and
misleading preflight wording for retired-only auto mode. Both were
corrected. It confirmed the explicit replay boundary and the exact
time-stop exclusion.

| CI step | Exit code |
| --- | --- |
| `pip install -e ".[dev]"` | 0 |
| `ruff check .` | 0 |
| `black --check .` | 0 |
| `mypy src` | 0 |
| `bandit -q -r src` | 0 |
| `python -m pytest -q` | 0 |

A first complete run, started before the ordinary live fixtures were switched, reported 90 failed, 5006 passed, 24 skipped. After the fixture changes a complete run reported 4 failed, 5092 passed, 24 skipped (exit 1). All four failures were proposals rendered from a legacy journal reason when the associated order had no strategy field. The final display-only correction labels the exact proposal phrase without depending on that field. The Blotter, new retirement and unchanged replay-session tests then reported 50 passed (exit 0).

Final pytest counts: **5096 passed, 0 failed, 24 skipped, 1120 warnings**, 428.74 seconds (7:08). Exit 0. All six CI steps passed. The warnings include dependency deprecations, the HMM collapsed-state test, and existing coroutine warnings in broker adapter tests.
