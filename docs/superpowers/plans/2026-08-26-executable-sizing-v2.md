# Executable Sizing V2 Implementation Plan

> **Required sub-skill:** Use `superpowers:executing-plans` to implement this plan task by task. Use `superpowers:test-driven-development` for every behavior change.

**Goal:** Turn formal target weights into honest manual order recommendations constrained by the user's actual cash and declared execution capabilities, while keeping risk-budget research isolated from the active baseline.

**Architecture:** Persist a versioned execution profile per account. A pure deterministic sizing engine consumes target weights, ledger truth, prices, sector metadata, and the active readiness assessment; it emits research targets and executable recommendations as separate fields. Equal weight stays the production baseline. A Ledoit-Wolf inverse-volatility challenger is research-only and cannot affect executable recommendations until it passes existing point-in-time and promotion gates.

**Tech stack:** Python 3.12, Decimal, NumPy/Pandas, SQLAlchemy 2, FastAPI/Pydantic, pytest, React 19, TypeScript, Vitest.

---

## Task 1: Define and persist execution profiles

**Files:**
- Create: `backend/src/us_stock_quant/domain/execution_profile.py`
- Create: `backend/tests/domain/test_execution_profile.py`
- Create: `backend/src/us_stock_quant/infrastructure/execution_profile_schema_v0020.py`
- Create: `backend/alembic/versions/20260826_0020_execution_profiles.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Create: `backend/src/us_stock_quant/infrastructure/execution_profile_repositories.py`
- Create: `backend/tests/infrastructure/test_execution_profile_schema.py`

- [ ] Write failing tests for whole/fractional share modes, quantity increment, minimum notional, cash buffer, rebalance band, fees, and unsettled-sale policy.
- [ ] Reject guessed defaults for share mode: exact executable quantities require an explicit current profile.
- [ ] Persist immutable profile versions with one active version per account and a checksum.
- [ ] Re-run focused tests and commit: `feat: add versioned execution profiles`

## Task 2: Implement deterministic executable sizing

**Files:**
- Create: `backend/src/us_stock_quant/domain/execution_sizing.py`
- Create: `backend/tests/domain/test_execution_sizing.py`

- [ ] Write failing table-driven tests for whole-share rounding, fractional increments, fee reserve, minimum notional, cash buffer, no-trade bands, maximum position/sector exposure, insufficient cash, sell-before-buy ordering, and unavailable prices.
- [ ] Assert the engine never spends beyond settled cash plus explicitly allowed proceeds.
- [ ] Assert `research_target_*` is retained while `executable_*` is null for research-only/unavailable readiness.
- [ ] Implement pure Decimal-based sizing and reason codes; do not create or submit broker orders.
- [ ] Re-run focused tests and commit: `feat: calculate executable manual quantities`

## Task 3: Connect sizing to account truth and Today Decision V3

**Files:**
- Create: `backend/src/us_stock_quant/application/execution_sizing.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/holding_decisions.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Create: `backend/src/us_stock_quant/infrastructure/today_decision_schema_v0021.py`
- Create: `backend/alembic/versions/20260826_0021_today_decision_v3.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Create: `backend/tests/application/test_execution_sizing.py`
- Modify: `backend/tests/application/test_holding_decisions.py`
- Modify: `backend/tests/application/test_today_decision.py`

- [ ] Write failing application tests proving sizing consumes ledger cash/positions, active execution-profile version, the same persisted readiness checksum, and one immutable price snapshot.
- [ ] Persist Today V3 research targets, executable recommendations, constraint reasons, account snapshot id, profile id, price timestamp, and readiness id.
- [ ] For users without an account/profile, preserve the existing research target behavior but label it clearly and omit exact executable quantities.
- [ ] Re-run focused tests and commit: `feat: publish executable today decision v3`

## Task 4: Add execution-profile APIs and actionable UI

**Files:**
- Modify: `backend/src/us_stock_quant/api/routes/accounts.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/tests/api/test_account_endpoints.py`
- Modify: `backend/tests/api/test_endpoints.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Create: `frontend/src/features/portfolio/ExecutionProfilePanel.tsx`
- Create: `frontend/src/features/portfolio/ExecutionProfilePanel.test.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.test.tsx`

- [ ] Write failing API/UI tests for explicit profile setup, version history, whole/fractional display, cash-constrained recommended shares/USD, no-trade reasons, and research-only labels.
- [ ] Implement profile UI and separate “研究目标” from “可执行建议”.
- [ ] Never render a BUY/SELL quantity as executable unless readiness is `manual_actionable` and all authority ids are present.
- [ ] Re-run focused tests and commit: `feat: show cash constrained manual actions`

## Task 5: Add a research-only risk-budget challenger

**Files:**
- Create: `backend/src/us_stock_quant/domain/risk_budget.py`
- Create: `backend/tests/domain/test_risk_budget.py`
- Create: `backend/src/us_stock_quant/application/risk_budget_research.py`
- Create: `backend/tests/application/test_risk_budget_research.py`
- Modify: `backend/src/us_stock_quant/application/quant_research.py`
- Modify: `backend/tests/application/test_quant_research.py`

- [ ] Write failing tests for sample covariance instability, shrinkage covariance, bounded inverse-volatility weights, missing-history rejection, turnover, and deterministic results.
- [ ] Implement Ledoit-Wolf-style shrinkage using NumPy with the shrinkage coefficient and input window recorded in the artifact; do not add an opaque runtime dependency.
- [ ] Register the candidate as a research trial only and route it through existing walk-forward, point-in-time, cost, DSR/PBO, and promotion gates.
- [ ] Assert it cannot become the formal strategy merely because the computation succeeds.
- [ ] Re-run focused tests and commit: `feat: research shrinkage risk budget challenger`

## Task 6: Subsystem and end-to-end verification

- [ ] Run all execution-profile, sizing, Today V3, holding decision, risk-budget, account API, and UI tests.
- [ ] Run full backend test suite and Ruff.
- [ ] Run full frontend Vitest suite, TypeScript check, production build, and Playwright E2E.
- [ ] Migrate a copy of the real local runtime, configure a whole-share profile, generate Today, and verify every executable amount is cash-feasible and traceable to account/profile/price/readiness ids.
- [ ] Repeat with no profile and verify exact executable quantities disappear while research targets remain.
- [ ] Restart the application and verify account replay, readiness, Today decisions, news scheduler shutdown, and historical pages survive persistence.
- [ ] Run `git diff --check`, scan tracked files for secrets/runtime databases, review the complete diff, push to `us-stock`, and create a PR against `main` only after every local gate passes.

