# Phase 4 item 5 — replay of the resting-order scan's ten historical detections

17 December 2026. Source pin `37be98f0fee0836c8a212e5d58e224e2d541b72b`. The source and existing test trees at this pin match aca77df, GitHub CI run 49964373941 (5096 passed, 24 skipped). The only new test file is `tests/domain/oms/test_resting_order_detection_replay.py`. This review uses the ten log messages directly quoted by DS, and DS's supplied historical real/false-positive classification. No historical or live log file, live account data, IBKR portal, keyring, .env, excluded acceptance matrix, QAT session or Gateway/TWS connection was used. No src change.

## Method

The replay constructs RestingOrder and Position records and invokes both pure functions in OMS.check_resting_orders order (oms.py:4552–4560). The detector classifies the quoted broker facts, not the historical intent of an order. The test file contains 15 collected instances: eight historical scans, six additional variants, and a separate one-share bound.

- Variant (a) uses no shared OCA or parent for rows 1, 2, 4, 5, and the logged solo shape for 7 and 8. Rows 3 and 4 are one scan (378 already held, 719 working buy); 9 and 10 are one scan (flat, 363 working buy). A2M and COH retain the quoted shared OCA groups.
- Variant (b) changes only the affected sell pairs to a common OCA value. The later observed JHX value is 1031062661 (resting_orders.py:121–128); other group names (replay-SEK, replay-WOW, replay-TAH, replay-TWE) are counterfactual labels used solely to test linkage. A2M and COH are unchanged.
- All quoted display IDs, sides, order types, prices, remaining quantities, client 1 and holding sizes are represented. PreSubmitted is the existing helper's working status choice (tests/domain/oms/test_resting_orders.py:18–38). All WORKING_STATUSES yield the same detector behavior (resting_orders.py:65–67, :194–196, :295–297), so no historical status needs to be guessed. The average entry price, distinct native IDs, account/contract identities and fill totals are not used by these procedures. All quantities are positive for resting orders, so the unpopulated-remaining fallback is not used. Flat symbols have explicit zero Position quantities.
- Assertions distinguish the unexplained and explained lists, including side, resting, justified and excess shares and the flat flag; no raw or unexplained divergence means no report. Both linked and unlinked variants are asserted as the current actual result, even when a historical false positive survives.

## Ten detections

All historic rows were RESTING ORDER ORPHAN error log messages. Times below are UTC and AEST (+10 hours). “Reported” is an unexplained divergence after both detector stages; “explained” is an entry-in-flight informational finding; “clear” is no divergence in the ordinary arithmetic. This counts detection rows, not distinct symbols or tests.

| # | UTC date/time (AEST) | Historical symbol, side, resting / justified / excess | Historic classification | Variant (a) | Variant (b) | Reason |
|---|---|---|---|---|---|---|
| 1 | 26 Aug 05:17:11 (15:17:11) | SEK.AX SELL 5956 / 2978 / 2978 | False | Reported 2978 | Clear | Separate keys sum; common group's maximum is 2978 held. |
| 2 | 26 Aug 05:17:11 (15:17:11) | WOW.AX SELL 2196 / 1098 / 1098 | False | Reported 1098 | Clear | Separate keys sum; common group's maximum is 1098 held. |
| 3 | 31 Aug 00:30:15 (10:30:15) | JHX.AX BUY 719 / 0 / 719 | False | Reported 719 | Reported 719 | Symbol already holds 378 long; flat-symbol-only allowance does not apply. |
| 4 | 31 Aug 00:30:15 (10:30:15) | JHX.AX SELL 756 / 378 / 378 | False | Reported 378 | Clear | Same scan as #3; ordinary netting clears the sell only with linkage. |
| 5 | 31 Aug 00:35:15 (10:35:15) | JHX.AX SELL 2194 / 1097 / 1097 | False | Reported 1097 | Clear | Full-size paired legs net to 1097 only if linked. |
| 6 | 4 Sep 03:45:21 (13:45:21) | A2M.AX SELL 9636 / 0 / 9636 FLAT | **Real** | **Reported 9636** | **Reported 9636** (same linked pair) | Flat, no working buy, OCA already netted but still wholly unjustified. |
| 7 | 4 Sep 04:32:17 (14:32:17) | TAH.AX SELL 128458 / 64229 / 64229 | False | Reported 64229 | Clear | Logged solo keys 579188642 and 579188643 sum; shared group nets. |
| 8 | 4 Sep 04:32:17 (14:32:17) | TWE.AX SELL 20824 / 10412 / 10412 | False | Reported 10412 | Clear | Logged solo keys 579188639 and 579188640 sum; shared group nets. |
| 9 | 10 Sep 00:29:05 (10:29:05) | COH.AX BUY 363 / 0 / 363 FLAT | False | Explained 363 | Explained 363 (same linked pair) | Flat working buy explains itself. |
| 10 | 10 Sep 00:29:05 (10:29:05) | COH.AX SELL 363 / 0 / 363 FLAT | False | Explained 363 | Explained 363 (same linked pair) | Linked sells net to 363 and the buy allowance covers all 363. |

**Variant (a): 7 of 9 historical false positives still reported (1, 2, 3, 4, 5, 7, 8). Variant (b): 1 of 9 (#3).** The other two are explained as entry in flight, not zero raw divergences. A2M remains the genuine orphan excluded from the false-positive counts.

The extra A2M test adds a synthetic 1-share working buy to the otherwise unchanged flat linked 9636-share pair. It asserts reported sell resting=9636, justified=0, excess=9635 and an explained buy of 1. The exact assertion meets the requested “at least 9635” bound. The original A2M test asserts 9636 unexplained including both quoted legs.

## Detector and reporting behaviour

resting_orders.py:145–170 first uses oca_group, then parent_perm_id, then per-order solo identity. Maximum within a group, sum across groups. This measures worst-case shares on each side without double-counting mutually exclusive protection. :173–248 compares resting shares per side with a holding that justifies positive shares on sell or negative shares on buy. The detector is behaving correctly for independent orders as supplied; the historical false-positive classification supplied by DS is distinct from assurance that raw order linkage was available. :251–318 allows a working buy to explain both its own quantity and up to its size in resting sells only on a flat symbol (:293–304). It cannot explain JHX's 719 remaining buy against a holding of 378. :309–317 keeps remaining excess if the allowance is insufficient.

OMS:4497–4552 reads bounded broker open orders and then positions. :4554–4560 computes raw divergence and partitions it. :4561–4569 observes duplicate stops using explained sell symbols excluding still-diverged symbols. DuplicateStopResolution.observe (duplicate_stop_resolution.py:284–347) counts working sell stops and skips one covering stop or expected entry where appropriate (:305–311); not a grouping rewrite. The six held sell pairs each carry one covering stop and a target, whereas A2M is an oversized stop against known flat and may also trigger a resolution alert with its related leg. No historic alert state or owner identity is inferred. :4570–4577 logs explained entries informationally; :4605–4608 keeps quarantine for divergence or duplicate state and releases only observed clean scans; :4610–4629 logs the unexplained ORPHAN on first/new excess and declares on every scan. A repeated equal divergence may be throttled, but it remains classified as unexplained. :4631–4681 never trims held or unresolved duplicate cases and guards optional orphan cancellation with setting and fresh flatness; config.py:615 defaults cancellation off. This test characterizes the arithmetic and explanation, not cancellation, UI or stateful throttle.

## Step 5 / E — linkage trace for every still-reported detection

All file and line references are at 37be98f. Outgoing known QAT placement differs from the broker-returned record the detector reads.

### Current placement

- **Entry bracket**: src/qat/data/broker/ib_adapter.py:1656–1704 routes at :1697 to _place_bracket (:930–962). It sends the parent first untransmitted, creates children with its native orderId as parentId and sends the last child transmitting the group. src/qat/data/broker/ib_translate.py:231–299, especially :269–296, explicitly sets both child legs to one group (qat-{order.order_id} unless supplied), parentId and ocaType=1, with GTC. The application sets parentId, not the broker-delivered parentPermId. If shared OCA or shared parentPermId comes back, the resting sell pair nets. Existing tests test_ib_brackets.py:171 and test_bracket_legs_cancel_rather_than_reduce.py:48 pin outgoing parent and group. The working buy is a separate side and does not net with its own sell children.
- **Standalone GTC OCA pair**: ib_adapter.py:1699–1700 routes protective stop+target to _place_oca (:964–989), explicitly assigns qat-{order.order_id}. ib_translate.py:302–330 sets both legs GTC, same ocaGroup, ocaType=1 and no parentId. This pair needs the returned OCA group because there is no shared parent to fall back on; test_ib_brackets.py:216 pins outgoing pair.
- **Protective re-arm**: src/qat/domain/oms/signal_bridge.py:1166–1227 skips quarantined holding, pending corporate action and missing recorded stop, passes held size and entry stop/optional target at :1225–1227. OMS:3009–3099 checks pending recovery, foreign orders and duplicate proposed stop; :3076–3099 proposes a pending stop with optional take_profit_price. When signed off (OMS:2064), a stop+target uses the standalone pair above and a stop alone uses ib_translate.py:139–167. It does not retrospectively give existing working orders a shared OCA; a solitary stop normally has no group unless supplied.
- **Captured restore**: OMS:1234–1324 especially :1316–1324 restores only captured stop at confirmed remaining size, without recreating target. A single GTC stop normally has no OCA or parent. Approved watchdog missing-card-leg restore (OMS:1356–1442) reconfirms missing role and permitted siblings and copies recovery.leg_oca_group at :1426; ib_translate.py:163–167 sets that group if present, else solo. The watchdog gate is disabled by default (OMS:220, :1239–1243) and is not enabled by the normal runtime at this pin. Neither restore can infer a common group for unrelated legacy legs.
- **A2M exit**: ib_translate.py:265–267 explicitly identifies A2M as the orphan shape created by an app exit outside the protective pair's OCA. Current OMS:_release_protective_legs (:713 onwards, called :1952) captures recovery, cancels targets first, confirms each protective cancellation before market exit. Failure invokes the captured-stop recovery above. The present transactional guard can prevent that creation mechanism, but a genuinely flat linked pair still reports; it cannot be justified by OCA alone.

### Open-order read and TWS-manual orders

ib_adapter.py:1147–1164 uses account-wide reqAllOpenOrders via :2762–2791 (async, serialized, session verified, failure refuses; does not use client-scoped openTrades). For the real IB client the constructor hooks raw wire openOrder at :295. _track_wire_orders (:1166–1179) copies incoming order/contract/status keyed by clientId/orderId/permId to preserve linkage fields the library may omit when merging. _order_row (:1181–1203) refuses if raw evidence is missing for a returned cached trade where the hook is present; combines raw order/contract with status, then translates. A client without the hook translates direct from the returned trade. It does not synthesize missing OCA from application group, order reference or inferred intent.

ib_translate.py:575–627 builds RestingOrder; :603–610 takes order.permId or order.orderId, side, remaining/status, ocaGroup (empty normalized to None), parentPermId (zero normalized to None) and owner client. :614–626 separately records total_quantity, broker IDs, orderRef, account and native parent_order_id. _group_key (resting_orders.py:145–155) uses OCA or parent_perm_id; it does not use native parent_order_id. Even if assignment to the outgoing parentId is known, whether shared parentPermId or ocaGroup is populated in the **first broker read** is **not established from the repository**. Raw callback preservation retains received values but cannot provide values that were absent; the missing remaining-quantity fallback (resting_orders.py:198–225) does not supply linkage. Tests test_ib_open_orders.py:113–124 verify provided group/parent fields are preserved and empty values normalized. The historical JHX note at resting_orders.py:121–128 records both legs later carrying oca=1031062661 and explicitly says the cause of initial nongrouping is not established.

Outside QAT, including TWS manual placement, no QAT outgoing grouping guarantee exists. The account-wide read includes orders irrespective of their originating client; owner_client_id is translated (:610). The detector's group/quantity logic does not filter by client or app ownership (resting_orders.py:145–248). A manual linked pair nets only if shared raw OCA or parentPermId is returned; two genuinely independent working sells add because both can fill. There is no automatic binding, relinking or inferred “should be bracketed” in the scan. The supplied historical client 1 alone does not establish the order's original placement or why grouping was absent. External broker behavior is not established from the repository.

### Case-specific conclusions

| Reported case | Today's outgoing route and effect | Readback limitation |
|---|---|---|
| 1 SEK, 2 WOW (a) | New app bracket or standalone stop/target re-arm explicitly sends common linkage. An ordinary captured restore is stop-only. | If raw linkage is shared the sell is clear (b); original input shape sums (a). Historical origin and first-read group fields not established. |
| 3 JHX working buy (a and b) | A bracket parent or ordinary market buy is its own order side. Grouping children has no bearing on its buy-side excess. | Held position of 378 prevents the flat-symbol exemption, so 719 remains reported on either shape. |
| 4 JHX partial pair, 5 JHX full pair (a) | Current app brackets send shared OCA and parentId; standalone pair sends OCA only. | Missing both shared ocaGroup and parentPermId means still reported (378 or 1097) even with locally intended protection. Later confirmed JHX group 1031062661 removes both sell divergences, not the buy. Exact cause and first-read timing not established. |
| 6 A2M (same in both) | Logged linked pair already conforms to OCA grouping; current exit leg release can prevent this shape, captured recovery recreates stop only. | Flat pair remains wholly unjustified; one-share bound preserves 9635. Whether this historical mechanism would recur in today's account not established. |
| 7 TAH, 8 TWE (a) | New bracket or standalone pair uses explicit OCA; unrelated solo stop and limit or manually placed legs might be independent. | Logged solo keys unambiguously sum, shared linkage clears (b); current broker first read and historic placement not established. |

This completes the required trace for all seven still-reported false positives in variant (a), the one in variant (b), and the real orphan. It is a static trace and no live Gateway read was made.

## Interpreter and command evidence

Existing 17 December M176 install-worktree interpreter:
`C:\Users\mailm\.codex\worktrees\install-8de7141-20261217\development\.venv\Scripts\python.exe`, Python 3.12.10. The initial import check resolved to the install worktree source; after the permitted shell-local PYTHONPATH was set, it resolved to:

```
C:\Users\mailm\.codex\worktrees\phase4-scan-replay\development\src\qat\__init__.py
C:\Users\mailm\.codex\worktrees\install-8de7141-20261217\development\.venv
```

No installs or environment modifications. All pytest, Ruff and Black executions used the full interpreter path (PowerShell invocation `& '<full path>' -m ...`) from `C:\Users\mailm\.codex\worktrees\phase4-scan-replay\development`. Initial pre-edit baseline, focused/linters and interrupted full run had PYTHONPATH set to that worktree's src, and PYTHONDONTWRITEBYTECODE=1. Initial test commands used worktree-local temp/cache options. Initial Ruff passed, Black --check requested formatting exclusively in the new file; Black --diff and formatting of only that file were followed by final successful checks.

| Command (python denotes exact interpreter above) | Result |
|---|---|
| python -m pytest -q tests/domain/oms/test_resting_orders.py | Pre-edit: 18 passed, 0 failed, 0 skipped in 0.16s |
| python -m ruff check tests/domain/oms/test_resting_order_detection_replay.py | All checks passed, exit 0 |
| python -m black --check tests/domain/oms/test_resting_order_detection_replay.py | 1 file left unchanged, exit 0 |
| python -m pytest -q tests/domain/oms/test_resting_order_detection_replay.py tests/domain/oms/test_resting_orders.py tests/domain/oms/test_resting_order_reconciliation.py | 56 passed (15 new, 18 existing detector, 23 reconciliation), 0 failed, 0 skipped in 15.68s |
| python -m pytest -q | Prior full attempt interrupted at roughly 64%, 190 displayed failure markers, exit 1; no final summary or traceback was emitted |
| python -m pytest -q -rfE -p no:randomly --ignore=tests/domain/oms/test_resting_order_detection_replay.py | Step C, 5096 passed, 24 skipped, 1120 warnings in 1107.92s (0:18:27); exit 0 |
| python -m pytest -q -rfE -p no:randomly | Step D, 5111 passed, 24 skipped, 1120 warnings in 941.97s (0:15:41); exit 0 |

### Step A/B and interrupted run

The interrupted run was invoked outside the sandbox using escalated execution, but with TEMP and TMP redirected to the scan worktree's .pytest_cache and PYTEST_ADDOPTS holding:
```text
--basetemp=C:\Users\mailm\.codex\worktrees\phase4-scan-replay\development\.pytest_cache\replay-tmp
```
Pytest option splitting stripped the backslashes in that string, resulting in a temporary directory under the worktree named `Usersmailm.codexworktreesphase4-scan-replaydevelopment.pytest_cachereplay-tmp`. Step A measured exactly **24,919,674 bytes, 1,809 files**, without opening their contents. After verifying its resolved absolute path and absence of reparse points, only that directory was deleted. `git status --porcelain` then showed exactly `?? tests/domain/oms/test_resting_order_detection_replay.py`. Ignored pytest/Ruff caches were left as permitted. The interrupted attempt emitted no pytest summary or traceback, so the exact exception mechanism behind individual failures cannot be confirmed. Both later runs reported zero failures. The baseline run after removal of overrides matched the historical CI suite, and the full replay suite under the same conditions matched the expected additional 15 tests. This is evidence the new test file did not cause the earlier failure pattern.

Steps B, C and D used escalated outside-sandbox execution, inherited actual LOCALAPPDATA=C:\Users\mailm\AppData\Local and TEMP=TMP=C:\Users\mailm\AppData\Local\Temp, no temp overrides or --basetemp, `PYTEST_ADDOPTS=[]` and `Test-Path Env:PYTEST_ADDOPTS=False`. PYTHONPATH and PYTHONDONTWRITEBYTECODE as above. RUFF_CACHE_DIR and BLACK_CACHE_DIR confined to ignored worktree cache paths. Verified qat.__file__ and sys.prefix outputs above again at step B. Default pytest temp files permitted by the continuation. No random-order flag error and no fallback command. The existing pytest-asyncio default fixture loop scope deprecation was reported by the existing environment; warnings not suppressed or configuration changed.
