# Signal Outcome Closure Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generate immutable `price-baseline-v2` LIVE observation signals and automatically settle due 1/5/20-session absolute and SPY-relative outcomes without fabricating future evidence.

**Architecture:** Add an append-only baseline-price column and benchmark return to the existing signal records, then keep deterministic signal generation and outcome settlement in a focused application service. LIVE refresh runs screening, generates the monthly price-strategy signal when due, and settles only horizons whose actual future sessions and closes exist. Strategy evidence counts only fully settled 20-session baseline batches, and the research UI shows observation coverage without implying trade readiness.

**Tech Stack:** Python 3.12, pandas, SQLAlchemy 2, Alembic, FastAPI/Pydantic, pytest, React 19, TypeScript, Vitest, Playwright.

## Global Constraints

- Never backfill outcomes with current prices or calendar-day approximations; use exact future completed trading sessions from the immutable snapshot bars.
- Never mutate old signals, outcomes, backtests, or evidence.
- Generate at most one `price-baseline-v2` batch per snapshot/session/parameter tuple.
- Persist signal baseline adjusted close, outcome absolute return, and SPY-relative return.
- Until at least 20 independent baseline batches have a 20-session outcome, evidence remains `research_only`.
- LIVE refresh failures must not replace the previous usable snapshot or create partial outcomes.
- No broker, order, auto-trading, or investment-advice interfaces.

---

### Task 1: Extend immutable signal evidence schema

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Create: `backend/alembic/versions/20260813_0007_signal_outcome_evidence.py`
- Modify: `backend/tests/infrastructure/test_immutability.py`
- Create: `backend/tests/infrastructure/test_signal_outcome_migration.py`

**Interfaces:**
- `SignalORM.reference_price: float | None`
- `SignalOutcomeORM.benchmark_return: float | None`
- Existing rows remain readable with null evidence; new baseline signals require non-null reference prices in the application layer.

- [x] Write migration and immutability tests that fail before revision `0007` exists.
- [x] Run the focused tests and confirm the expected missing-column/revision RED.
- [x] Add the two nullable columns and upgrade/downgrade/re-upgrade migration while preserving rows and triggers.
- [x] Run the focused tests and confirm GREEN.
- [x] Commit `feat: store signal outcome evidence`.

### Task 2: Implement deterministic baseline signals and due outcomes

**Files:**
- Create: `backend/src/us_stock_quant/application/signal_observation.py`
- Modify: `backend/src/us_stock_quant/domain/signals.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Test: `backend/tests/domain/test_signals.py`
- Create: `backend/tests/application/test_signal_observation.py`

**Interfaces:**
- `price_baseline_candidates(bars, benchmark, universe, session, target_size) -> tuple[PriceSignalCandidate, ...]`
- `SignalObservationService.generate(mode: DataMode) -> str | None`
- `SignalObservationService.settle_due(mode: DataMode) -> int`
- Horizons are exact session offsets 1, 5, and 20 after the batch session; returns are `future_adjusted_close / reference_price - 1` and benchmark return is the same calculation for SPY.

- [x] Write domain tests for as-of-only ranking, exact reference close, deterministic order, and missing-price exclusion.
- [x] Run them and confirm missing API RED.
- [x] Implement the minimum pure candidate function and confirm domain GREEN.
- [x] Write service tests for monthly-only LIVE generation, idempotency, due-only settlement, partial ticker evidence, SPY-relative return, and transaction rollback.
- [x] Run them and confirm missing service RED.
- [x] Implement the application service with one transaction per generated batch and one transaction per settlement pass.
- [x] Run service/domain tests and confirm GREEN.
- [x] Commit `feat: close live signal outcomes`.

### Task 3: Wire refresh, CLI, API, and research presentation

**Files:**
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/api/routes/system.py`
- Modify: `backend/src/us_stock_quant/api/routes/research.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/cli.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/features/research/SignalJournal.tsx`
- Test: `backend/tests/application/test_live_refresh.py`
- Test: `backend/tests/application/test_services.py`
- Test: `backend/tests/api/test_endpoints.py`
- Test: `frontend/src/api/client.test.ts`
- Test: `frontend/src/features/research/ResearchPage.test.tsx`

**Interfaces:**
- Every successful LIVE refresh creates screening, conditionally generates the baseline observation, and settles due outcomes.
- `POST /api/v1/research/signals` accepts a strict strategy enum and defaults to `price-baseline-v2`.
- Signal reads expose `reference_price` and each outcome exposes nullable `benchmark_return`.
- CLI `refresh-live` performs the same complete workflow as the API.

- [x] Write failing refresh/API/client/UI tests for the complete workflow and strict response fields.
- [x] Run focused backend/frontend tests and confirm behavior RED.
- [x] Wire the observation service into the container, refresh route, CLI, and research routes.
- [x] Update strict schemas/decoders and show absolute plus SPY-relative returns in the journal.
- [x] Run focused backend/frontend tests and confirm GREEN.
- [x] Commit `feat: expose live signal evidence`.

### Task 4: Verify, operate on real data, and document honest readiness

**Files:**
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/data-methodology.md`
- Modify: `docs/operations.md`
- Test: `backend/tests/integration/test_strategy_validation.py`
- Test: `frontend/e2e/demo-workflow.spec.ts`

**Interfaces:**
- Documentation distinguishes implemented automatic closure from naturally pending horizons.
- Real runtime migration and refresh do not read or print credentials.

- [x] Add failing acceptance assertions for no fabricated outcome and evidence staying `research_only` below 20 mature batches.
- [x] Update docs and E2E copy; run focused acceptance tests GREEN.
- [x] Run Alembic upgrade/downgrade/re-upgrade on a temporary database.
- [x] Run `make verify`, `make e2e`, secret scan, and `git diff --check`.
- [x] Commit `docs: operate signal outcome closure`.
- [ ] Merge locally after verification, migrate the real runtime, execute official smoke, refresh LIVE data, run V2, inspect DB/API/UI evidence, then push the independent `us-stock-quant` subtree.
