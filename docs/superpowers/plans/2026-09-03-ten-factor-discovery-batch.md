# Ten-Factor Discovery Batch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a durable, point-in-time ten-factor discovery batch that independently judges ten frozen public-evidence factor recipes, preserves every outcome, mechanically builds a diversified challenger from qualified families, and exposes truthful web evidence without changing the active strategy or executing trades.

**Architecture:** Reuse the existing Factor Contract DSL, Agent trial ledger, `FactorResearchService`, fixed `FactorJudge`, `StrategyCompiler`, `StrategyBacktestService`, immutable artifact store, and Active Strategy Resolver. Add one batch aggregate and event chain, an explicit three-view point-in-time panel boundary, and a deterministic `factor-family-equal-v1` compiler. The batch service orchestrates existing authorities; it does not implement a second Judge or backtester.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy/SQLite, pandas/numpy, pytest, React 19, TypeScript 7, Vitest, Vite.

## Global Constraints

- Work only in `/Users/weiyuan/jinrong/.worktrees/macos-apple-silicon-app` on `codex/macos-apple-silicon-app`.
- Preserve all pre-existing uncommitted work and do not build a macOS package in this change.
- Use LIVE point-in-time inputs only. Never replace unavailable authority with demo data, current-only membership, forward-filled fundamentals, or shortened holdouts.
- Run each production change through RED, GREEN, REFACTOR. Record the expected RED failure in the task notes before implementing.
- Do not activate a challenger and do not send orders. Daily decisions change only after the existing explicit human activation path.
- Never expose credentials, raw internal exceptions, or local absolute artifact paths through the API.

---

## Task 1: Freeze the ten-candidate template as a domain authority

**Files:**
- Create: `backend/src/us_stock_quant/domain/factor_discovery.py`
- Test: `backend/tests/domain/test_factor_discovery.py`

- [ ] Write tests for `public_evidence_ten_v1()` returning exactly ten unique canonical `FactorRecipe` values in the approved order, families, dependencies, directions, horizons, 1%/99% winsorization, and one-session lag policy.
- [ ] Run `backend/.venv/bin/pytest backend/tests/domain/test_factor_discovery.py -q` and confirm failure because the module/API does not exist.
- [ ] Implement immutable `DiscoveryCandidateTemplate`, `FactorDiscoveryTemplate`, `FactorDiscoveryState`, and `public_evidence_ten_v1()` using existing DSL value types from `domain/research_protocol.py`.
- [ ] Add canonical template JSON/checksum validation so a formula, order, policy, or version change changes the checksum.
- [ ] Re-run the focused test and keep it green after removing duplicated recipe construction.

## Task 2: Make the three time partitions explicit and non-leaking

**Files:**
- Modify: `backend/src/us_stock_quant/domain/research_protocol.py`
- Modify: `backend/src/us_stock_quant/application/quant_research_adapters.py`
- Modify: `backend/src/us_stock_quant/application/point_in_time.py`
- Modify: `backend/src/us_stock_quant/application/strategy_backtests.py`
- Test: `backend/tests/application/test_quant_research_adapters.py`
- Test: `backend/tests/application/test_point_in_time.py`
- Test: `backend/tests/application/test_strategy_backtests.py`
- Test: `backend/tests/domain/test_research_protocol.py`

- [ ] Add RED tests proving raw history below `252 warm-up + 1260 development + 252 factor holdout + 60 outcome embargo + 252 strategy holdout` sessions is blocked, the authority manifest records all ordered non-overlapping regions, and the Agent manifest contains neither holdout dates nor raw files.
- [ ] Add RED tests for `PanelView.AGENT`, `PanelView.FACTOR_JUDGE`, and `PanelView.STRATEGY_BACKTEST`: visible session axes must be development only, development plus factor holdout, and all three partitions respectively; forward outcomes must not cross a hidden boundary.
- [ ] Run the four focused test files and confirm failures are caused by the absent partition/view contract.
- [ ] Add `strategy_holdout_sessions=252` to the fixed protocol identity and introduce the closed `PanelView` enum.
- [ ] Change `NorthstarResearchContextExporter.freeze()` to preserve the complete authority axis, build point-in-time membership for the complete axis, and write explicit development/factor-holdout/strategy-holdout partition lists. Keep `agent-context.json` summary-only.
- [ ] Replace boolean visibility decisions in `PointInTimePanelBuilder` with explicit `view`, retaining a compatibility adapter only at existing call sites while migrating them in this task.
- [ ] Extend `ResearchPanel` and `StrategyBacktestInputs` validation/checksums to bind all visible partitions and reject overlap, gaps, stale manifests, hidden-boundary outcomes, and a strategy backtest that receives the factor holdout as its final holdout.
- [ ] Update Factor development to use `AGENT`, Factor Judge to use `FACTOR_JUDGE`, and strategy input authority to use `STRATEGY_BACKTEST`, with walk-forward folds built only from pre-outer-holdout sessions.
- [ ] Re-run focused tests and refactor shared partition validation without weakening existing Judge thresholds.

## Task 3: Persist the immutable batch and append-only event chain

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/factor_discovery_schema_v0030.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Modify: `backend/src/us_stock_quant/infrastructure/schema_revision.py`
- Create: `backend/tests/infrastructure/test_factor_discovery_schema.py`
- Modify: `backend/tests/infrastructure/test_data_authority_migration.py`

- [ ] Write RED migration tests for upgrade from revision `20260902_0029`, three new tables, foreign keys/check constraints/indexes, immutable update/delete triggers, event `(batch_id, sequence)` uniqueness, and downgrade back to 0029 without touching older data.
- [ ] Implement `FactorDiscoveryBatchORM`, `FactorDiscoveryCandidateORM`, and `FactorDiscoveryEventORM` with JSON/checksum fields and closed status/event constraints from the approved design.
- [ ] Implement idempotent v0030 upgrade/downgrade helpers, install trigger SQL, register the three tables in schema parity/immutable-table checks, and advance `CURRENT_SCHEMA_REVISION` to `20260903_0030`.
- [ ] Re-run focused migration tests on both empty and upgraded temporary SQLite databases.

## Task 4: Reserve all ten semantic trials atomically

**Files:**
- Modify: `backend/src/us_stock_quant/application/factor_research.py`
- Test: `backend/tests/application/test_factor_trial_ledger.py`

- [ ] Write RED tests for `AgentTrialLedger.reserve_batch(run_id, context_id, count=10)`: all reservations are committed together, sequences are contiguous, an identical replay returns the same IDs, partial/open prior state is rejected, and no proposal/completion is required between reservations in this one atomic preregistration operation.
- [ ] Implement `reserve_batch` under one `BEGIN IMMEDIATE` transaction, using the existing reservation identity/checksum functions and execution fence validation.
- [ ] Ensure ordinary `reserve()` retains its sequential rule and batch reservation cannot run after a candidate lock.
- [ ] Re-run ledger tests and refactor shared reservation construction.

## Task 5: Implement durable batch registration, independent Judge execution, and recovery

**Files:**
- Create: `backend/src/us_stock_quant/application/factor_discovery.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/factor_evidence.py`
- Create: `backend/tests/application/test_factor_discovery.py`
- Modify: `backend/tests/application/test_factor_evidence.py`

- [ ] Write RED tests for `FactorDiscoveryService.create(template_id, idempotency_key)`, `run(batch_id)`, `resume(batch_id)`, `get(batch_id)`, and `list(limit, cursor)`, including immutable replay and template/context checksum verification.
- [ ] Write RED tests proving each recipe is registered as its own Factor Version/proposal/evaluation; one rejected, blocked, or failed candidate does not prevent later candidates from reaching terminal state; every transition appends a checksum-linked event.
- [ ] Write RED recovery tests proving only execution `failed` resumes with the same trial/evaluation reservation; `rejected` and `blocked` cannot be retried; corrupted event chains or changed context/Judge identities become non-retryable authority failures.
- [ ] Implement batch/candidate/event read models and repositories inside `FactorDiscoveryService`, using existing canonical checksum helpers and transactions.
- [ ] Orchestrate the existing Factor registration, development evaluation, fixed Judge, and artifact verification one candidate at a time. Catch known coverage/authority insufficiency as `blocked`, gate failures as `rejected`, and provider/process/database/artifact failures as safe-coded `failed` without leaking exception text.
- [ ] Correct `FactorEvidenceService._state()` so persisted `blocked` and `failed` verdicts remain distinguishable instead of being projected as `rejected`.
- [ ] Bind the service in `Container.build()`, recover interrupted batches during startup, and close any owned executor on shutdown.
- [ ] Re-run focused application tests and verify every terminal candidate exposes an immutable evidence ID or a safe failure code.

## Task 6: Compile the qualified-family blend without outcome optimization

**Files:**
- Create: `backend/src/us_stock_quant/application/factor_blend.py`
- Modify: `backend/src/us_stock_quant/application/strategy_compiler.py`
- Modify: `backend/src/us_stock_quant/application/factor_discovery.py`
- Create: `backend/tests/application/test_factor_blend.py`
- Modify: `backend/tests/application/test_strategy_compiler.py`

- [ ] Write RED tests for `FactorFamilyEqualCompiler.compile(batch_id)`: only qualified candidates are eligible, correlation uses development/walk-forward OOS returns only, pairs above 0.85 retain the higher robustness lower bound with frozen-order tie-break, weights are equal by family then equal within family, and fewer than three families yields `blocked_insufficient_families`.
- [ ] Add RED tests that perturb factor-holdout and outer-holdout returns and prove selected identities/weights do not change.
- [ ] Implement a deterministic selection result containing included/excluded reason codes, family weights, correlation evidence checksum, and source evaluation IDs.
- [ ] Pass the result to the existing `StrategyCompiler` as a canonical `StrategyRecipe` using `biweekly`, the active strategy target size, and `northstar-hard-risk-v1`; never create a version when the minimum-family gate fails.
- [ ] Append batch events for blend blocked/created and store the challenger Strategy Version ID without activating it.
- [ ] Re-run focused tests and verify weight sums and checksums are deterministic across process restarts.

## Task 7: Run the challenger on the independent outer holdout

**Files:**
- Modify: `backend/src/us_stock_quant/application/strategy_backtests.py`
- Modify: `backend/src/us_stock_quant/application/factor_discovery.py`
- Modify: `backend/src/us_stock_quant/application/factor_lifecycle.py`
- Test: `backend/tests/application/test_strategy_backtests.py`
- Test: `backend/tests/application/test_factor_discovery.py`
- Test: `backend/tests/application/test_factor_lifecycle.py`
- Test: `backend/tests/integration/test_automatic_factor_lifecycle.py`

- [ ] Write RED tests proving the strategy backtest evaluates development folds before opening exactly 252 outer-holdout sessions, binds a one-time outer-holdout checksum, and compares candidate with formal strategy, SPY, and point-in-time equal weight under base/cost/delay/capacity scenarios.
- [ ] Write RED tests proving a passed backtest creates only `strategy_candidate`, then existing shadow state, and leaves the Active Strategy Resolver unchanged until explicit human activation.
- [ ] Implement the outer-holdout input binding and one-time completion guard in the existing Strategy Backtest trial authority; do not copy simulator logic.
- [ ] Schedule the existing factor lifecycle only after the batch blend is created; map failed gates to existing safe failure codes and retain full partition artifacts.
- [ ] Re-run focused and lifecycle integration tests.

## Task 8: Expose strict batch APIs and safe failure semantics

**Files:**
- Create: `backend/src/us_stock_quant/api/routes/factor_discovery.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/errors.py`
- Create: `backend/tests/api/test_factor_discovery_endpoints.py`

- [ ] Write RED endpoint tests for create, paginated list, detail, and failed-only resume, including strict template/idempotency validation, 404, 409, safe 422/503 messages, and absence of exception/local-path/credential leakage.
- [ ] Define Pydantic request/response models for batch counts, candidate states, immutable IDs/checksums, factor/evaluation/evidence links, blend selection, and challenger strategy.
- [ ] Implement `/api/v1/research/factor-discovery-batches` routes using the container service. Return `202` for accepted execution, `200` for reads, `409` for immutable conflicts, and fixed public error codes for blocked/failed states.
- [ ] Register the router and re-run the API tests plus existing research-promotion endpoint tests.

## Task 9: Add the truthful web batch, valid-factor, failed-factor, and blend views

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/features/research/ResearchPage.tsx`
- Create: `frontend/src/features/research/FactorDiscoveryBatches.tsx`
- Modify: `frontend/src/features/research/FactorLibrary.tsx`
- Modify: `frontend/src/styles/research.css`
- Modify: `frontend/src/features/research/ResearchPage.test.tsx`
- Modify: `frontend/src/features/research/FactorLibrary.test.tsx`
- Create: `frontend/src/features/research/FactorDiscoveryBatches.test.tsx`

- [ ] Write RED component tests for creating the fixed template batch, displaying `通过/拒绝/阻断/执行失败` counts, surviving refresh, opening each factor evidence page, and showing a resume action only for retryable execution failures.
- [ ] Write RED tests that `blocked`, `failed`, and `rejected` use different labels; batch completion never says all factors are valid; missing evidence never renders a pass badge; fewer than three qualified families explains why no challenger exists.
- [ ] Add strict TypeScript contracts/validators and client methods for the four batch APIs.
- [ ] Add a `batches` research tab and implement a compact master/detail view with ten candidate rows, immutable evidence links/checksums, first failed gate, family blend inclusion/exclusion reasons, and three benchmark labels.
- [ ] Extend Factor Library filters to `blocked` and `failed`, retain the reference category, and render the corrected backend lifecycle state.
- [ ] Re-run focused Vitest tests, `npm run typecheck`, and `npm run build` from `frontend/`.

## Task 10: Full regression, real LIVE web acceptance, and evidence handoff

**Files:**
- Create: `scripts/verify-ten-factor-discovery.py`
- Create: `backend/tests/scripts/test_verify_ten_factor_discovery.py`
- Modify: `README.md`

- [ ] Write RED script tests for machine-readable pass/blocked/fail output, immutable batch/event-chain verification, exact ten trial reservations, partition disjointness, evidence artifact checksums, blend weights, outer-holdout binding, and unchanged active strategy.
- [ ] Implement the read-only verifier against a supplied runtime/database path; never print secret values or guess artifact URLs.
- [ ] Document the ten-factor batch, three-layer partition, result meanings, human activation boundary, and honest blocked outcome in `README.md`.
- [ ] Run backend focused suites, then `backend/.venv/bin/pytest backend/tests -q`, `backend/.venv/bin/ruff check backend/src backend/tests`, frontend Vitest, typecheck, build, `git diff --check`, and the repository secret scan.
- [ ] Start the normal web backend/frontend (not the macOS packager), create one real LIVE batch, and poll it to a truthful terminal/partial state. Run `scripts/verify-ten-factor-discovery.py` against that exact batch.
- [ ] In the browser, inspect batch summary, all ten candidate rows, at least one single-factor detail, failed/blocked reason rendering, blend evidence when eligible, and confirm Today's Active Strategy ID did not change.
- [ ] Report exact qualified/rejected/blocked/failed counts, factor/evaluation/backtest IDs, data cutoff, benchmark results, commands and pass counts. If source coverage prevents a real backtest, report `blocked` with the exact gap and do not claim the feature or factor is empirically validated.
