# A02 operator path when a flat symbol is omitted

A completed account position request can omit a flat contract. A02 treats an omitted row as unknown, keeps the durable plan in `exit_recovery.json`, and can trip the kill switch again at startup. The switch is a consequence of the pending plan. Resetting the switch or editing the JSON by hand cannot establish flatness.

1. Keep QAT closed and keep the halt and recovery record intact. Record the symbol, the expected paper account and qualified contract, the plan stage, captured quantity and stop, and the broker identities involved.
2. With separate approval for read-only broker evidence, obtain a completed account-wide open-order request, completed position callbacks and cache, and executions for the qualified contract on the same paper account. Obtain independent broker evidence, such as the activity statement, which reconciles the complete close, quantities and execution IDs. Check for outstanding orders or stops and preserve hashes for the evidence and the unchanged source stores outside Git.
3. If the completed broker response supplies the explicit zero, the normal A02 path can establish flatness when it also has the same-session open-order evidence and the plan's normal recovery checks pass. If the row remains omitted, submit an attributed, hash-pinned repair proposal to DS. The proposal must reconcile the exact plan and entry to the closing fills, prove no working order remains for the contract, and show the intended store changes and rollback. Keep the plan and halt until a specific repair is reviewed and approved.

[`scripts/repair_flat_book.py`](../../scripts/repair_flat_book.py) is the intended route only for its existing incident-specific **whole-book** repair shape. It is not a general per-symbol clearing command. It requires:

- An independent read-only inventory of the exact paper account, with completed positions, account-wide open orders and executions, no nonzero positions in callbacks or cache and an empty account-wide order book.
- A private plan and inventory with explicitly supplied SHA-256 hashes, and approved hashes for every input store.
- One matching open entry and prepared recovery plan, one pinned stale accepted stop, a resolved pending-leg identity and exactly one existing ledger close matching the stale stop. The manual closing sell must match the approved permanent ID and exact execution IDs, account, symbol, quantities, Sydney session, commission and broker realized P&L. The script also checks entry-cost reconciliation and fill chronology.
- A named operator and a dry-run report outside Git for DS review. An approved `--apply` writes several stores, including clearing `exit_recovery.json`, and creates a verified backup. Application requires separate DS approval and exclusive access to the operational stores.

If other positions remain, the history is unavailable, or the other repair preconditions do not match, leave the store intact and seek a separately reviewed targeted repair. The DS execution-reconciliation override is a different control and does not remove an exit-recovery plan.
