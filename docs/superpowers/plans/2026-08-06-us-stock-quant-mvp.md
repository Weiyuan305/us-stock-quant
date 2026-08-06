# US Stock Quant MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Deliver a local-first, Apple-style US-stock screening and portfolio research web application that works end-to-end with deterministic offline demo data and can refresh free live data without ever mixing demo and live snapshots.

**Architecture:** A React/TypeScript/Vite client consumes a versioned FastAPI API. Application services orchestrate a framework-independent Python quant domain. SQLAlchemy/SQLite stores metadata and immutable research records; Parquet stores normalized market snapshots. Provider, repository, and optional Qlib adapters isolate infrastructure so the core runs without network access or Qlib.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, SQLAlchemy 2, Alembic, pandas, NumPy, PyArrow, yfinance, exchange-calendars, pytest, Ruff; React, TypeScript, Vite, React Router, Motion, Vitest, Testing Library, Playwright; SQLite and Parquet.

## Global Constraints

- Use `/Users/weiyuan/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3` to create `backend/.venv`; system Python 3.14 is not supported by the optional Qlib integration.
- Follow red-green-refactor for every production behavior: create one focused failing test, run it and confirm the expected failure, implement the minimum code, rerun the focused test, then refactor only while green.
- Keep `us_stock_quant.domain` free of FastAPI, SQLAlchemy, yfinance, file-system, and Qlib imports.
- Persist a `mode` of `demo` or `live` on every snapshot, screening, backtest, experiment, and signal batch. Reject cross-mode joins.
- Never create a screening or signal from `stale` or `blocked` data. A partial stock is excluded with a reason; it does not block healthy symbols.
- Make immutable research records enforceable at the database level. Notes and forward outcomes live in separate append-only tables.
- All timestamps are timezone-aware UTC; trading dates are NYSE session dates.
- All JSON APIs use snake_case, typed error envelopes, and `/api/v1` paths.
- Desktop and mobile use one responsive information architecture. Mobile switches the four primary destinations to a bottom tab bar; stock detail remains contextual.
- Use system fonts, `#0066cc` accent, `#1d1d1f` ink, `#f5f5f7` page background, 44 px minimum touch targets, restrained motion, and reduced-motion/reduced-transparency fallbacks.
- Do not add broker connectivity, order execution, intraday trading, options, news sentiment, cloud notebooks, or a visual strategy builder in this milestone.
- Before each commit run the focused tests named in that task plus `git diff --check`. Stage only paths under `us-stock-quant` that belong to the task.

---

## Task 1: Bootstrap the repository and executable skeleton

**Files:**

- Create: `.gitignore`
- Modify: `README.md`
- Create: `Makefile`
- Create: `backend/pyproject.toml`
- Create: `backend/src/us_stock_quant/__init__.py`
- Create: `backend/src/us_stock_quant/api/app.py`
- Create: `backend/tests/api/test_health.py`
- Create: `frontend/package.json`
- Create: `frontend/tsconfig.json`
- Create: `frontend/tsconfig.app.json`
- Create: `frontend/vite.config.ts`
- Create: `frontend/vitest.setup.ts`
- Create: `frontend/index.html`
- Create: `frontend/src/main.tsx`
- Create: `frontend/src/app/App.tsx`
- Create: `frontend/src/app/App.test.tsx`
- Create: `frontend/src/styles/tokens.css`
- Create: `frontend/src/styles/global.css`

- [x] **Step 1: Create the Python 3.12 environment and dependency manifest**

Run:

```bash
cd /Users/weiyuan/jinrong/us-stock-quant/backend
/Users/weiyuan/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 -m venv .venv
.venv/bin/python -m pip install -U pip
.venv/bin/pip install -e '.[dev]'
```

`pyproject.toml` must expose `us-stock-quant-api = "us_stock_quant.api.app:run"`, use a `src` layout, require Python `>=3.12,<3.13`, and define an optional `qlib` extra so the default install never imports or installs Qlib.

- [x] **Step 2: Write the failing API health test**

```python
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app


def test_health_returns_versioned_service_identity() -> None:
    response = TestClient(create_app()).get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "us-stock-quant",
        "api_version": "v1",
    }
```

Run `backend/.venv/bin/pytest backend/tests/api/test_health.py -q` from the project root. Expected: FAIL because `us_stock_quant.api.app` does not exist.

- [x] **Step 3: Implement the minimal FastAPI application**

`create_app()` returns a configured FastAPI instance with `/api/v1/health`; `run()` starts uvicorn on `127.0.0.1:8000`. Keep construction separate from process startup for tests.

Run the focused test. Expected: `1 passed`.

- [x] **Step 4: Write the failing frontend shell test**

```tsx
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { App } from "./App";

it("shows the four primary destinations", () => {
  render(<MemoryRouter><App /></MemoryRouter>);
  for (const label of ["今日决策", "筛选股票", "我的持仓", "策略研究"]) {
    expect(screen.getAllByRole("link", { name: label }).length).toBeGreaterThan(0);
  }
});
```

Run `npm test -- --run src/app/App.test.tsx` in `frontend`. Expected: FAIL because the shell is missing.

- [x] **Step 5: Implement the minimal responsive shell and tokens**

Create the four routes with temporary semantic `<main>` headings, a desktop top navigation, and a mobile bottom navigation. Define color, typography, spacing, radius, motion, focus, reduced-motion, contrast, and reduced-transparency tokens. Avoid card drop shadows and decorative gradients.

Run the frontend focused test. Expected: PASS.

- [x] **Step 6: Add root developer commands and verify boot**

`Makefile` targets: `install`, `test`, `lint`, `api`, `web`, `demo`, and `verify`. `demo` must seed the database before starting API/web. Update the README with exact setup commands, free-data boundaries, and local-only status.

Run:

```bash
make test
git diff --check
```

Expected: backend and frontend tests pass.

- [x] **Step 7: Commit the skeleton**

```bash
git add us-stock-quant/.gitignore us-stock-quant/README.md us-stock-quant/Makefile us-stock-quant/backend us-stock-quant/frontend
git commit -m "chore: bootstrap US stock quant app"
```

---

## Task 2: Define domain contracts, trading sessions, and data-quality policy

**Files:**

- Create: `backend/src/us_stock_quant/domain/models.py`
- Create: `backend/src/us_stock_quant/domain/errors.py`
- Create: `backend/src/us_stock_quant/domain/calendar.py`
- Create: `backend/src/us_stock_quant/domain/data_quality.py`
- Create: `backend/tests/domain/test_calendar.py`
- Create: `backend/tests/domain/test_data_quality.py`

- [x] **Step 1: Test the domain data contracts and freshness transitions**

Create frozen dataclasses/enums for `DataMode`, `DataState`, `PriceBar`, `Fundamentals`, `UniverseMember`, `SnapshotRef`, `EligibilityResult`, and `ExclusionReason`. Tests must prove:

```python
assert classify_freshness(latest_session, latest_session) is DataState.FRESH
assert classify_freshness(latest_session, third_prior_session) is DataState.STALE
assert classify_freshness(latest_session, fourth_prior_session) is DataState.BLOCKED
```

Also assert that constructing a price bar with high below low or negative volume raises `DomainValidationError`.

Run both files. Expected: FAIL because the modules are absent.

- [x] **Step 2: Implement immutable models and the NYSE session calendar**

Wrap `exchange_calendars.get_calendar("XNYS")` behind `TradingCalendar`. Required methods: `latest_completed_session(now_utc)`, `previous_session(date)`, `next_session(date)`, and `session_distance(older, newer)`. The domain policy accepts a calendar protocol, not the concrete library.

- [x] **Step 3: Implement quality classification and per-symbol validation**

`classify_freshness` uses session distance: 0 = fresh, 1-3 = stale, >3 = blocked. `assess_price_series` detects insufficient rows, duplicate sessions, non-monotonic dates, impossible OHLC, nonpositive adjusted close, and coverage below 70%. Return typed issues rather than booleans.

- [x] **Step 4: Add mode-isolation tests**

Test `require_same_mode(*refs)` succeeds for all-demo or all-live refs and raises `ModeMismatchError` for any mixture. Error details must list the conflicting IDs and modes.

- [x] **Step 5: Verify and commit**

Run:

```bash
backend/.venv/bin/pytest backend/tests/domain/test_calendar.py backend/tests/domain/test_data_quality.py -q
backend/.venv/bin/ruff check backend/src backend/tests
git diff --check
git add us-stock-quant/backend/src/us_stock_quant/domain us-stock-quant/backend/tests/domain
git commit -m "feat: define market data quality domain"
```

Expected: all focused tests pass and Ruff reports no errors.

---

## Task 3: Implement factor calculation and the current screening engine

**Files:**

- Create: `backend/src/us_stock_quant/domain/statistics.py`
- Create: `backend/src/us_stock_quant/domain/factors.py`
- Create: `backend/src/us_stock_quant/domain/screening.py`
- Create: `backend/tests/domain/test_statistics.py`
- Create: `backend/tests/domain/test_factors.py`
- Create: `backend/tests/domain/test_screening.py`
- Create: `backend/tests/fixtures/factor_frame.csv`

- [x] **Step 1: Test winsorization and percentile scoring**

Use a fixture containing outliers, ties, missing values, and negative earnings. Assert 2.5/97.5 percentile clipping, deterministic mid-ranks for ties, values in `[0, 100]`, and preservation of missing values.

- [x] **Step 2: Implement statistical primitives**

Implement `winsorize_series`, `percentile_score`, `weighted_available_score`, annualized volatility, maximum drawdown, and beta. All functions reject an empty usable sample with `InsufficientDataError`.

- [x] **Step 3: Test exact raw-factor formulas**

Build deterministic price and fundamentals fixtures. Assert:

- momentum = 60% of 12-1 return plus 40% of 6-1 return, excluding the latest 21 sessions;
- quality subweights are 30/25/25/20;
- value subweights are 50/50 and negative earnings/FCF are mapped to the lowest valid cross-sectional raw rank;
- risk subweights are 40/35/25 using inverse volatility, inverse drawdown, and `1 / (1 + abs(beta))`.

- [x] **Step 4: Implement raw factors and normalized group scores**

Expose pure functions accepting pandas Series/DataFrames and frozen config dataclasses. Do not fetch data inside factor code. Attach `observed_at`, `source_session`, and coverage metadata to each factor result.

- [x] **Step 5: Test eligibility and composite screening**

Assert the engine excludes symbols with price below `$10`, 20-day median dollar volume below `$20M`, fewer than 252 sessions, coverage below 70%, or blocked data. For eligible symbols, assert group weights 35/25/15/25, reweighting only within the rules in the design spec, stable rank tiebreak by ticker, and statuses top 20 candidate / 21-40 watch / outside.

- [x] **Step 6: Implement screening results and explanations**

Each result includes total score, rank, group scores, raw and normalized factors, data coverage, status, top positive drivers, top risk driver, and typed exclusion reasons. Make screening deterministic for identical inputs.

- [x] **Step 7: Add a golden-result regression test**

Run the fixture twice in different input row orders and assert identical ticker ordering and serialized values. Store only concise expected output in the test, not a generated opaque snapshot.

- [x] **Step 8: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/domain/test_statistics.py backend/tests/domain/test_factors.py backend/tests/domain/test_screening.py -q
backend/.venv/bin/ruff check backend/src backend/tests
git diff --check
git add us-stock-quant/backend/src/us_stock_quant/domain us-stock-quant/backend/tests/domain us-stock-quant/backend/tests/fixtures
git commit -m "feat: add deterministic stock screening engine"
```

---

## Task 4: Implement target portfolio construction and portfolio risk

**Files:**

- Create: `backend/src/us_stock_quant/domain/portfolio.py`
- Create: `backend/src/us_stock_quant/domain/risk.py`
- Create: `backend/tests/domain/test_portfolio.py`
- Create: `backend/tests/domain/test_risk.py`

- [x] **Step 1: Test target construction rules**

Cover retained holdings, rank-31 removal, sector saturation, new additions, and insufficient candidates. Assert retained qualified holdings with rank <=30 are processed by score first, no sector exceeds five names, the target has at most 20 names at 5% each, and any unused weight becomes cash.

- [x] **Step 2: Implement `build_target_portfolio`**

Return `PortfolioPlan` with target positions and `ADD`, `RETAIN`, `REVIEW`, or `CASH` actions. Enforce total weight `1.0 ± 1e-12`, per-name max 5%, sector max 25%, and stable ordering.

- [x] **Step 3: Test portfolio diagnostics**

Use a small return matrix with a known covariance. Assert position/sector concentration, volatility, beta, drawdown, correlation matrix, marginal risk contribution, and contribution sum equals portfolio volatility within tolerance.

- [x] **Step 4: Implement risk and rebalance analysis**

`analyze_portfolio` accepts positions, prices, benchmark, sectors, and screening results. It returns current weights, risk metrics, factor exposures, concentration warnings, target actions, and turnover. Invalid tickers are reported separately rather than silently dropped.

- [x] **Step 5: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/domain/test_portfolio.py backend/tests/domain/test_risk.py -q
backend/.venv/bin/ruff check backend/src backend/tests
git diff --check
git add us-stock-quant/backend/src/us_stock_quant/domain us-stock-quant/backend/tests/domain
git commit -m "feat: add portfolio construction and risk analysis"
```

---

## Task 5: Implement market regime scoring

**Files:**

- Create: `backend/src/us_stock_quant/domain/market_regime.py`
- Create: `backend/tests/domain/test_market_regime.py`

- [x] **Step 1: Write boundary and monotonicity tests**

Assert exact component points and labels:

```python
assert score_regime(risk_off_inputs).label == "risk_off"
assert score_regime(neutral_inputs).label == "neutral"
assert score_regime(risk_on_inputs).label == "risk_on"
assert score_regime(risk_on_inputs).score >= 70
```

Test breadth maps 30%-70% to 0-30, VIX maps 35-15 to 0-25, and NDX/SPY 60-day relative return maps -10%-10% to 0-10 with clipping. The 10-year yield must be displayed but must not change the score.

- [x] **Step 2: Implement pure component and aggregate scorers**

Score SPY above MA200 (20), MA50 above MA200 (15), breadth (30), VIX (25), and relative strength (10). Return the value and explanation for every component.

- [x] **Step 3: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/domain/test_market_regime.py -q
backend/.venv/bin/ruff check backend/src backend/tests
git diff --check
git add us-stock-quant/backend/src/us_stock_quant/domain/market_regime.py us-stock-quant/backend/tests/domain/test_market_regime.py
git commit -m "feat: add market regime model"
```

---

## Task 6: Build the price-baseline backtest with anti-lookahead invariants

**Files:**

- Create: `backend/src/us_stock_quant/domain/backtest.py`
- Create: `backend/src/us_stock_quant/domain/performance.py`
- Create: `backend/tests/domain/test_backtest.py`
- Create: `backend/tests/domain/test_performance.py`
- Create: `backend/tests/domain/test_lookahead.py`

- [x] **Step 1: Test signal/fill timing and cost accounting**

Use hand-calculated daily bars around two month ends. Assert the signal uses the last session close, fills only at the next session adjusted open, applies 15 bps to one-way traded notional, carries cash at zero yield, and never shorts or leverages.

- [x] **Step 2: Implement the event loop and accounting ledger**

At each monthly rebalance, compute price-baseline momentum 65% and risk 35%, call the same target constructor, generate trades, then mark positions daily. Persist an in-memory immutable ledger of signals, orders, fills, costs, positions, cash, and NAV.

- [x] **Step 3: Test accounting invariants**

For every date assert:

```python
assert abs(nav - (cash + market_value)) <= 1e-8
assert abs(sum(weights.values()) + cash_weight - 1.0) <= 1e-8
assert all(weight >= 0 for weight in weights.values())
```

- [x] **Step 4: Add explicit lookahead mutation tests**

Run through cutoff `T`, mutate every price strictly after `T`, rerun, and assert all signals, rankings, and fills through `T` are byte-for-byte identical. Add a membership test proving future S&P 500 constituents cannot enter earlier rebalance universes.

- [x] **Step 5: Implement performance reporting**

Compute CAGR, annualized volatility, Sharpe, Sortino, maximum drawdown and recovery, beta, information ratio, excess return, turnover, monthly win rate, concentration, costs, and data coverage. Split metrics into development 2014-2021 and holdout 2022-present using shared formulas.

- [x] **Step 6: Test metric edge cases**

Zero volatility, no recovery, all-positive returns, a one-day history, and missing benchmark dates must return typed unavailable metrics or explicit aligned samples, never infinity or silent fill-forward.

- [x] **Step 7: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/domain/test_backtest.py backend/tests/domain/test_performance.py backend/tests/domain/test_lookahead.py -q
backend/.venv/bin/ruff check backend/src backend/tests
git diff --check
git add us-stock-quant/backend/src/us_stock_quant/domain us-stock-quant/backend/tests/domain
git commit -m "feat: add anti-lookahead price baseline backtest"
```

---

## Task 7: Add factor research analytics and immutable research entities

**Files:**

- Create: `backend/src/us_stock_quant/domain/research.py`
- Create: `backend/src/us_stock_quant/domain/signals.py`
- Create: `backend/tests/domain/test_research.py`
- Create: `backend/tests/domain/test_signals.py`

- [x] **Step 1: Test factor-lab analytics**

Use a two-date cross-section with known future returns. Assert IC, RankIC, ICIR, 1/5/20-day quintile returns, top-minus-bottom spread, coverage, turnover, time stability, and factor-correlation values. Insufficient cross-sections return typed unavailable results.

- [x] **Step 2: Implement pure research calculations**

All inputs carry as-of and future horizon dates. Reject any row whose feature timestamp is later than its as-of date. Do not import persistence code.

- [x] **Step 3: Test signal idempotency keys and checksums**

Define canonical JSON serialization and SHA-256 functions. Identical strategy/date/snapshot/parameters must produce the same batch key and checksum; any input change must produce a different checksum.

- [x] **Step 4: Define immutable experiment and signal models**

Create `ExperimentManifest`, `SignalBatch`, `SignalRecord`, `SignalOutcome`, and `ResearchNote`. Records expose no mutating methods. Outcomes reference signal + horizon and validate the outcome session is after the signal session.

- [x] **Step 5: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/domain/test_research.py backend/tests/domain/test_signals.py -q
backend/.venv/bin/ruff check backend/src backend/tests
git diff --check
git add us-stock-quant/backend/src/us_stock_quant/domain us-stock-quant/backend/tests/domain
git commit -m "feat: add factor research and signal contracts"
```

---

## Task 8: Add SQLite schema, repositories, and immutable triggers

**Files:**

- Create: `backend/alembic.ini`
- Create: `backend/alembic/env.py`
- Create: `backend/alembic/versions/20260806_0001_initial.py`
- Create: `backend/src/us_stock_quant/infrastructure/database.py`
- Create: `backend/src/us_stock_quant/infrastructure/orm.py`
- Create: `backend/src/us_stock_quant/infrastructure/repositories.py`
- Create: `backend/tests/infrastructure/test_database.py`
- Create: `backend/tests/infrastructure/test_repositories.py`
- Create: `backend/tests/infrastructure/test_immutability.py`

- [x] **Step 1: Test database initialization**

Create a temporary SQLite database and assert WAL mode, foreign keys, schema version, and all required tables: data snapshots/files, runs, screenings/results, portfolios/positions, backtests/equity/trades, factor studies, experiments/notes, signal batches/signals/outcomes.

- [x] **Step 2: Implement SQLAlchemy models and Alembic migration**

Use explicit constraints for modes, states, unique idempotency keys, weights, horizons, and foreign keys. Store structured metrics as canonical JSON plus a checksum, not Python pickles.

- [x] **Step 3: Test repository round trips and mode isolation**

Insert and retrieve each aggregate. Attempt to create a live screening from a demo snapshot and assert `ModeMismatchError`. Test pagination is stable by `(created_at, id)`.

- [x] **Step 4: Add and test immutable SQLite triggers**

`BEFORE UPDATE` and `BEFORE DELETE` triggers must abort for experiments, signal batches, signals, and signal outcomes. Notes may be inserted but existing notes also cannot be rewritten. Attempt SQLAlchemy and raw-SQL mutations and assert `sqlite3.IntegrityError`.

- [x] **Step 5: Implement repositories and transaction boundaries**

Repositories map ORM rows to domain objects. A unit of work owns commit/rollback; domain services never receive SQLAlchemy sessions. Enable connection-level pragmas on every connection.

- [x] **Step 6: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/infrastructure -q
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head
backend/.venv/bin/ruff check backend/src backend/tests backend/alembic
git diff --check
git add us-stock-quant/backend/alembic.ini us-stock-quant/backend/alembic us-stock-quant/backend/src/us_stock_quant/infrastructure us-stock-quant/backend/tests/infrastructure
git commit -m "feat: add immutable research persistence"
```

---

## Task 9: Implement deterministic demo data, live providers, and atomic snapshots

**Files:**

- Create: `data/demo/universe.json`
- Create: `data/reference/sp500-source.json`
- Create: `backend/src/us_stock_quant/application/ports.py`
- Create: `backend/src/us_stock_quant/infrastructure/demo_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/yahoo_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/sp500_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/snapshot_store.py`
- Create: `backend/src/us_stock_quant/infrastructure/qlib_adapter.py`
- Create: `backend/tests/infrastructure/test_demo_provider.py`
- Create: `backend/tests/infrastructure/test_snapshot_store.py`
- Create: `backend/tests/infrastructure/test_provider_mapping.py`
- Create: `backend/tests/infrastructure/test_qlib_adapter.py`

- [x] **Step 1: Test deterministic demo generation**

The JSON seed contains at least 60 symbols across all 11 GICS sectors with base price, drift, volatility, liquidity, and current fundamentals. Generate sessions from 2013-01-02 through the current fixture cutoff. Assert repeated generation produces identical SHA-256, bars, universe membership, benchmark/index series, VIX, 10-year yield, and fundamentals.

- [x] **Step 2: Implement the offline demo provider**

Use `numpy.random.Generator(PCG64(seed))` with per-symbol derived seeds so adding a symbol does not alter existing histories. Generate valid OHLCV and deterministic missing-data cases used to demonstrate exclusions.

- [x] **Step 3: Test staged snapshot promotion**

Write normalized Parquet files and a manifest into a unique staging directory. Assert readers cannot see it before validation. On success, atomically promote the manifest and record; on injected failure, the previous active snapshot remains unchanged and staging is recoverable.

- [x] **Step 4: Implement manifest and snapshot storage**

Manifest fields: snapshot ID, mode, provider versions, source URLs, pinned S&P 500 Git commit, reference-file SHA-256, requested/actual sessions, symbols, row counts, file checksums, exclusions, created_at, and aggregate checksum. Never mix demo/live files within a manifest.

- [x] **Step 5: Implement live free-data adapters**

`YahooProvider` uses yfinance only inside infrastructure and normalizes adjusted daily bars, SPY/QQQ/NDX proxies, VIX, 10-year yield, and current fundamentals. `Sp500Provider` fetches the current Wikipedia table and the pinned MIT historical reference. Map provider errors to retryable rate-limit/network errors or nonretryable schema/license errors.

- [x] **Step 6: Add fixture-based provider mapping tests**

Mock provider responses; do not hit the internet in tests. Assert column normalization, splits/adjustments, timezone handling, duplicate removal, missing fundamentals, current-universe parsing, historical membership lookup, and preservation of source metadata.

- [x] **Step 7: Implement the optional Qlib boundary**

`QlibAdapter.available()` returns false without Qlib. Import Qlib only inside methods after the availability check. Test that the entire core and API import and run in a default environment without Qlib.

- [x] **Step 8: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/infrastructure/test_demo_provider.py backend/tests/infrastructure/test_snapshot_store.py backend/tests/infrastructure/test_provider_mapping.py backend/tests/infrastructure/test_qlib_adapter.py -q
backend/.venv/bin/ruff check backend/src backend/tests
git diff --check
git add us-stock-quant/data us-stock-quant/backend/src/us_stock_quant/application/ports.py us-stock-quant/backend/src/us_stock_quant/infrastructure us-stock-quant/backend/tests/infrastructure
git commit -m "feat: add free and deterministic market data providers"
```

---

## Task 10: Build application services, background runs, and the complete API

**Files:**

- Create: `backend/src/us_stock_quant/application/services.py`
- Create: `backend/src/us_stock_quant/application/run_manager.py`
- Create: `backend/src/us_stock_quant/application/container.py`
- Create: `backend/src/us_stock_quant/api/schemas.py`
- Create: `backend/src/us_stock_quant/api/errors.py`
- Create: `backend/src/us_stock_quant/api/routes/system.py`
- Create: `backend/src/us_stock_quant/api/routes/market.py`
- Create: `backend/src/us_stock_quant/api/routes/screenings.py`
- Create: `backend/src/us_stock_quant/api/routes/stocks.py`
- Create: `backend/src/us_stock_quant/api/routes/portfolio.py`
- Create: `backend/src/us_stock_quant/api/routes/backtests.py`
- Create: `backend/src/us_stock_quant/api/routes/research.py`
- Modify: `backend/src/us_stock_quant/api/app.py`
- Create: `backend/tests/application/test_services.py`
- Create: `backend/tests/api/test_error_contract.py`
- Create: `backend/tests/api/test_endpoints.py`
- Create: `backend/tests/api/test_async_runs.py`

- [x] **Step 1: Test service refusal and idempotency rules**

Assert demo seed creates a fresh demo snapshot; stale/blocked snapshots cannot create screening or signal batches; same snapshot + strategy + session returns the existing screening/signal batch; demo/live cross-use fails; and live refresh failure preserves the previous active snapshot.

- [x] **Step 2: Implement the composition root and services**

Create explicit services for data refresh/status, market overview, screening, stock detail, portfolio import/analysis, backtest, factor study, experiments, and signal journal. Dependencies enter through protocols. `Container.for_demo(path)` and `Container.for_local(path, mode)` wire concrete adapters.

- [x] **Step 3: Test the typed error envelope**

All errors serialize as:

```json
{
  "error": {
    "code": "stale_data",
    "message": "Latest snapshot is not fresh enough to generate signals.",
    "details": {"snapshot_id": "...", "latest_session": "2026-08-03"},
    "retryable": false
  }
}
```

Cover validation 422, not found 404, conflict 409, stale/blocked 409, provider rate limit 503, and unexpected error 500 without stack traces.

- [x] **Step 4: Implement all versioned endpoints**

Required routes:

```text
GET    /api/v1/health
GET    /api/v1/data/status
POST   /api/v1/data/refresh
GET    /api/v1/runs/{run_id}
GET    /api/v1/market/overview
GET    /api/v1/screenings/latest
POST   /api/v1/screenings
GET    /api/v1/screenings/{screening_id}
GET    /api/v1/stocks/{ticker}
GET    /api/v1/stocks/{ticker}/bars
GET    /api/v1/stocks/{ticker}/factors
GET    /api/v1/portfolio/default
POST   /api/v1/portfolio/import
GET    /api/v1/portfolio/{portfolio_id}/analysis
POST   /api/v1/backtests
GET    /api/v1/backtests
GET    /api/v1/backtests/{backtest_id}
GET    /api/v1/backtests/{backtest_id}/equity
GET    /api/v1/backtests/{backtest_id}/trades
GET    /api/v1/research/factors
POST   /api/v1/research/factors
GET    /api/v1/research/experiments
POST   /api/v1/research/experiments
GET    /api/v1/research/signals
POST   /api/v1/research/signals
```

- [x] **Step 5: Implement local background runs**

Long writes return HTTP 202 with `run_id`. A bounded in-process executor records queued/running/succeeded/failed states and progress. Work is idempotent and restart-safe through repository state; no external queue. Tests poll deterministically using a synchronous executor fixture.

- [x] **Step 6: Add complete demo API integration tests**

Seed a temporary demo workspace, then exercise refresh/status, market overview, screening list/detail, stock bars/factors, portfolio import/analysis, backtest and equity/trades, factor studies, experiment ledger, and signal journal. Assert OpenAPI contains every route and no response leaks ORM or pandas types.

- [x] **Step 7: Verify and commit**

```bash
backend/.venv/bin/pytest backend/tests/application backend/tests/api -q
backend/.venv/bin/ruff check backend/src backend/tests
backend/.venv/bin/python -c "from us_stock_quant.api.app import create_app; assert create_app().openapi()['info']['version'] == '1.0.0'"
git diff --check
git add us-stock-quant/backend/src/us_stock_quant/application us-stock-quant/backend/src/us_stock_quant/api us-stock-quant/backend/tests/application us-stock-quant/backend/tests/api
git commit -m "feat: expose complete quant research API"
```

---

## Task 11: Build the typed frontend data layer and application states

**Files:**

- Create: `frontend/src/api/contracts.ts`
- Create: `frontend/src/api/client.ts`
- Create: `frontend/src/api/client.test.ts`
- Create: `frontend/src/app/ApiProvider.tsx`
- Create: `frontend/src/components/AsyncState.tsx`
- Create: `frontend/src/components/DataStatusBanner.tsx`
- Create: `frontend/src/components/RunProgress.tsx`
- Create: `frontend/src/components/components.test.tsx`

- [x] **Step 1: Test API success, typed errors, and polling**

Mock fetch and assert snake_case JSON maps to explicit TypeScript contracts, non-2xx throws `ApiError`, abort signals cancel requests, 202 responses poll `/runs/{id}` until success, and failed runs surface the server error unchanged.

- [x] **Step 2: Implement the small fetch client**

No generated runtime dependency is required. Keep route methods grouped by system, screening, stocks, portfolio, backtests, and research. Validate required fields at response boundaries with narrow assertion functions.

- [x] **Step 3: Test fresh/stale/blocked/partial UI states**

`DataStatusBanner` must render session date, mode, and action. Fresh enables generation; stale explains cache-only mode and disables generation; blocked requires refresh; partial identifies excluded symbol count without blocking healthy data.

- [x] **Step 4: Implement accessible state components**

Add loading skeletons, empty states, retry actions, error summaries, progress, and offline/demo labels. Use `aria-live` for run progress and errors; never communicate status by color alone.

- [x] **Step 5: Verify and commit**

```bash
cd frontend
npm test -- --run src/api/client.test.ts src/components/components.test.tsx
npm run typecheck
cd ..
git diff --check
git add us-stock-quant/frontend/src/api us-stock-quant/frontend/src/app/ApiProvider.tsx us-stock-quant/frontend/src/components
git commit -m "feat: add resilient frontend data layer"
```

---

## Task 12: Implement Today, Screening, and professional stock detail

**Files:**

- Create: `frontend/src/components/MetricTile.tsx`
- Create: `frontend/src/components/RegimeGauge.tsx`
- Create: `frontend/src/components/ScoreBar.tsx`
- Create: `frontend/src/components/CandlestickChart.tsx`
- Create: `frontend/src/components/CandlestickChart.test.tsx`
- Create: `frontend/src/features/today/TodayPage.tsx`
- Create: `frontend/src/features/today/TodayPage.test.tsx`
- Create: `frontend/src/features/screening/ScreeningPage.tsx`
- Create: `frontend/src/features/screening/ScreeningPage.test.tsx`
- Create: `frontend/src/features/stocks/StockDetailPage.tsx`
- Create: `frontend/src/features/stocks/StockDetailPage.test.tsx`
- Create: `frontend/src/styles/market.css`
- Modify: `frontend/src/app/App.tsx`

- [x] **Step 1: Test Today hierarchy and decisions**

Mock the API and assert the page prioritizes data status, market regime, target actions, Top candidates, portfolio warnings, and latest research run—in that order. Verify mobile uses a single reading column and no horizontal page overflow at 390 px.

- [x] **Step 2: Implement Today page**

Use progressive disclosure: concise decision-first cards link into the detailed destination. Show `ADD`, `RETAIN`, and `REVIEW` with text labels, confidence/coverage, and plain-language reasons. Do not show factor lab, experiment forms, or journal tables on Today.

- [x] **Step 3: Test screening controls and table semantics**

Assert status/sector filters, deterministic sort, search, exclusion explanations, coverage, group-score columns, responsive row-to-card behavior, and deep links to stock detail. Generate buttons must honor data state.

- [x] **Step 4: Implement Screening page**

Desktop uses a dense but calm semantic table with sticky header; mobile uses accessible summary rows. Maintain filter state in URL search parameters so the view is shareable and browser navigation works.

- [x] **Step 5: Test the candlestick chart numerically**

Given fixed bars, assert x-order, bullish/bearish bodies, wick bounds, volume scaling, MA20/MA60 paths, day/week/month aggregation, keyboard-focusable range controls, and a readable data-table fallback. Do not test SVG screenshots alone.

- [x] **Step 6: Implement the chart and stock detail**

Use responsive SVG and pure helpers; avoid a large chart framework. Stock detail displays price summary, K-line with MA20/MA60 and volume, composite/group/factor scores, driver explanations, risk metrics, data quality, and current screening status. Respect reduced motion.

- [x] **Step 7: Verify and commit**

```bash
cd frontend
npm test -- --run src/features/today src/features/screening src/features/stocks src/components/CandlestickChart.test.tsx
npm run typecheck
npm run build
cd ..
git diff --check
git add us-stock-quant/frontend/src
git commit -m "feat: build decision screening and stock views"
```

---

## Task 13: Implement Portfolio and Research workspaces

**Files:**

- Create: `frontend/src/components/EquityCurve.tsx`
- Create: `frontend/src/components/CorrelationMatrix.tsx`
- Create: `frontend/src/features/portfolio/PortfolioPage.tsx`
- Create: `frontend/src/features/portfolio/PortfolioPage.test.tsx`
- Create: `frontend/src/features/research/ResearchPage.tsx`
- Create: `frontend/src/features/research/ResearchPage.test.tsx`
- Create: `frontend/src/features/research/SignalJournal.tsx`
- Create: `frontend/src/features/research/ExperimentLedger.tsx`
- Create: `frontend/src/features/research/FactorLab.tsx`
- Create: `frontend/src/styles/research.css`
- Modify: `frontend/src/app/App.tsx`

- [x] **Step 1: Test portfolio import and diagnostics**

Assert CSV/manual import validation, invalid-symbol reporting, position and sector weights, volatility/beta/drawdown, concentration warnings, correlation matrix, risk contributions, target actions, and proposed turnover. A malformed row must not discard valid rows.

- [x] **Step 2: Implement Portfolio page**

Provide an import sheet, editable positions before submission, risk overview, exposures, concentration, correlation, and an action list. No trade button or broker language. Use disclosure sections on mobile.

- [x] **Step 3: Test Research information priority**

Assert default research view order is Signal Journal, Experiment Ledger, Factor Lab. Journal rows show immutable signal time, snapshot, rank/action, reasons, and separately loaded 1/5/20-session outcomes. Experiment manifests show checksum, Git commit, data snapshot, parameters, development/holdout metrics, and separate notes.

- [x] **Step 4: Implement Signal Journal and Experiment Ledger**

Generation uses run progress and idempotent result navigation. Never expose edit/delete controls for immutable records. Notes are appended in a separate form. Show a visible integrity checksum with copy action.

- [x] **Step 5: Implement Factor Lab and backtest credibility views**

Show IC/RankIC/ICIR, quintile returns, spread, coverage, turnover, stability, correlation, equity curve, drawdown, costs, benchmark, universe coverage, missing delisted histories, and development vs holdout. Explicitly label current-fundamental screening as unavailable for historical backtests.

- [x] **Step 6: Verify and commit**

```bash
cd frontend
npm test -- --run src/features/portfolio src/features/research
npm run typecheck
npm run build
cd ..
git diff --check
git add us-stock-quant/frontend/src
git commit -m "feat: add portfolio and research workspaces"
```

---

## Task 14: Add deterministic seeding, end-to-end workflows, and operational documentation

**Files:**

- Create: `backend/src/us_stock_quant/cli.py`
- Create: `backend/tests/integration/test_demo_workflow.py`
- Create: `frontend/playwright.config.ts`
- Create: `frontend/e2e/demo-workflow.spec.ts`
- Create: `frontend/e2e/responsive-accessibility.spec.ts`
- Create: `scripts/smoke.sh`
- Create: `docs/architecture.md`
- Create: `docs/data-methodology.md`
- Create: `docs/operations.md`
- Modify: `README.md`
- Modify: `Makefile`
- Modify: `backend/pyproject.toml`
- Modify: `frontend/package.json`

- [x] **Step 1: Write a failing deterministic workflow integration test**

From an empty temporary workspace: migrate DB, seed demo snapshot, create screening, import a portfolio, run analysis, run the baseline backtest, create factor study, record an experiment, generate signals, and record forward outcomes. Run twice and assert idempotent aggregate IDs/checksums where required.

- [x] **Step 2: Implement CLI commands**

Commands: `db-upgrade`, `seed-demo`, `refresh-live`, `screen`, `backtest`, and `serve`. `seed-demo` is safe to repeat. Every command prints a concise structured summary and exits nonzero on typed failures.

- [x] **Step 3: Add Playwright end-to-end tests**

Test desktop and 390x844 mobile flows:

1. Open Today and verify demo/fresh status.
2. Navigate to Screening and open a stock.
3. Change K-line day/week/month ranges.
4. Import a sample portfolio and inspect actions.
5. Open Research, inspect journal, experiment, factor metrics, and backtest.
6. Reload deep links and preserve navigation/filter state.

- [x] **Step 4: Add responsive and accessibility checks**

Assert no page-level horizontal overflow at 390, 768, 1280, and 1512 px; all interactive targets are at least 44 px; keyboard navigation reaches tabs, tables/cards, chart range controls, and dialogs; focus is visible; status is not color-only; reduced motion removes nonessential animation.

- [x] **Step 5: Write operational and methodology docs**

Document architecture boundaries, all formulas, data licenses and personal/research-use caveat, pinned constituent source/checksum, delisted-price limitation, demo/live isolation, freshness states, atomic promotion/recovery, database backup, live refresh/rate-limit behavior, optional Qlib/libomp installation, and exact local commands.

- [x] **Step 6: Add one-command smoke verification**

`scripts/smoke.sh` uses explicit project paths, creates a temporary workspace with `mktemp -d`, seeds demo data, starts the API and web servers, waits on health, requests core API routes, runs Playwright, then stops only the recorded child PIDs. It must not delete or reset user data.

- [x] **Step 7: Verify and commit**

```bash
make verify
git diff --check
git add us-stock-quant/backend us-stock-quant/frontend us-stock-quant/scripts us-stock-quant/docs us-stock-quant/README.md us-stock-quant/Makefile
git commit -m "test: complete local quant workflow verification"
```

---

## Task 15: Final quality gate and delivery evidence

**Files:**

- Modify only files required by failures found in this task.

- [x] **Step 1: Start from a clean deterministic application state**

Create a fresh temporary data directory. Do not reuse developer databases, Parquet files, cached API responses, or a previously seeded demo snapshot.

- [x] **Step 2: Run the complete backend gate**

```bash
backend/.venv/bin/pytest backend/tests -q
backend/.venv/bin/ruff check backend/src backend/tests backend/alembic
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head
```

Expected: all tests pass, Ruff is clean, and migration reaches head.

- [x] **Step 3: Run the complete frontend gate**

```bash
cd frontend
npm test -- --run
npm run typecheck
npm run build
npx playwright test
```

Expected: unit/component tests, typecheck, production build, and all E2E projects pass.

- [x] **Step 4: Run the smoke workflow and inspect real output**

```bash
./scripts/smoke.sh
```

Manually inspect at desktop and mobile widths: Today hierarchy, screening density, stock chart readability, portfolio risk explanations, Research ordering, stale/blocked banners, focus visibility, and absence of clipping/overflow.

- [x] **Step 5: Verify repository scope**

```bash
git status --short
git diff --check
git log --oneline -- us-stock-quant
```

Confirm no A-share project files were staged or committed, `.venv`, node_modules, databases, Parquet output, caches, and visual scratch artifacts are ignored, and documentation matches actual commands.

- [x] **Step 6: Record delivery report**

Report the product flows delivered, architecture, free-data limitations, exact test/build/E2E counts, smoke result, commit range, how to run demo mode, how to attempt live refresh, and the intentionally deferred V2 items. Do not claim any check that was not run successfully in this final gate.

