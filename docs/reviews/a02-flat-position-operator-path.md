# Closed exit recovery in QAT

Use **Risk Console → Review closed exit recovery** and select the symbol. QAT completes an account-wide order read, a position request, a completed-order request, and an execution request. It checks the captured account, qualified contract, quantity and capture time against the closing fills. An omitted holding is acceptable only with attributed closing executions and no working order. A separate watch for missing protection remains active.

QAT uses an existing authorized broker Flex query when the TWS API history does not cover the plan. It retrieves the report itself and verifies the account, date span and execution identities. The service requires a preconfigured Flex token, query ID and reporting timezone. IBKR's API reads existing templates and does not provision them. Missing authorization or inconclusive evidence leaves the plan in place, with a reason in QAT. [IBKR Flex setup requirements](https://www.interactivebrokers.com/docs/web-api/flex-web-service/introduction)

Review the evidence shown and choose whether to clear the plan. Before clearing, QAT collects it again and compares it to the displayed proof. It journals the attributed decision and removes that one recovery plan. Clearing the plan leaves the kill switch, ledger and all broker orders as they were. If the plan predates capture of account, contract and timestamp and those facts cannot be tied to the durable intent, QAT preserves it.

This in-app route replaces the former hand-run whole-book repair proposal for an omitted closed holding.
