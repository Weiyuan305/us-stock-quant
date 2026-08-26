# Decision Readiness And Runtime Implementation Plan

> **Required sub-skill:** Use `superpowers:executing-plans` to implement this plan task by task. Use `superpowers:test-driven-development` for every behavior change.

**Goal:** Give every Today/company/research surface one authoritative, versioned readiness result and guarantee that background news-provider failures cannot crash application shutdown.

**Architecture:** Add a focused `DecisionReadinessService` that composes existing snapshot, factor, strategy, account, execution, and capital evidence without inventing missing evidence. Persist the assessment checksum with each Today decision, expose the same object through all decision surfaces, and treat provider backfill exhaustion as a recorded provider degradation. The service keeps capital maturity separate from actionability: verified manual quantities remain actionable when the formal strategy, market data, account, and execution profile are complete.

**Tech stack:** Python 3.12, FastAPI, SQLAlchemy 2, SQLite/Alembic, Pydantic 2, pytest, React 19, TypeScript, Vitest.

---

## Task 1: Lock the readiness contract in domain tests

**Files:**
- Create: `backend/src/us_stock_quant/domain/decision_readiness.py`
- Create: `backend/tests/domain/test_decision_readiness.py`

- [ ] Write failing tests for the three states: `manual_actionable`, `research_only`, and `unavailable`.
- [ ] Assert incomplete formal strategy gates/backtest, missing account truth, missing execution profile, stale primary evidence, and missing factor coverage produce explicit reason codes.
- [ ] Assert capital maturity is returned separately and does not downgrade an otherwise complete manual decision.
- [ ] Assert the checksum is stable for semantically identical input and changes when any authority dimension changes.
- [ ] Run `backend/.venv/bin/pytest backend/tests/domain/test_decision_readiness.py -q` and confirm RED.
- [ ] Implement immutable readiness dataclasses, enumerations, normalized serialization, and SHA-256 checksum.
- [ ] Re-run the focused test and confirm GREEN.
- [ ] Commit: `feat: define decision readiness authority`

## Task 2: Persist readiness authority with Today decisions

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/decision_readiness_schema_v0018.py`
- Create: `backend/alembic/versions/20260826_0018_decision_readiness.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Modify: `backend/src/us_stock_quant/infrastructure/repositories.py`
- Create: `backend/tests/infrastructure/test_decision_readiness_schema.py`
- Modify: `backend/tests/infrastructure/test_database.py`

- [ ] Write failing migration/parity tests for `decision_readiness_assessments` and `today_decisions.readiness_assessment_id`.
- [ ] Require immutable assessment payloads keyed by checksum; prohibit deleting an assessment referenced by a decision.
- [ ] Run the focused migration tests and confirm RED.
- [ ] Add schema authority, ORM mappings, Alembic migration, database compatibility/parity checks, and repository read/write methods.
- [ ] Re-run the focused migration tests and confirm GREEN.
- [ ] Commit: `feat: persist versioned decision readiness`

## Task 3: Compose real readiness from current authorities

**Files:**
- Create: `backend/src/us_stock_quant/application/decision_readiness.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/company_decisions.py`
- Modify: `backend/src/us_stock_quant/application/quant_research.py`
- Create: `backend/tests/application/test_decision_readiness.py`
- Modify: `backend/tests/application/test_today_decision.py`
- Modify: `backend/tests/application/test_company_decisions.py`

- [ ] Write failing application tests proving all three surfaces receive the same checksum and reasons for the same decision session.
- [ ] Cover the actual bootstrap-strategy case: no promoted gate/backtest evidence must be `research_only`, never “officially executable”.
- [ ] Cover holding-overlay factors: absent quality/value inputs must be reported as absent factor groups, not described as positive evidence.
- [ ] Cover complete manual evidence with immature capital history: state remains `manual_actionable`, capital state remains immature.
- [ ] Implement authority adapters over current repositories and wire the service through the container.
- [ ] Attach the assessment at Today decision creation; have company and research views load the persisted assessment instead of recomputing divergent summaries.
- [ ] Re-run focused application tests and commit: `feat: unify decision readiness across research surfaces`

## Task 4: Expose one strict API contract and truthful UI

**Files:**
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/today.py`
- Modify: `backend/src/us_stock_quant/api/routes/stocks.py`
- Modify: `backend/src/us_stock_quant/api/routes/research.py`
- Modify: `backend/tests/api/test_endpoints.py`
- Modify: `backend/tests/api/test_quant_research_endpoints.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.test.tsx`
- Modify: `frontend/src/features/research/ResearchOverview.tsx`
- Modify: `frontend/src/features/research/ResearchPage.test.tsx`

- [ ] Write failing API and UI tests for the readiness badge, explicit blockers, assessment timestamp/checksum, and truthful factor coverage.
- [ ] Ensure action cards never render executable shares/notional from research-only targets.
- [ ] Implement strict response models and a compact shared readiness presentation.
- [ ] Run focused backend and frontend tests and commit: `feat: show authoritative decision readiness`

## Task 5: Isolate news-provider failures from runtime lifecycle

**Files:**
- Modify: `backend/src/us_stock_quant/application/news_scheduler.py`
- Modify: `backend/src/us_stock_quant/infrastructure/alpaca_news_provider.py`
- Modify: `backend/tests/application/test_news_scheduler.py`
- Modify: `backend/tests/infrastructure/test_alpaca_news_provider.py`
- Modify: `backend/tests/api/test_health.py`

- [ ] Write a failing regression test reproducing `Alpaca News backfill page limit exceeded` inside the polling task followed by `stop()`.
- [ ] Assert the provider cursor records a bounded degraded/circuit-open state, cancellation completes, and application shutdown succeeds.
- [ ] Implement expected provider-failure containment in the scheduler loop; keep unexpected programmer failures observable without raising them from `stop()` after they have been recorded.
- [ ] Bound Alpaca pagination with an explicit partial outcome instead of an uncaught lifecycle exception.
- [ ] Run the focused scheduler/provider/lifespan tests and commit: `fix: contain background news failures at shutdown`

## Task 6: Subsystem verification

- [ ] Run `backend/.venv/bin/pytest backend/tests/domain/test_decision_readiness.py backend/tests/infrastructure/test_decision_readiness_schema.py backend/tests/application/test_decision_readiness.py backend/tests/application/test_today_decision.py backend/tests/application/test_company_decisions.py backend/tests/application/test_news_scheduler.py backend/tests/infrastructure/test_alpaca_news_provider.py backend/tests/api/test_endpoints.py backend/tests/api/test_quant_research_endpoints.py backend/tests/api/test_health.py -q`.
- [ ] Run `backend/.venv/bin/ruff check backend/src backend/tests`.
- [ ] Run `npm test -- --run src/features/today/TodayPage.test.tsx src/features/stocks/StockDetailPage.test.tsx src/features/research/ResearchPage.test.tsx` in `frontend`.
- [ ] Run `git diff --check`.
- [ ] Record any provider-entitlement or evidence-maturity limitation as an external state; never replace it with demo data.

