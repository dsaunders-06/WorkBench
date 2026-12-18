# Phase 4 code changes P4-02 to P4-05

18 December 2026. Base `437ae763e7151632fb65365bc83234780af238a1`, branch codex/phase4-code. DS authorized the four changes and their tests. The initial main-checkout HEAD and status matched; origin work/qat-restart-20261211 remained aca77dfe656d0bb7967022019cda1f739a31ac53. Only the ten permitted paths were eligible. No project script or QAT session was run. Broker calls in tests terminate at offline fakes. No build, signing, installation or push.

## Changes and safety effects

References marked “before” refer to 437ae76; “after” refer to the resulting worktree.

| Item | Before | After and faithful diff summary | Safety effect |
|---|---|---|---|
| P4-02 | oms.py:4679–4681 enters orphan cancellation loop after existing gate and fresh flatness evidence. | src/qat/domain/oms/oms.py:4680–4686 inserts tripped check before each cancellation; ERROR names symbol and all divergence leg IDs; break stops the batch. Existing detection, duplicate-stop observation, logging/quarantine and allow_orphan_cancel/settings/client gate are intact. | Pre-existing halt or execution hold prevents cancellation; halt between legs prevents subsequent cancellation. |
| P4-03 | monitor.py:443–449 resolves resting stop then calls modify_order. | src/qat/domain/corporate_actions/monitor.py:446–455 reads getattr(self.oms, "kill_switch", None), checks non-None/tripped, logs WARNING in the SHADOW message shape with current and adjusted stop, and returns before modification. | Act-mode stop remains untouched while halted. Missing kill_switch is treated as clear for compatibility with minimal callers. Default mode remains shadow. |
| P4-04 | config.py:228 accepts any integer client ID. | src/qat/config.py:230–238 adds an after model validator rejecting <=0 with the supplied explanation. Existing binding model_copy path remains intact at shifted ib_adapter.py:2090 (before :2077). tests/data/broker/test_ib_open_orders.py:437 alone uses Settings.model_copy(_settings(), update={"ibkr_client_id": 0}); existing _settings() builds real ASX/DUQ200898 Settings with valid default 1 and _env_file=None. | Normal Settings construction cannot silently activate client-0 binding. Explicit scoped route retains its validator-bypassing copy. |
| P4-05 | ib_adapter.py:2285–2286 cancels every group leg; :2300–2301 retries survivors; no last-moment halt predicate. | src/qat/data/broker/ib_adapter.py:237–247 introduces CancelRefusedWhileHaltedError with order_id and sent_leg_ids plus descriptive message. Constructor :295 defaults optional predicate to None. :2268–2274 setter and check read predicate; :2306–2310 checks immediately before each group send and records sent native IDs; :2324–2327 checks immediately before each retry and records retry send. Exception bypasses optimistic cancelled status. | Halt arriving during lookup or awaited survivor evidence stops any further cancellation and preserves caller-visible partial-send evidence. Existing adapter clients with no predicate keep their prior behavior. Minimal __new__ fixtures are supported by getattr(..., None). |
| P4-05 runtime wiring | runtime.py:553 creates KillSwitch; :560 resolves broker. | src/qat/presentation/runtime.py:306–310 defines the small wiring function; :567 invokes it after both objects exist. A callable setter receives lambda: kill_switch.tripped. | Each check reads current switch state. OMS constructor does not install a guard. Standalone script-created OMS instances retain their previous behavior. |

The generic OMS exit transaction remains intact: its release catch at oms.py:906 returns False, sign-off :1958–1967 rejects and invokes captured-stop recovery; recovery :1316–1345 restores captured stop through its recovery-ID exemption. The new test injects the new cancellation error at the broker seam and observes rejected exit plus one transmitted captured stop. No implementation changes to that path.

The optional halt predicate is used only in generic IBAdapter.cancel_order. cancel_selected_orders/cancel_selected_stop, modify_order, place_order and manual binding contain no new predicate check. GTC renewal uses its existing explicit plan/operator approval. A tracked scripts search found no setter call; the only production setter invocation is runtime wiring. The unchanged Instruction 1 pins confirm selected cancellation, binding and GTC renewal still operate under their approved rules.

The orphan guard is placed after the unchanged allow flag, flatness and duplicate checks so the reporting and quarantine sequence is preserved. It executes inside the loop to re-evaluate a halt before each send. The original resting_order_cancel_enabled=False is unchanged. Corporate action mode still defaults shadow.

## New regression tests

tests/safety/test_phase4_code_changes.py has 16 collected instances.

| Test line | Cases | Result and boundary |
|---|---|---|
| :25 test_orphan_sweep_retains_detection_but_refuses_halted_cancels | clear, manual, execution | Each still reports and quarantines a flat orphan. Clear cancels; both halted variants send none and ERROR names symbol/ID. Execution variant explicitly checks reset_blocking_reason. |
| :52 test_corporate_stop_repricing_respects_halt | clear, halted | Real refresh/assessment in act mode. Clear calls existing modification; halted modifies nothing and WARNING includes 72.68/36.34. |
| :65 test_normal_settings_refuse_nonpositive_client_id | 0, -1 | ValidationError names manual binding risk. |
| :71 test_normal_settings_accept_positive_client_id | 1, 99 | Values accepted. |
| :75 test_scoped_binding_can_copy_client_zero_without_validation | 1 | Real Settings.model_copy preserves scoped client 0. Existing client-zero callback test continues to pass with its sole allowed line change. |
| :93 test_adapter_stops_before_each_group_cancel | first, after first | True initially sends none; turning true after one send sends only first leg. Specific error exposes order and exact sent IDs; status stays transmitted. |
| :111 test_adapter_refuses_survivor_retry_when_halt_arrives | 1 | Awaited survivor result flips halt; initial two sends remain, no retry occurs and error lists both legs. |
| :133 test_adapter_without_guard_preserves_group_cancel | 1 | Both group legs cancelled and status becomes cancelled. |
| :141 test_exit_guard_refusal_rejects_exit_and_restores_captured_stop | 1 | Broker fake raises exact new error during real OMS exit transaction, simulates disappearance of OCA protection. Real recovery transmits only captured stop at 90 and exit is rejected. |
| :164 test_runtime_wiring_reads_current_kill_switch | 1 | Directly tests runtime wiring function against real adapter plus fake cancel client; trip after wiring refuses send, reset permits same order. No new runtime build infrastructure introduced. |

The runtime predicate is tested through the permitted direct wiring function seam. Existing runtime construction tests run in the full suite. No new test is claimed to start a broker connection or prove live Gateway behavior. The test file was written before implementation, with old behavior inspected at the exact triggers. Expected failing pre-change runs were not executed because DS's stop-on-any-test-failure instruction takes precedence over the local TDD workflow.

## CE-078 patching facts

Patches and injected fakes can bypass the boundary whose behavior a test name appears to cover. This record distinguishes that coverage rather than assuming an end-to-end broker proof.

| Existing test seam | What is replaced and why the approved changes preserve it |
|---|---|
| tests/domain/oms/test_resting_order_reconciliation.py:141–167 and :183–206 | Replaces OMS.check_resting_orders with a recording _scan to test startup and settings-enabled dispatch. This bypasses the added loop guard, but those tests assert dispatch rather than cancellation. Other module cases call the real scanner, including existing clear-switch cancellation :240–252 and the new halt cases. |
| tests/safety/test_reconciliation_adoption.py:180–216 | Replaces the resting scan with an exception to ensure a mismatch event is still published. New cancellation code is bypassed deliberately; no change to dispatch/event order. |
| tests/domain/oms/test_an_autonomous_exit_cancels_its_legs.py:154–234 | Replaces fake broker.cancel_order to model OCA disappearance and pending cancellation. New guard is in real IBAdapter.cancel_order; these fake-broker scenarios keep their modeled acknowledgements. Real OMS release guards remain intact. New tests separately pin the real adapter group/retry boundaries. |
| tests/safety/test_exit_recovery.py:859–884, :1085–1104 | Fake broker cancellation is replaced to trip after final cancel or insert a replacement stop. These guard the existing OMS release/recovery transaction, which was not edited. New broker-specific error is separately injected by the new recovery test. |
| tests/safety/test_exit_recovery.py:1160–1408 | Open-order/session/position reads are patched to model timeouts/reconnect and stale evidence. Existing synchronization boundaries and OMS capture/release remain unchanged; no default predicate is installed in their standalone adapters/OMS. |
| tests/safety/test_exit_recovery.py:1487–1504 | _release_protective_legs and _capture_exit_plan are patched and recovery is observed for capture failure. New changes do not alter that path; this test does not exercise the new IB cancel predicate. |
| tests/data/broker/test_ib_adapter.py:485–515 | _known_order and _legs_still_working are patched to force reconnect/session failure before first cancel or retry. Existing session guard order is preserved and checked before the new predicate. |
| tests/data/broker/test_ib_open_orders.py:151–214, :264–281, :367 onwards | Uses minimal __new__ adapter and fake order queries, scoped owner and wire snapshots. The new predicate defaults absent for these fixtures. Only :437 changes to model_copy for the explicit scoped binding fixture, preserving values. |
| tests/data/broker/test_ib_gtc_renewal.py:35–54 and tests/safety/test_phase4_halt_policy_pins.py:94–118 | Renewal fixture replaces modify_order and broker reads. The new predicate is not attached to amendment, selected cancellation or binding; this seam continues to test renewal approvals and confirmation. |
| tests/domain/corporate_actions/test_monitor.py:35–95 and related share-delivery/unsupported tests | Fake broker records modification; some lightweight OMS objects omit kill_switch. getattr fallback is intentional; real monitor branch is exercised with actual halt in new test. Quantity-only extension is outside P4-03's _place change. |
| tests/safety/test_phase4_code_changes.py:111–130 | New test replaces only survivor read to flip a halt during awaited evidence. This isolates the retry boundary while exercising real cancellation method and predicate. |

No source patch changes the five existing source modules' behavior outside their allowed item. Existing tests outside the one allowed binding-fixture line are unedited. The preceding Instruction 1 pins remain byte-identical.

## Settings-window finding

src/qat/presentation/settings.py exposes broker selection but has no ibkr_client_id editor or save entry. _on_save_clicked (:1239–1288) writes its listed updates directly without constructing or validating candidate Settings. The only client-ID use in this screen is reading the existing ID plus the connection-test offset (:179–189). Consequently this screen cannot save a newly entered 0 for this field, and it has no field-specific validation-error message to show. The new reason is raised when normal Settings is constructed. A previously externally stored invalid value fails that construction before a normal Settings window can be built. Gap recorded: Settings-screen Save does not validate the full Settings object or surface this reason for an existing externally invalid client ID. The screen was not changed or launched.

## Commands and results

Read-only interpreter `C:\Users\mailm\.codex\worktrees\install-8de7141-20261217\development\.venv\Scripts\python.exe`, Python 3.12.10; worktree `C:\Users\mailm\.codex\worktrees\phase4-code\development`. Outside-sandbox commands use shell-local PYTHONPATH=<worktree>\src, PYTHONDONTWRITEBYTECODE=1, empty/unset PYTEST_ADDOPTS, default Windows TEMP/TMP, and worktree-local Ruff/Black/mypy cache paths. No --basetemp, environment installation or upgrade. Import check printed worktree src\qat\__init__.py and install-worktree .venv as sys.prefix.

The project's tasks.py:36–39 includes mypy over src. The required check here ran on all five changed source modules. Ruff/Black apply to changed Python files; Markdown was checked with git diff --check.

In the following exact argument records, python is the full interpreter above invoked with PowerShell &.

- Baseline: `python -m pytest -q tests/domain/oms/test_resting_order_reconciliation.py tests/domain/corporate_actions tests/data/broker/test_ib_open_orders.py tests/domain/oms/test_an_autonomous_exit_cancels_its_legs.py tests/safety/test_exit_recovery.py` — 213 passed in 16.49s.
- `python -m ruff check src/qat/domain/oms/oms.py src/qat/domain/corporate_actions/monitor.py src/qat/config.py src/qat/data/broker/ib_adapter.py src/qat/presentation/runtime.py tests/safety/test_phase4_code_changes.py tests/data/broker/test_ib_open_orders.py` — All checks passed, exit 0.
- Same seven paths with `python -m black --check` — 7 files would be left unchanged, exit 0.
- `python -m mypy src/qat/domain/oms/oms.py src/qat/domain/corporate_actions/monitor.py src/qat/config.py src/qat/data/broker/ib_adapter.py src/qat/presentation/runtime.py` — Success: no issues found in 5 source files. Existing unused config-section note for pyqtgraph/qasync/yfinance.data, exit 0.
- `python -m pytest -q tests/safety/test_phase4_code_changes.py tests/domain/oms/test_resting_order_reconciliation.py tests/domain/corporate_actions tests/data/broker/test_ib_open_orders.py tests/domain/oms/test_an_autonomous_exit_cancels_its_legs.py tests/safety/test_exit_recovery.py tests/safety/test_phase4_halt_policy_pins.py` — 236 passed in 16.77s (213 baseline, 16 new, 7 prior pins), zero failures/skips.
- `python -m pytest -q -rfE -p no:randomly` — 5139 passed, 24 skipped, 1120 warnings in 1214.04s (0:20:14), exit 0. Expected 5123+16=5139 passes, 24 skips, zero failures. No flag fallback required.

### Lint/format edits and scope

The original attempt stopped at Ruff F401. This continuation makes exactly one lint correction: tests/safety/test_phase4_code_changes.py:6 changes `from unittest.mock import AsyncMock, Mock` to `from unittest.mock import Mock`. No automatic Ruff fixer or additional Black formatting was run in this continuation. Earlier authorized preparation formatted only the new test file with Black, leaving the six other Python files untouched by formatting, and import-order checking reported no fixes. The binding test still has exactly one line changed (one insertion/one deletion at :437). During review drafting, one redundant blank line at the new review's EOF was removed after git diff --check identified it; this touched only the new document.

Precommit scope verification includes only the ten authorized paths. The existing broker test has precisely one inserted and one removed line; no other existing test was changed. The full run emitted 1120 warnings (coroutine/resource, pandas/NumPy deprecation, and one HMM divide warning); it reported no test failures. No edits were made in response to warnings.
