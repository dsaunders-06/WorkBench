# Request A paper Gateway startup timing

DS approved **A02 paper Gateway startup timing** for exact clean commit `0e8ab69bb49b7a5bff57c18ac2e59db896ba4baa`, tree `ccb73765baacf019df9370c5c1a11afc3fffd8f8`. The standalone probe ran from that clean checkout on 13 December 2026 at 17:00 Sydney time. It used loopback `127.0.0.1:4002` and client ID 99. Neither QAT nor the Gateway was launched.

| Trial | Result | Elapsed seconds | Startup requests | Account-wide inventory |
| --- | --- | ---: | --- | --- |
| Initial | WinError 1225, connection refused | 2.031 | None | Unavailable |
| Reconnect | WinError 1225, connection refused | 2.047 | None | Unavailable |

The probe exited **1**. The result does not measure the four-second synchronization deadline because both attempts failed before synchronization. No order was placed, bound, modified or cancelled.

Private raw capture remains outside Git at `C:\Users\mailm\AppData\Local\QAT-A02-Evidence\request-a-0e8ab69-20261213T0600409541Z.json`. SHA-256 `DB5399E09F75E73DE7A8A4A45D3D248DF09F7E1A94FF6802553DD2EC55E27550`.


## Approved retry

The retry ran at 17:03 Sydney time from a separate clean checkout of the same exact approved commit, on the same port and client ID. Exit status **0**.

| Trial | Strict startup | Longest startup phase | Account-wide orders |
| --- | ---: | --- | ---: |
| Initial | 0.438 s | multi-account updates, 0.391 s | 0 |
| Reconnect | 0.219 s | multi-account updates, 0.204 s | 0 |

Both trials completed positions, completed orders, account updates, multi-account updates, executions and the separate account-wide order read. All timed startup requests were within four seconds. No order was placed, modified, bound or cancelled. The first failed attempt remains part of this record.

Private raw capture `C:\Users\mailm\AppData\Local\QAT-A02-Evidence\request-a-0e8ab69-retry-20261213T0603474605Z.json`. SHA-256 `7FE1933311C5CA96039C7A1D8598B6E2DEDAE6B9A69158D429DAA76FD2EDD68F`. Requests B and C were outside the approval.
