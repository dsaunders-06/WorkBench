# QAT execution-reconciliation integration review

12 December 2026, Australia/Sydney

DS authorized the offline candidate based on `1affbaeb401b2b6e939644494c7b2de966cff9a1` with patch SHA-256 `8194398E3F15E7B6C4BF5061AA69534622FB55A8F8FD8B7E58DED07FAE8F53ED` to proceed to integration review. This record accompanies the local candidate with the two additional pre-integration requirements. Watchdog integration requires a separate review. Re-verify A02 on the exact integrated commit.

## DS override

The normal reset requires fresh `reqExecutions` evidence and a completed position request for an execution-reconciliation hold. The offline override is available when the necessary history is no longer retrievable or the stored hold cannot be decoded. DS reviews an independent source such as the IBKR activity statement and records how it accounts for all affected fills, quantities and positions. The operator supplies a specific DS approval reference, a citation with relevant sections or rows, the SHA-256 of the evidence file and the SHA-256 of the reviewed kill-switch state. Elapsed time leaves the hold active.

Use [the reset script](../scripts/reset_kill_switch.py) first in dry-run mode to read the blocking reason and state fingerprint. An approved override uses `--apply --override-execution-hold history-unavailable` or `--apply --override-execution-hold record-unreadable`, with `--ds-approval-ref`, `--state-sha256`, `--evidence-file`, `--evidence-sha256`, `--evidence-reference` and `--reconciliation-summary`. The named operator must match the configured operator. The mutating operation uses the existing application lock. The override verifies file identity by hash. DS supplies the evidence interpretation and attests that the cited material is independent and sufficient for the whole hold.

The override records a UTC timestamp, unique ID, operator, approval reference, evidence citation and hash, reconciliation summary and prior state hash in `kill_switch_overrides.jsonl` in the configured data directory. It also archives the original bytes of an unreadable record there. The journal entry records authorization and is flushed before the state change. `last_execution_override_id` identifies the latest applied override. A journal write failure leaves the hold in place. A stored applied ID with a missing journal record restores a halt. If the switch file cannot be read even as bytes, restore read access before review so the record can be pinned and archived.

The override removes the approved evidence hold and keeps the kill switch tripped. An unreadable-record override leaves every readable hold in place. An operator must make a separate reset decision after all remaining holds are resolved. The ordinary reset script reports a blocked hold, prints its reason and leaves the state intact. [Operator script tests](../tests/scripts/test_reset_kill_switch.py) · [Expired-history fixture](../tests/data/broker/test_ib_execution_time_authority.py)

## Acceptance and release boundaries

The original candidate's 1,474 offline passes predate the DS override. The revised candidate passed 74 focused tests across timestamp authority, persisted halts, the reset script and the Risk Console. The fixtures include expired execution history, unreadable and partly unreadable state, a missing audit record, stale state and evidence hashes, and failed journalling. The integration review, exact-commit suite and artifact, separately authorized broker evidence and first-launch controls still apply. Trading remains suspended. [First-launch and release checkpoint](phase-1-release-readiness-checkpoint.md)

## Independent review record

**Original candidate reviewer:** Codex reviewer `/root/final_offline_review`. The review for patch `8194398E…53ED` passed 10 focused checks. Its source record is the independent reviewer report in the QAT development chat and its summary in the 12 December offline acceptance matrix.

**DS override reviewer:** Codex reviewer `/root/ds_override_review`. The review identified cases in which an unreadable record could hide an intact hold, and a malformed historical journal row could make the script report an override that a restart would reject. The revised implementation preserves intact holds, protects the unreadable bytes and checks the applied override against the appropriate journal record. The independent recheck passed **81 tests and seven temporary-state probes**, including journal-first ordering when writing the switch state fails. The reviewer found no remaining blocker in the requested offline scope. The full findings and recheck are in the reviewer report in the QAT development chat. This file preserves the result with the commit under review.
