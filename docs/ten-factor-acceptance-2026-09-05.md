# Ten-factor LIVE acceptance — 2026-09-05

Status: real ten-factor execution completed; strategy/product readiness remains blocked. Zero qualified, six statistically rejected, four data-blocked, zero execution failures. This is not a claim that a factor passed or that the daily strategy is ready for manual execution.

## Scope

Continue the approved `northstar-public-evidence-ten-v1` batch on the real web application at `http://127.0.0.1:8000`. No macOS packaging, model API call, automatic strategy activation, broker order, or GitHub publication is part of this acceptance run.

## Repaired evidence boundaries

- Corporate-action aggregate receipts must retain each provider's actual receipt timestamp. The earlier immutable snapshot was preserved; a correction was appended through the normal atomic publication service.
- SEC collection covers the historical research company pool; today's fundamental table is a smaller, ordered projection. Comparing those two different datasets directly caused a false integrity failure.
- New snapshots preserve `sec_fundamentals` before the current-universe projection. Independent verification checks the full SEC checksum and then recomputes and checks the projection. It still rejects altered projected values and altered raw evidence.
- The local original SEC projection was restored from checksum-verified raw pages, using the original cutoff `2026-09-04T21:22:08.017733+00:00` and original frozen prices. All 502 reconstructed source rows match the original checksum exactly; all 60 current rows match the deterministic projection.
- Current corrected publication: `live-2026-09-04-9a78d485d2`. Original publications remain intact. No market price or financial figure was filled in or invented.
- The More page now displays all eight saved authorizations with their actual expiry `2027-09-04`; reopening does not require reconfirmation. Actual browser inspection found eight saved statuses and zero console errors.

## Fresh verification recorded so far

- SEC/coordinator regressions: 48 passed; includes full-source/subset ordering and changed-value rejection.
- Frontend after the additional browser-discovered fixes: 327 tests across 49 files passed; TypeScript and production build passed.
- Ruff lint/format, dependency consistency, whitespace checks and secret scan passed. Secret-scanner regression suite: 12 passed.
- Existing third-party deprecation warnings and the frontend bundle-size warning remain; they are not test failures.
- Full raw-evidence verifier completed without an integrity error but returned exit 2 (incomplete authority): Massive has 501/502 sessions in its verification window (99.8008%), missing 2026-09-04 for all 62 requested symbols. Fresh single-symbol AAPL probes at `2026-09-05T02:32:44Z` and `2026-09-05T03:13:01Z` still returned only 2026-09-03. The gate was not weakened to conceal this gap.
- Full backend CI-equivalent suite: 2716 passed, 9 skipped in 28m30s; `/private/tmp/northstar-full-ci-20260905.xml`. The skips are two optional Qlib tests (dependency absent) and seven opt-in live-provider tests; the separate real provider/authority checks above are not replaced by mocks.
- Subsequent changes were separately regressed: point-in-time panels 78 passed; discovery/evidence/verifier 35 passed; resume API and RunManager 12 passed. An additional end-to-end API concurrency test also passed (six route tests total): two resume HTTP requests execute one worker only.

## Backtest acceptance

- Fixed batch request key: `factor-discovery-20260905-sec-projection-9a78d485d2`.
- Formulas, windows, costs and Judge gates are unchanged; no tuning on holdout outcomes.
- Before batch execution, active strategy was `strategy-price-baseline-v2`, lock version 1. Any passed factor must still satisfy the diversified-blend, strategy holdout, shadow and explicit human activation requirements.
- Terminal counts: qualified 0, rejected 6, blocked 4, failed 0.
- Independent verifier: `/private/tmp/northstar-ten-factor-verified-20260905.json`, exit 2, `blocked / insufficient_qualified_families`. All 72 events form a valid checksum chain, all 20 development/Judge evidence checks pass, and all ten Judge partition checks pass. There are still exactly ten Agent trial reservations and ten Judge attempts for this context after recovery.
- No blend or challenger was created, so no outer strategy backtest was run or claimed. The standalone verifier now reports active-strategy comparison as `null` when no outer trial exists, rather than falsely implying a detected strategy change. Separate before/after database checks confirm the active strategy ID, activation event, lock and update timestamp are unchanged.

## Further defect discovered by the real run

The first new batch `f67d007b429d2f0e526252a7f3c11169f3c040ee2ab2f0b18ee0195b53db03fc` reached 10 execution failures before development evaluation. Its frozen context contained 353 zero-capitalization CRWD rows derived from reported zero shares (`0001535527-20-000006`). These are execution failures, not statistical rejections.

`materialize_sec_market_cap` now rejects nonpositive shares as valuation inputs: it preserves the original SEC evidence while emitting missing market-cap evidence, never zero/negative capitalization and never an older positive-value fallback. All 39 SEC factor materializer tests passed, including three new nonpositive-share cases. The frozen failed context is not overwritten.

A new batch using corrected derived inputs was requested with key `factor-discovery-20260905-positive-shares-9a78d485d2` (batch `93b99284e84ad21b03607d0b1db1a9581c77309a118db77b0b37908b65f3126d`, context `context-13ed8bec147454951be2f002`). Its 147060 risk-exposure rows contain no nonpositive market caps; 7758 missing rows are kept missing.

This run exposed a separate dependency bug: one of 27491 frozen news provider records had a completion timestamp earlier than its start. None of the fixed ten recipes uses news, but panel construction unconditionally validated news semantics, blocking all ten. The builder now materializes news only for declared `news_ai` dependencies. All context-file checksums remain enforced, including unused news files. Regression tests prove price/SEC factors work, actual news factors still reject the invalid timestamps, and tampering still fails. The original frozen evidence is unchanged.

The same batch was resumed after the fix, using its original ten trial identities; all previous failures remain audited. No formula, direction, window, cost assumption or statistical gate was changed. All ten candidates now have durable development and fixed Judge evaluations. The parent research run terminalized as `rejected / completed`; no background job remains queued or running.

## Browser-discovered interaction and interpretation fixes

- A running resume still exposed an enabled retry button. The button is now disabled while the batch is processing. The API uses the existing RunManager request-scoped active-work deduplication with the batch ID; concurrent identical resumes do not execute twice.
- A durable Judge verdict `failed` means completed statistical rejection, not a retryable execution crash. The factor library now maps that verdict to `rejected` and labels it “统计检验未通过”. Actual lifecycle execution failures remain `failed`.
- Real web flow under test: `/research?view=batches` → observe resumed batch and disabled retry → open factor evidence → verify persisted gates and rejection. Browser skill unavailable; the existing headed Playwright session is used. Desktop viewport is 1200×818. Console inspection: zero errors/warnings; page is nonblank with no framework overlay. Screenshot: `/private/tmp/northstar-batch-retry-disabled-20260905.png`.
- Current `/api/v1/today/decision?mode=live` remains `research_only`, with reasons `reference_strategy_only` and `execution_profile_missing`. The account snapshot exists, but no manual execution profile or validated non-reference strategy exists. Active strategy remains `strategy-price-baseline-v2`, lock 1. This is not yet a passed product-readiness acceptance.

## Final persisted results

These are fixed Judge gate inputs, not realized trading returns or guarantees. A data-blocked factor is inconclusive, not evidence that its economics are invalid.

| Candidate | Outcome | Median coverage | 20-day Rank IC gate input | Deflated Sharpe probability |
|---|---|---:|---:|---:|
| 12-1 month momentum | Rejected | 98.33% | 0.0062 | 0.0567 |
| 6-1 month momentum | Rejected | 100% | 0.0240 | 0.4106 |
| 20-day reversal | Rejected | 100% | 0.0498 | 0.3361 |
| 63-day low volatility | Rejected | 100% | 0.0216 | 0.0107 |
| 252-day low absolute beta | Rejected | 98.33% | 0.0564 | 0.0035 |
| Volatility-adjusted 12-1 momentum | Rejected | 98.33% | 0.0163 | 0.0243 |
| Earnings quality | Data blocked | 63.33% | 0.0026 | 0.0109 |
| Balance-sheet quality | Data blocked | 65.00% | 0.0050 | 0.0523 |
| Earnings yield | Data blocked | 91.67% | 0.0369 | 0.0009 |
| Free-cash-flow yield | Data blocked | 65.00% | 0.0305 | 0.0096 |

The four SEC candidates all fail the preregistered minimum of 12 quarters across required security/field identities; three also miss 80% median coverage. A displayed minimum of zero is the weakest required identity/field combination, not an empty SEC database. Source spot checks before the factor-holdout close confirmed AAL lacks the required `PaymentsToAcquirePropertyPlantAndEquipment` tag in the collected evidence, and ACN has only two qualifying fiscal periods for `EntityCommonStockSharesOutstanding`. Missing historical shares/capex were not replaced with current values or zero.

Frozen partitions: development 2019-06-05–2024-06-05 (1260 sessions); factor holdout 2024-06-06–2025-06-09 (252); embargo 2025-06-10–2025-09-04 (60); unused outer strategy holdout 2025-09-05–2026-09-04 (252). Formula selection and thresholds were not adjusted after seeing these outcomes.

## Final web acceptance and remaining scope

- Reloaded the real app after the API restart. Visited all ten factor links; each rendered its detail, all 17 gate rows, and the matching lifecycle state. Six show “统计检验未通过 / rejected”; four show “被阻断 / blocked”. Returned to the completed batch showing 0/6/4/0.
- Verified page URL/title, nonblank content, no framework overlay, no horizontal overflow at the 1200-pixel desktop width, and zero console errors/warnings. Final full-page screenshot: `/private/tmp/northstar-ten-factor-final-20260905.png`.
- Rechecked all frontend tests (327 passed), production build, Ruff, whitespace and secret scan. Additional verifier suite: 17 passed. Mobile, other browsers, macOS packaging, new model calls and GitHub CI were not part of this run.
- Next acceptance work is historical SEC field/identity coverage and a genuinely validated non-reference strategy, plus the user's manual execution configuration. The latest-session Massive reconciliation gap remains separate. Failed statistics are retained; data blockers are not reclassified as valid factors.
