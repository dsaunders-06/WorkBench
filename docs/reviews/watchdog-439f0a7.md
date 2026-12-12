# Independent review of the adapter-owned request fix

**Reviewer:** Watchdog Source Review, independent Codex reviewer.
**Commit checked:** `439f0a7185ae88666201bc9c20506a96d330f2a6`.

Filed from the read-only offline reviewer report in the QAT development chat.

The exact commit passed **120 focused tests** across exit recovery, autonomous exit, manual closing, and the adapter's open-order code. An in-memory A02 probe confirmed a pending timed-out adapter request caused the next safety read to refuse. After the old completion drained, the next read found the original stop still working and submitted no duplicate.

A separate synthetic probe started an open-order request through the client startup path. That timed-out request was outside the adapter's guard. Its late completion still caused false-empty inventories and duplicate stop restoration. Startup and reconnect remained an A02 release blocker.
