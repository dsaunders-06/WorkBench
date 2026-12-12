# A02 paper Gateway evidence plan

## Startup and reconnect timing

**Status: unmeasured.** Whether the paper Gateway completes startup sync within the default four-second timeout is pending separate DS authorization.

The reviewed local `ib_async` 2.1.0 client defaults `connectAsync(timeout=4)`. The candidate asks the client to fail the connection on a synchronization timeout. The client uses the deadline for individual synchronization requests. Total connection time also includes the handshake and sequential phases, so elapsed connection time alone does not establish whether a request exceeded its deadline.

After authorization, record an initial connection and a reconnect using the exact candidate, installed client version, and approved paper connection mode. Record elapsed time from request to completion for each startup request, any timeout and the connection outcome. Record whether the adapter's separately requested account-wide order book completed before A02 could use it. The timing check is observational and carries no order or cancellation authority.

| Evidence | Initial connection | Reconnect |
| --- | --- | --- |
| Candidate, client version and approved paper mode | Pending | Pending |
| Startup request durations and any four-second timeout | Pending | Pending |
| Connection outcome and completed account-wide order inventory | Pending | Pending |

## Flat position evidence

In a separately authorized broker fixture, record whether a completed position request supplies an explicit zero for the expected account and contract in the same open-order session. An omitted row leaves the recovery plan pending. The timing check alone leaves the paper A02 exit-handoff and watchdog activation gates open. [Prior offline A02 review](a02-62150b5.md)
