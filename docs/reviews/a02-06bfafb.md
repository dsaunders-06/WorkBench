# Independent review of the startup request fix

**Reviewer:** Watchdog Source Review, independent Codex reviewer.

**Commit checked:** `06bfafb6b124cfeece3f4980ac26a20cc4f8dbed`.

**Tree checked:** `b3a7bd92ead320c82a1acbac634df9a38605bc51`.

Filed from the read-only offline reviewer report in the QAT development chat.

The focused suite passed **76 tests** in 16.07 seconds with pytest status zero. It covered the adapter lifecycle, shared open-order requests, exit recovery and Gateway startup fixtures. The reviewer also verified that strict connection flags were forwarded, the previous transport was disposed before reconnect, pending inventory was invalidated and inventory became available only after successful synchronization. The client startup fetch no longer owns the shared open-orders stream.

A separate in-memory test reproduced a second duplicate-stop path. A successful reconnect completed between the last completed open-order read and the final holdings check. Recovery combined an empty book from the old session with holdings from the new session and placed a duplicate over the working stop. The new report on the session fence records how that finding was resolved.

All evidence was offline. No operational files or broker connections were used.
