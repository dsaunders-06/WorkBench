# Independent watchdog source review

**Reviewer:** Watchdog Source Review, independent Codex reviewer.
**Commit checked:** `d5882d2a8447046dbaddd5e9ef5a27b4544d868e`.
**Comparison commit:** `6d032931331be77de69d208f284ba1e6388b3f28`.

Filed from the read-only offline reviewer report in the QAT development chat.

- The source invoked watchdog restoration from normal reconciliation, before the holdings check, and could restore a watchdog-origin plan after restart through the captured-stop recovery exemption. The proposed integration needed a separate DS activation decision.
- Cached holding quantities could authorize a stop against a holding that was already flat. The approved entry, current account and contract, and manual or foreign-order quarantine required stronger verification.
- An offline in-memory probe showed the assessment could accept one Phase 1 stop plus two OCA sell targets. It also used total order quantity as evidence of remaining protection when the remaining quantity was zero or unknown.
- The corporate-action check hashed the authority and reopened the file for parsing. The bytes used by the warning needed to match the DS pin.
- The source removed the existing approved in-place GTC renewal API while the comparison commit still contained its probe. Integration needed to preserve existing approval and confirmation checks.
- A shared open-order request probe on the comparison commit reproduced a late completion being accepted as the completion of the next request.

The review used local source and broker doubles. Watchdog activation and operational verification remained open.
