# Phase 4 instruction 1 — halt codes and halt-policy pins

18 December 2026. DS approval “Approve as recommended” covers change-list items P4-01, P4-06 and P4-07. Source pin `1a39f6ace5c8cecd27ceac6cf5c136c0e168b8cb`; existing local full suite 5111 passed, 24 skipped. The source tree is identical to aca77df (GitHub Actions run 49964373941). This is characterization of existing behavior. No changes to production source and no broker operations. All broker actions in these tests terminate in the existing offline fakes or adapter mocks. No QAT session or project script was invoked as a command.

## New tests and behavior pinned

The path letters refer to [Phase 4 cancel-path review](phase4-cancel-paths-c0dcbc9.md). P4-01 is an error-classification decision and has no cancellation path letter. Each parameterized instance is named separately below. Source line references are at 1a39f6a.

| Test (node, file:line) | Change-list item | Path | Actual behavior pinned | Production source |
|---|---|---|---|---|
| test_phase4_halt_code_replay.py:22 test_order_scoped_tif_preset_notice_halts | P4-01 | — | Scoped 10349 returns HALT (four of seven historical trips). | src/qat/data/broker/ib_errors.py:129–150, particularly :150 |
| test_phase4_halt_code_replay.py:27 test_order_scoped_already_cancelled_leg_rejects | P4-01 | — | Scoped 10148 returns REJECT (three of seven trips; M172). | ib_errors.py:67–92, :148–149 |
| test_phase4_halt_code_replay.py:33 test_unscoped_historical_codes_are_ignored[10349] | P4-01 | — | Unscoped 10349 returns IGNORE. | ib_errors.py:129–145 |
| test_phase4_halt_code_replay.py:33 test_unscoped_historical_codes_are_ignored[10148] | P4-01 | — | Unscoped 10148 returns IGNORE. | ib_errors.py:129–145 |
| test_phase4_halt_code_replay.py:38 test_tif_preset_notice_is_in_neither_benign_set | P4-01 | — | 10349 is absent from both benign sets. | ib_errors.py:92, :126 |
| test_phase4_halt_policy_pins.py:45 test_confirmed_manual_binding_preserves_halt[halt] | P4-06 | E | A confirmed account-wide binding reaches the broker call once. The manual halt and its reason survive, no cancellation is sent, authorization and confirmation are journalled. | src/qat/domain/oms/oms.py:4466–4474; src/qat/domain/oms/duplicate_stop_resolution.py:623–665, especially :650–654 |
| test_phase4_halt_policy_pins.py:45 test_confirmed_manual_binding_preserves_halt[execution-hold] | P4-06 | E | Same confirmed binding while already tripped by an unverified hold on the alerted symbol. Halt reason, hold value and nonempty reset_blocking_reason remain unchanged. | oms.py:4466–4474; duplicate_stop_resolution.py:623–665; src/qat/domain/risk_engine/kill_switch.py:281–298, :422–454 |
| test_phase4_halt_policy_pins.py:94 test_approved_gtc_renewal_amends_stop_without_kill_switch_input | P4-06 | H | Named operator and exact approved plan hash allow in-place amendment of the same stop, without cancellation; the returned plan confirms a later auto-cancel date and same terms. IBAdapter has no kill-switch input by design. | src/qat/data/broker/ib_adapter.py:1532–1599, especially :1537–1539 and :1567 |
| test_phase4_halt_policy_pins.py:122 test_captured_stop_restoration_proceeds_with_unverified_hold | P4-07 | I | A durable captured-stop plan is restored through the real recovery path, which supplies a recovery ID to sign-off. One correct stop transmits and the plan stages working. Halt, reason and unverified hold remain unchanged. | oms.py:910–915, :1234–1354, especially :1316–1345; :1734–1749; :2064 |
| test_phase4_halt_policy_pins.py:145 test_ordinary_protective_rearm_is_refused_with_unverified_hold | P4-07 | K | An ordinary pending protective stop without recovery ID is rejected at sign-off while held. Journal records “kill-switch tripped”; no placement; halt remains. | oms.py:3009–3099, :1734–1749, :4770–4791 |
| test_phase4_halt_policy_pins.py:171 test_selected_protective_cancellation_preserves_unverified_hold | P4-07 | D | Exact selection and different retained stop pass the preflight and reach the broker cancellation call with unverified hold present. Positive confirmation is journalled, retained stop remains and the hold and reset block are unchanged. | oms.py:4476–4495; duplicate_stop_resolution.py:676–799, particularly :756–772; kill_switch.py:281–298 |
| test_phase4_halt_policy_pins.py:192 test_generic_transmitted_order_cancel_calls_broker_while_halted | P4-07 | B | A transmitted order cancellation reaches broker.cancel_order while tripped, returns cancelled and leaves halt unchanged. Public method has no production caller identified in src at this pin. Removal or guarding is a Phase 5 decision. | oms.py:2468–2478 |

### Explicit policy decisions

- DS kept halt-on-unknown on 17 December (Phase 4 item 3). Code 10349 deliberately halts because IBKR overrode the requested time-in-force. M173 (e5b16ca) explicitly sets TIF on every order shape; tests/data/broker/test_every_order_states_its_time_in_force.py:87–102 pin those shapes. Code 10148's M172 reclassification (77d5485) means an already-cancelled leg rejects. Changing either classification requires DS approval.
- P4-06 permits manual binding and approved GTC renewal while halted under their own explicit approvals. The test for renewal uses the existing exact-plan adapter fixture and checks the amendment seam rather than adding a kill-switch dependency to the adapter.
- In all held OMS cases the test actually latches an ExecutionReconciliationHold and asserts reset_blocking_reason is nonempty before acting. Afterwards an exact state snapshot (including copied hold values, reason and reset block) is compared. Claims about broker behavior stop at the offline broker call/adapter seam.
- P4-07 pins current behavior, including the generic direct cancel seam despite no currently traced production caller. No code removal or guarding is proposed here.

The one architecture paragraph was inserted adjacent to the existing selected-stop halt language:

> By DS's decision of 18 December 2026, manual-order binding and approved GTC renewal may also proceed while halted under their own explicit approvals. Neither action clears the halt. These policies are pinned by `tests/safety/test_phase4_halt_policy_pins.py`.

## Environment and step 6 evidence

Worktree `C:\Users\mailm\.codex\worktrees\phase4-tests\development`, branch codex/phase4-tests, clean at the pin before edits. All tool invocations used the existing read-only interpreter `C:\Users\mailm\.codex\worktrees\install-8de7141-20261217\development\.venv\Scripts\python.exe` (Python 3.12.10). Outside-sandbox execution. Shell-only PYTHONPATH was the new worktree's src; PYTHONDONTWRITEBYTECODE=1, PYTEST_ADDOPTS unset (empty, Test-Path False), no --basetemp, inherited actual Windows LOCALAPPDATA and TEMP/TMP, Ruff and Black caches confined to worktree. Interpreter check:

```text
C:\Users\mailm\.codex\worktrees\phase4-tests\development\src\qat\__init__.py
C:\Users\mailm\.codex\worktrees\install-8de7141-20261217\development\.venv
```

From the worktree root, `python` below denotes the full interpreter path above, invoked as PowerShell `& '<full path>'`. Prior to the required checks, the new files were formatted and import ordering checked using `python -m ruff check --select I --fix tests/data/broker/test_phase4_halt_code_replay.py tests/safety/test_phase4_halt_policy_pins.py` (all checks passed) and `python -m black tests/data/broker/test_phase4_halt_code_replay.py tests/safety/test_phase4_halt_policy_pins.py` (1 reformatted, 1 unchanged). Only the two new test files were eligible.

| Exact tool arguments | Result |
|---|---|
| `python -m ruff check tests/data/broker/test_phase4_halt_code_replay.py tests/safety/test_phase4_halt_policy_pins.py` | All checks passed; exit 0 |
| `python -m black --check tests/data/broker/test_phase4_halt_code_replay.py tests/safety/test_phase4_halt_policy_pins.py` | 2 files would be left unchanged; exit 0 |
| `python -m pytest -q tests/data/broker/test_phase4_halt_code_replay.py tests/safety/test_phase4_halt_policy_pins.py` | 12 passed in 19.87s; no failed or skipped; exit 0 |
| `python -m pytest -q -rfE -p no:randomly` | 5123 passed, 24 skipped, 1120 warnings in 928.39s (0:15:28); exit 0 |

N=12, expected full suite 5111+12=5123 passed, 24 skipped, 0 failed. The randomized-plugin disable flag did not require removal. Test warnings were not suppressed and no configuration or source was changed.
