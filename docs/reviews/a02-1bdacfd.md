# Independent follow-up review of A02 offline rehearsal

**Reviewer** Watchdog Source Review, independent Codex reviewer.

**Commit checked** `1bdacfdf12b37096f8c68e0abf5bb33027aac746`.

**Tree checked** `5e359af7a9ef0571aa6c4ea2e866d245c79b5e36`.

The reviewer confirmed that the production OMS, adapter, and live CLI wiring have the same content as in `7d60574aa8c7c62dcb5fd9e4462c6ffc735f89c8`. The script change is confined to the in-memory broker used by the offline rehearsal. It retains explicit zero rows from simulated full fills for completed position requests. Its holdings cache and inventory exports continue to omit zero rows. The other two changes give test doubles completed position responses. The independent source review found no change to the live path. An independent test result was unavailable for this follow-up. [Prior independent source and test review](a02-7d60574.md)

## Engineering verification on the reviewed commit

The full run started on `7d60574aa8c7c62dcb5fd9e4462c6ffc735f89c8` reported 3 failed, 4,840 passed and 25 skipped in 652.81 seconds, with pytest status 1. Its three failures were the synthetic broker paths that lacked completed position responses. The updated offline fixtures cover the live-exit pricing reconciliation, read-only protective-stop verification, and five-position close rehearsal. All three passed in the focused rerun alongside the A02, OMS, and adapter tests.

```text
255 passed in 47.28s
pytest.main exit status: 0
```

The separate full run on `1bdacfdf12b37096f8c68e0abf5bb33027aac746` used writable scratch space for the historical ledger CLI tests. It crossed the Sydney date rollover. Three Risk Console tests failed after collecting their fixture date before the rollover and reading today's new date during execution. The Risk Console, its date and reporting code, and the fixture have the same content as at `9549bf3`. The full Risk Console test file passed in a fresh run.

```text
Full suite on 1bdacfd: 3 failed, 4840 passed, 25 skipped, 1096 warnings in 627.68s
Full suite pytest.main exit status: 1
Risk Console rerun: 21 passed in 16.61s
Risk Console pytest.main exit status: 0
```

Both the startup timing and explicit-zero behavior on the paper Gateway remain unmeasured. DS authorization is required for broker evidence. [Paper Gateway evidence plan](a02-paper-gateway-evidence-plan.md)
