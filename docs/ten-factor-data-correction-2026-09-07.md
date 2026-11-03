# Ten-factor real-data correction — 2026-09-07

Real-data correction and the ten-factor retest have finished. Formal data
verification passed; strategy readiness did not. This document does not assert
a qualified factor, a validated strategy, or executable daily recommendations.

## Scope and unchanged boundaries

Complete the existing ten-factor data/validation work on the real local web
application. No macOS packaging, model API request, broker order, automatic
strategy activation, GitHub push, or PR is part of this run.

The fixed `northstar-public-evidence-ten-v1` formulas, partitions, costs, and
Judge thresholds remain unchanged. This is a correction/retest on previously
examined historical periods, not a new statistically independent holdout.

## Repairs implemented

1. SEC collection retains historical `SalesRevenueNet`,
   `LongTermDebtAndCapitalLeaseObligations`, and
   `LongTermDebtAndCapitalLeaseObligationsCurrent` facts. Materialization recognizes
   their equivalent revenue and long-term-debt maturity meanings. Current and
   noncurrent long-term-debt buckets are summed only when both are known; one
   bucket is not treated as the total, and missing data is not replaced with zero.
   This is not a claim to include every category of short-term borrowing.
2. SEC historical coverage counts all equivalent tags for the exact ticker/CIK
   identity and deduplicates fiscal periods. FY/Q4 aliases cannot inflate the
   minimum-quarter gate. Publication-time cutoffs and identity checks remain.
3. A current Massive response may omit an older day that was already acquired.
   Refresh now merges the current response with checksum-verified immutable
   Massive receipts, filling only missing symbol/session keys. Current rows win
   on overlap. Original raw pages, request scopes, receipt identities, and actual
   acquisition times remain available for independent verification.
4. The aggregate content checksum commits source priority. Canonical sorting of
   `SourceEvidence.evidence_ids` must not change that priority. Restoration uses
   the frozen checksum and exact frozen parents, never a newly queried cache.
5. `scripts/repair-massive-window.py` applies an existing archive correction via
   the normal locked, atomic publication workflow. It appends a new snapshot,
   preserves old frames/receipts/manifests, checks the expected active snapshot,
   and does not issue provider or model requests.

## Actual provider/data execution

- A full real provider refresh completed at 2026-09-07 04:08 UTC and published
  `live-2026-09-04-f681cc13c2`, preserving the previous snapshot.
- SEC facts increased from 912,888 to 993,107 across 703 issuer CIKs. 80,193 rows
  are the three retained historical tags. These counts describe collected facts,
  not a guarantee that each row is usable in a frozen historical partition.
- Fresh Massive coverage was 501 of the requested 502 exchange sessions. Its
  current response lacked 2024-09-05 for all 62 symbols. Existing verified Massive
  raw evidence contains that day for all 62.
- The archive correction published `live-2026-09-04-5e2e36fe59`. It uses 31,124
  unique symbol/session rows (62 × 502) from two unchanged Massive receipts.
  It does not shorten the 2024-09-05–2026-09-04 verification window or reduce
  the 100% reconciliation-coverage requirement.

## Verification record so far

- Before the additional archive work: full backend suite 2,737 passed, 9 skipped;
  frontend 327 passed across 49 files; TypeScript and production build passed.
- Archive tests exercise overlap priority, missing-only fill, scope cropping,
  raw-page tampering, normalized-row forgery, future receipts, offline repository
  recovery, publication immutability, and independent verification.
- Expanded regressions caught an additional sorted-lineage bug after the initial
  append-only test passed. That defect was repaired: 7 focused tests and the
  complete 101-test archive/provider/publication/verifier regression set passed.
- Desktop and narrow-screen browser CI: 23 passed. The first run caught three
  stale assertions expecting a reference seed to be a promoted strategy or to
  show superseded generic errors. They now assert reference status and the actual
  `research_only` / `reference_strategy_only` API contract, not a weaker selector.
- Frontend rerun: 327 passed; TypeScript and production build passed. Existing
  third-party deprecation warnings and the >500 kB bundle-size warning remain.
- Ruff lint and format, dependency consistency, secret scan, and whitespace checks
  passed.
- Final full backend CI-equivalent run: **2,744 passed, 9 skipped**, in 31m13s.
  The skips are two optional Qlib tests (dependency absent) and seven opt-in
  provider smoke tests. They are not counted as passes; the separate actual
  provider refresh and raw-evidence verifications above were executed.
  JUnit: `/private/tmp/northstar-full-ci-verified-final-20260907.xml`.
  Third-party warnings remain. GitHub CI was not run as part of this local task.

## Real corrected-snapshot verification

The full raw-evidence verifier returned exit 0 and `formal_data_available: true`.
Recomputed reconciliation coverage is 1.0, with maximum price difference
0.0003205274966802197. Its checksum is
`4a70483bec19a1e6d357fe32333c4626eb9716d2a99171b0d24626fa76f1b6db`.
All 993,107 SEC facts passed source/projection integrity and no-future-fact checks.
This formal-data result does not assert 100% historical issuer-field coverage or
that the daily strategy is eligible. The repeat using the final verifier code
also returned exit 0 with the same reconciliation checksum and verified counts.

New fixed batch:
`638bb5e669a20ecaa655ba0e3c53a08568d351af2d8acc6a21bf080aea75610e`.
Frozen context: `context-c4fc5bb1ff37b31a7fee9d57`, bound to
`live-2026-09-04-5e2e36fe59`. All ten development and fixed Judge evaluations
completed. The baseline strategy remains
`strategy-price-baseline-v2`, lock version 1.

Actual database comparison confirms the old and corrected publications have
identical frame-file manifests. The old snapshot is retained and inactive; the
corrected one is active. The strategy activation event and update timestamp are
unchanged. Browser inspection confirms all eight saved authorizations remain
valid through 2027-09-04 and the new batch is displayed with its actual context ID.

## Known evidence boundaries

Historical price gaps for delisted securities remain explicitly declared and
quarantined; aggregate historical coverage is not 100%. SEC companyfacts does not
cover every issuer-specific extension or class-dimension fact (see the
[SEC API documentation](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)). Missing historical
shares, capital expenditure, or financial-industry debt are not interchangeable
with zero, today's shares, weighted-average shares, or a broader accounting tag.
These are distinct from a completed statistical rejection. A failed or inconclusive
factor is retained in the audit history, not promoted into daily decisions.

The read-only raw-data audit was rerun against the new SEC receipt and new frozen
context, using the unchanged 2025-06-09 holdout cutoff and 117 historical
ticker/CIK identities. Required identity/field pairs with fewer than 12 fiscal
periods changed as follows (this is not a count of failed companies):

| Factor | Before | Corrected |
| --- | ---: | ---: |
| Earnings quality | 31 | 29 |
| Balance-sheet quality | 95 | 55 |
| Earnings yield | 8 | 8 |
| Free-cash-flow yield | 36 | 36 |

For example, the actual Meta Companyfacts response contains weighted-average
basic/diluted share counts but no required point-in-time ordinary-share count;
Accenture has only two entries for `EntityCommonStockSharesOutstanding` in this
source. Those inputs were not substituted with weighted-average shares. All
remaining gaps are visible in the local raw-audit artifact, not silently filled.

## Final durable results

Batch counts: **0 qualified, 6 statistically rejected, 4 data-blocked, 0 execution
failures**. Independent batch verification confirms all 52 chained events, all
20 development/Judge artifacts, and all 10 Judge partitions. The context has
exactly 10 candidate reservations and 10 Judge attempts. The verifier returns
exit 2 / `insufficient_qualified_families`, not an integrity error or a pass.

| Candidate | Result | Median coverage | 20-day Rank IC gate input | Deflated Sharpe probability |
| --- | --- | ---: | ---: | ---: |
| 12-1 month momentum | Rejected | 98.33% | 0.0062 | 0.0567 |
| 6-1 month momentum | Rejected | 100% | 0.0240 | 0.4106 |
| 20-day reversal | Rejected | 100% | 0.0498 | 0.3361 |
| 63-day low volatility | Rejected | 100% | 0.0216 | 0.0107 |
| 252-day low absolute beta | Rejected | 98.33% | 0.0564 | 0.0035 |
| Volatility-adjusted 12-1 momentum | Rejected | 98.33% | 0.0163 | 0.0243 |
| Earnings quality | Data blocked | 63.33% | 0.0033 | 0.0108 |
| Balance-sheet quality | Data blocked | 70.00% | 0.0188 | 0.0897 |
| Earnings yield | Data blocked | 91.67% | 0.0369 | 0.0009 |
| Free-cash-flow yield | Data blocked | 65.00% | 0.0305 | 0.0096 |

These are Judge gate inputs, not realized investment returns. Deflated Sharpe
probability is not itself a Sharpe ratio. Balance-sheet-quality median coverage
rose from 65% to 70%; all four SEC candidates still fail the fixed minimum
history gate. Its displayed zero is the weakest required historical identity /
field pair, not an empty SEC database. Repeated tests are not relabeled as new,
independent holdouts.

No qualified family blend, challenger, or outer strategy backtest was created.
The outer holdout was not used to select a winner. No strategy was activated.
The parent run terminalized as `rejected / complete` with 10 completed rounds;
there are no queued or running application jobs left.

## Final real-web check

- Opened all ten factor-detail links from the actual new batch. Every page
  rendered all 17 Judge gate rows without horizontal overflow. The balance-sheet
  detail displays the new 0.700 coverage, not the older cached 0.650 result.
- Returned to the completed batch and visually inspected the full-page capture:
  `/private/tmp/northstar-ten-factor-final-20260907.png`. Browser console: zero
  errors and zero warnings. The 23 CI browser tests used an isolated fixture
  runtime; this separate inspection used the user's real runtime.
- Today's decision binds the corrected snapshot and remains `research_only` for
  `reference_strategy_only` and `execution_profile_missing`. It is not blocked
  by the repaired Massive verification-window gap. Account configuration was
  not guessed or changed.
- Remaining financial-history completion requires original-filing/class-aware
  evidence and explicit accounting/sector rules, not another generic refresh or
  substituting incompatible fields. Changing factor definitions requires new
  versions; the frozen v1 results and gates must remain intact.
