# Independent review of linked protective-stop resolution

**Reviewer** Watchdog Source Review, independent Codex reviewer.

**Final code commit checked** `5030da0cd6575631ec4057d4fed4fbdf64d7122e`.

**Final code tree checked** `2eba28be0f7aa8c6c1a909ad684ddeaeadf1e529`.

The reviewer checked this exact clean revision before and after the run. The tests covered duplicate-stop resolution, raw broker order reads, the Risk Console alert and refusal paths, paper-evidence CLI guards, resting-order reconciliation, A02 exit recovery, the IB adapter lifecycle and position closing.

```text
247 passed in 44.01s
pytest and process exit status 0
```

An independent in-memory probe used the installed ib_async wrapper and the real OMS. A completed wire cancellation carrying a cumulative fill of two shares stayed uncertain and tripped the switch, even with an offsetting fill that restored the apparent holding. A missing wire fill quantity also stayed uncertain. An explicit wire zero confirmed the action, with one covering stop preserved and one simulated cancellation in each case.

The intermediate commit `3f1916d84ea2ce323d4cb28ab4677bce7f4d9a48`, tree `d36ba631b64d40ebee056266d3e609281d34a154`, passed 115 focused tests in 10.86 seconds, exit status 0. The reviewer independently reproduced the terminal-fill defect on that commit. ib_async exposed the raw nonzero cumulative fill on the completed order while its constructed status defaulted to zero. The final code keeps the completed wire quantity and requires explicit zero before confirming cancellation.

The review also verified regressions for the installed wrapper's stale OCA and parent fields, unsupported startup phases, late completed-order callbacks, stalled and uncorrelated alert reads, and a cached holding that would otherwise allow quarantine release despite excess sell quantity. The raw broker probes used constructed callbacks and recorded no live requests. [Baseline independent review](a02-e20f9bc.md) · [Paper approval runbook](a02-paper-gateway-evidence-plan.md)

## Final confirmation review

Watchdog Source Review separately checked exact commit `58740ed6a00109b4966a363bb82f0466a66d692a`, tree `fa572c9417d763b1d7a4e6cf24a994299e0790f0`. The checkout stayed clean before and after the run. The diff affects only the Risk Console confirmation and its tests. The dialog shows every selected order and the retained stop, displays both prices for a stop-limit order, refuses missing or invalid prices, and defaults to **Cancel**. The reviewer found no OMS or broker logic differences from the prior reviewed commit.

```text
Independent UI tests: 3 passed in 5.64s
pytest exit status 0
```

## Engineering verification

A full offline run on `5030da0cd6575631ec4057d4fed4fbdf64d7122e` started at 10:34:16 and ended at 10:45:01 Sydney time on 13 December 2026. A separate focused run covered the final confirmation commit `58740ed6a00109b4966a363bb82f0466a66d692a`.

```text
Full suite: 4905 passed, 25 skipped, 1096 warnings in 644.06s
Full suite pytest.main exit status: 0
Final focused run: 250 passed in 29.65s
Final focused pytest.main exit status: 0
Mypy: no issues in 230 source files
```

The Windows command wrappers were closed after pytest returned. This was offline fixture evidence. None of the three named paper requests has been executed or approved.
