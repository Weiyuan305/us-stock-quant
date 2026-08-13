# Strategy Validation Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Correct price normalization, make historical-universe limitations fail closed, implement a reproducible `price-baseline-v2`, and expose immutable strategy evidence that prevents unvalidated research from being presented as tradable advice.

**Architecture:** Keep market-data normalization, historical-universe interpretation, backtest accounting, evidence evaluation, persistence, API contracts, and React presentation as separate units. The active snapshot carries a versioned historical-membership reference; the backtest consumes it explicitly, persists one immutable evidence record, and the UI renders that evidence before performance charts. Missing or incomplete free data produces `blocked` or `research_only`, never a demo fallback or an implied trading recommendation.

**Tech Stack:** Python 3.12, pandas, SQLAlchemy 2, Alembic, FastAPI/Pydantic, pytest, React 19, TypeScript 7, Vitest, Testing Library, Playwright.

## Global Constraints

- Free data and personal research remain the default; do not add a paid provider dependency.
- The product remains long-only, monthly, unlevered, and does not connect to a broker or submit orders.
- LIVE and demo data remain physically and logically isolated; no demo research may survive in a LIVE response.
- Historical current fundamentals must never be backfilled into prior dates.
- A missing historical universe, inconsistent price normalization, or failed look-ahead check must fail closed.
- `paper_ready` means eligible for paper observation only; the system never emits `capital_ready`.
- Backtests, evidence, experiments, signals, and outcomes are append-only.
- External-provider tests are offline and deterministic; no test reads `.env` or sends credentials.
- User-visible copy calls an `add` signal “研究候选”, not a buy instruction.

## File Structure

- `backend/src/us_stock_quant/infrastructure/yahoo_provider.py`: map raw and adjusted OHLC with one audited adjustment factor.
- `backend/src/us_stock_quant/application/data_coordinator.py`: validate normalized bars and store the version-pinned membership frame in each LIVE snapshot.
- `backend/src/us_stock_quant/domain/universe_history.py`: canonical membership frame, effective-date lookup, and coverage evidence.
- `backend/src/us_stock_quant/domain/factors.py`: shared price-strategy cross-sectional scoring.
- `backend/src/us_stock_quant/domain/backtest.py`: fail-closed V2 simulation with explicit benchmark and historical universe.
- `backend/src/us_stock_quant/domain/strategy_evidence.py`: deterministic evidence checks and state reduction.
- `backend/src/us_stock_quant/infrastructure/orm.py`: immutable one-to-one backtest evidence row.
- `backend/alembic/versions/20260813_0006_strategy_evidence.py`: additive schema migration.
- `backend/src/us_stock_quant/application/services.py`: orchestrate V2, three cost scenarios, two benchmarks, persistence, and reads.
- `backend/src/us_stock_quant/api/schemas.py` and `backend/src/us_stock_quant/api/routes/research.py`: strict public evidence contract.
- `frontend/src/api/contracts.ts` and `frontend/src/api/client.ts`: strict evidence decoder and client call.
- `frontend/src/features/research/StrategyEvidencePanel.tsx`: status-first evidence presentation.
- `frontend/src/features/research/ResearchPage.tsx` and `SignalJournal.tsx`: integrate evidence and remove buy-like copy.

---

### Task 1: Normalize prices and observed liquidity consistently

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/yahoo_provider.py`
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/infrastructure/demo_provider.py`
- Test: `backend/tests/infrastructure/test_provider_mapping.py`
- Test: `backend/tests/application/test_data_coordinator.py`
- Test: `backend/tests/application/test_services.py`

**Interfaces:**
- Produces: Yahoo bar columns `open`, `high`, `low`, `close`, `adjustment_factor`, `adjusted_open`, `adjusted_high`, `adjusted_low`, `adjusted_close`, and `volume`.
- Produces: screening liquidity as the 20-session median of `close * volume`.
- Consumes: Yahoo `auto_adjust=False` response with raw OHLC and optional `Adj Close`.

- [ ] **Step 1: Write failing normalization and liquidity tests**

Add a corporate-action fixture whose raw close is 100 and adjusted close is 25:

```python
def test_yahoo_mapping_applies_one_factor_to_every_adjusted_ohlc_column() -> None:
    raw = pd.DataFrame(
        {
            "Open": [96.0],
            "High": [104.0],
            "Low": [92.0],
            "Close": [100.0],
            "Adj Close": [25.0],
            "Volume": [1_000],
        },
        index=pd.to_datetime(["2020-08-28"]),
    )

    mapped = YahooProvider.map_history("AAPL", raw)

    assert mapped.loc[0, "adjustment_factor"] == pytest.approx(0.25)
    assert mapped.loc[0, "adjusted_open"] == pytest.approx(24.0)
    assert mapped.loc[0, "adjusted_high"] == pytest.approx(26.0)
    assert mapped.loc[0, "adjusted_low"] == pytest.approx(23.0)
    assert mapped.loc[0, "adjusted_close"] == pytest.approx(25.0)


@pytest.mark.parametrize(
    ("close", "adjusted"),
    [(0.0, 25.0), (-1.0, 25.0), (100.0, 0.0), (100.0, float("inf"))],
)
def test_yahoo_mapping_drops_invalid_adjustment_factors(close: float, adjusted: float) -> None:
    raw = pd.DataFrame(
        {"Open": [96.0], "High": [104.0], "Low": [92.0], "Close": [close],
         "Adj Close": [adjusted], "Volume": [1_000]},
        index=pd.to_datetime(["2020-08-28"]),
    )
    assert YahooProvider.map_history("AAPL", raw).empty
```

Add a service test where `adjusted_close=25`, `close=100`, and `volume=1_000_000`; assert median dollar volume is `100_000_000`, not `25_000_000`. Add a coordinator test asserting an upstream `adjusted_open` survives unchanged and is not overwritten with raw `open`.

- [ ] **Step 2: Run the focused tests and record RED**

Run:

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/infrastructure/test_provider_mapping.py \
  backend/tests/application/test_data_coordinator.py \
  backend/tests/application/test_services.py -q
```

Expected: failures show missing adjusted OHLC columns, overwritten `adjusted_open`, and adjusted-close liquidity.

- [ ] **Step 3: Implement the minimal normalization contract**

In `YahooProvider.map_history`, compute and validate one factor before constructing adjusted columns:

```python
raw_close = pd.to_numeric(frame["Close"], errors="coerce")
adjusted_close = pd.to_numeric(frame[adjusted], errors="coerce")
factor = adjusted_close / raw_close
valid = raw_close.gt(0) & adjusted_close.gt(0) & np.isfinite(factor) & factor.gt(0)
mapped = pd.DataFrame(
    {
        "session": pd.to_datetime(frame[date_column], utc=True).dt.date,
        "ticker": ticker.upper().replace(".", "-"),
        "open": pd.to_numeric(frame["Open"], errors="coerce"),
        "high": pd.to_numeric(frame["High"], errors="coerce"),
        "low": pd.to_numeric(frame["Low"], errors="coerce"),
        "close": raw_close,
        "adjustment_factor": factor,
        "adjusted_open": pd.to_numeric(frame["Open"], errors="coerce") * factor,
        "adjusted_high": pd.to_numeric(frame["High"], errors="coerce") * factor,
        "adjusted_low": pd.to_numeric(frame["Low"], errors="coerce") * factor,
        "adjusted_close": adjusted_close,
        "volume": pd.to_numeric(frame["Volume"], errors="coerce"),
    }
).loc[valid]
```

Remove `bars["adjusted_open"] = bars["open"]` from the coordinator. Reject a provider frame missing adjusted OHLC. Add identity-adjusted columns to demo bars. In screening input construction use:

```python
(history["close"].astype(float) * history["volume"].astype(float)).iloc[-20:].median()
```

- [ ] **Step 4: Run GREEN plus data-path regression**

Run the focused command from Step 2, then:

```bash
backend/.venv/bin/python -m pytest backend/tests/domain/test_factors.py backend/tests/domain/test_screening.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/infrastructure/yahoo_provider.py backend/src/us_stock_quant/application/data_coordinator.py backend/src/us_stock_quant/application/services.py backend/src/us_stock_quant/infrastructure/demo_provider.py
```

Expected: all selected tests pass and Ruff exits 0.

- [ ] **Step 5: Commit Task 1**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/yahoo_provider.py \
  us-stock-quant/backend/src/us_stock_quant/application/data_coordinator.py \
  us-stock-quant/backend/src/us_stock_quant/application/services.py \
  us-stock-quant/backend/src/us_stock_quant/infrastructure/demo_provider.py \
  us-stock-quant/backend/tests/infrastructure/test_provider_mapping.py \
  us-stock-quant/backend/tests/application/test_data_coordinator.py \
  us-stock-quant/backend/tests/application/test_services.py
git commit -m "fix: normalize historical price inputs"
```

---

### Task 2: Store and audit versioned historical membership

**Files:**
- Create: `backend/src/us_stock_quant/domain/universe_history.py`
- Modify: `backend/src/us_stock_quant/infrastructure/sp500_provider.py`
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/infrastructure/demo_provider.py`
- Test: `backend/tests/domain/test_universe_history.py`
- Test: `backend/tests/infrastructure/test_provider_mapping.py`
- Test: `backend/tests/application/test_data_coordinator.py`
- Create: `backend/tests/application/test_historical_universe_wiring.py`

**Interfaces:**
- Produces: `membership_frame(history, source, version, checksum) -> pd.DataFrame` with exact columns `effective_date`, `ticker`, `source`, `version`, `checksum`.
- Produces: `membership_by_session(frame) -> dict[date, set[str]]`.
- Produces: `assess_membership_coverage(history, available_tickers, start, end) -> UniverseCoverage` with effective-date count, expected ticker-date count, available ticker-date count, ratio, and missing tickers.
- Produces: snapshot metadata keys `historical_universe_state`, `historical_universe_source`, `historical_universe_version`, and `historical_universe_checksum`.
- Consumes: pinned `data/reference/sp500-source.json` and `Sp500Provider.historical()`.

- [ ] **Step 1: Write failing domain, provider, coordinator, and mode-isolation tests**

```python
def test_membership_frame_is_canonical_and_effective_dated() -> None:
    frame = membership_frame(
        {date(2020, 1, 2): {"BRK.B", "AAPL"}, date(2020, 2, 3): {"AAPL", "MSFT"}},
        source="sp500-reference",
        version="commit-abc",
        checksum="a" * 64,
    )
    assert list(frame.columns) == ["effective_date", "ticker", "source", "version", "checksum"]
    assert frame[["effective_date", "ticker"]].values.tolist() == [
        [date(2020, 1, 2), "AAPL"], [date(2020, 1, 2), "BRK-B"],
        [date(2020, 2, 3), "AAPL"], [date(2020, 2, 3), "MSFT"],
    ]
    assert membership_by_session(frame)[date(2020, 1, 2)] == {"AAPL", "BRK-B"}
```

Coordinator tests assert a successful fixed reference creates a non-empty `universe_history` Parquet file and exact manifest identity; an unavailable reference leaves screening usable but records `historical_universe_state="unavailable"` and omits that frame. Container tests assert demo never reads the LIVE reference and LIVE never falls back to demo membership.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/domain/test_universe_history.py \
  backend/tests/infrastructure/test_provider_mapping.py \
  backend/tests/application/test_data_coordinator.py \
  backend/tests/application/test_historical_universe_wiring.py -q
```

Expected: module import fails for `universe_history`, then coordinator/container assertions fail until wiring exists.

- [ ] **Step 3: Implement canonical membership and snapshot wiring**

Create the domain functions with strict validation:

```python
def membership_frame(
    history: Mapping[date, set[str]], *, source: str, version: str, checksum: str
) -> pd.DataFrame:
    if not source.strip() or not version.strip() or not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("historical universe identity is invalid")
    rows = [
        {"effective_date": effective_date, "ticker": normalize_ticker(ticker),
         "source": source, "version": version, "checksum": checksum}
        for effective_date in sorted(history)
        for ticker in sorted(history[effective_date])
    ]
    frame = pd.DataFrame(rows, columns=COLUMNS)
    if frame.empty or frame["ticker"].eq("").any():
        raise ValueError("historical universe is empty or malformed")
    return frame
```

Add `Sp500Provider.identity()` returning only the manifest allowlist `repository`, `git_commit`, `file`, and `sha256`; validate checksum and `date,tickers` columns before returning history. Inject `Sp500Provider(root / "data/reference/sp500-source.json")` separately from `NasdaqUniverseProvider`. The coordinator catches only `ProviderError` from the optional reference, stores a canonical frame on success, and records a fixed safe state on failure. Demo frames contain deterministic synthetic membership with metadata state `synthetic_point_in_time`.

- [ ] **Step 4: Run GREEN and snapshot integrity regression**

Run the Step 2 command, then:

```bash
backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_snapshot_store.py backend/tests/application/test_live_mode_defaults.py backend/tests/application/test_live_refresh.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/domain/universe_history.py backend/src/us_stock_quant/infrastructure/sp500_provider.py backend/src/us_stock_quant/application/data_coordinator.py backend/src/us_stock_quant/application/container.py
```

Expected: tests pass; no network is contacted because all providers are fixture-backed.

- [ ] **Step 5: Commit Task 2**

```bash
git add us-stock-quant/backend/src/us_stock_quant/domain/universe_history.py \
  us-stock-quant/backend/src/us_stock_quant/infrastructure/sp500_provider.py \
  us-stock-quant/backend/src/us_stock_quant/application/data_coordinator.py \
  us-stock-quant/backend/src/us_stock_quant/application/container.py \
  us-stock-quant/backend/src/us_stock_quant/infrastructure/demo_provider.py \
  us-stock-quant/backend/tests/domain/test_universe_history.py \
  us-stock-quant/backend/tests/infrastructure/test_provider_mapping.py \
  us-stock-quant/backend/tests/application/test_data_coordinator.py \
  us-stock-quant/backend/tests/application/test_historical_universe_wiring.py
git commit -m "feat: snapshot historical universe evidence"
```

---

### Task 3: Implement the fail-closed price baseline V2

**Files:**
- Modify: `backend/src/us_stock_quant/domain/factors.py`
- Modify: `backend/src/us_stock_quant/domain/backtest.py`
- Modify: `backend/src/us_stock_quant/domain/performance.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Test: `backend/tests/domain/test_factors.py`
- Test: `backend/tests/domain/test_backtest.py`
- Test: `backend/tests/domain/test_lookahead.py`
- Test: `backend/tests/domain/test_performance.py`
- Test: `backend/tests/application/test_services.py`

**Interfaces:**
- Produces: `score_price_strategy(frame: pd.DataFrame) -> pd.DataFrame` using momentum 65% and risk 35%, with the existing momentum and risk subweights.
- Produces: `run_price_baseline_backtest(bars, benchmark_adjusted_close, *, universe_by_session, initial_cash=100_000, cost_bps=15, target_size=20) -> BacktestResult`.
- Produces: `build_equal_weight_benchmark(bars, universe_by_session, sessions, initial_nav) -> pd.Series`.
- Consumes: explicit non-empty membership and SPY adjusted-close history.

- [ ] **Step 1: Write failing strategy-identity and fail-closed tests**

Add tests proving:

```python
def test_price_backtest_requires_historical_membership() -> None:
    with pytest.raises(HistoricalUniverseRequiredError):
        run_price_baseline_backtest(make_bars(), make_benchmark(), universe_by_session={})


def test_price_strategy_uses_shared_momentum_and_risk_weights() -> None:
    scored = score_price_strategy(price_factor_frame())
    expected = scored["momentum_score"] * 0.65 + scored["risk_score"] * 0.35
    assert scored["score"].tolist() == pytest.approx(expected.tolist())


def test_future_benchmark_and_membership_mutations_do_not_change_prior_signals() -> None:
    original = run_fixture_backtest()
    mutated = run_fixture_backtest(mutate_after=date(2024, 12, 31))
    assert signals_through(original, date(2024, 12, 31)) == signals_through(
        mutated, date(2024, 12, 31)
    )
```

Add an application test asserting one V2 request calculates 15/30/50 bps scenarios, persists `strategy="price-baseline-v2"`, uses both SPY and equal-weight benchmarks, and never calls current fundamentals.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/domain/test_factors.py \
  backend/tests/domain/test_backtest.py \
  backend/tests/domain/test_lookahead.py \
  backend/tests/domain/test_performance.py \
  backend/tests/application/test_services.py -q
```

Expected: missing signatures/types and the legacy all-ticker fallback cause failures.

- [ ] **Step 3: Implement shared scoring, explicit universe, and V2 orchestration**

Use the exact current subfactor directions:

```python
def score_price_strategy(frame: pd.DataFrame) -> pd.DataFrame:
    scored = frame.copy()
    scored["momentum_score"] = percentile_score(scored["momentum"])
    risk = (
        scored["volatility_63d_score"] * RISK_WEIGHTS["volatility_63d"]
        + scored["max_drawdown_252d_score"] * RISK_WEIGHTS["max_drawdown_252d"]
        + scored["beta_252d_score"] * RISK_WEIGHTS["beta_252d"]
    )
    scored["risk_score"] = risk
    scored["score"] = scored["momentum_score"] * 0.65 + risk * 0.35
    return scored.sort_values(["score", "ticker"], ascending=[False, True])
```

Require both `universe_by_session` and benchmark history before entering the accounting loop. At each month end slice asset and benchmark histories only through the signal session, then use `compute_price_factors`. Continue using `build_target_portfolio` for top-30 retention, 20 names, 5% weights, and five names per sector. Record missing next-open fills as immutable `BacktestRejection` values.

In `BacktestService.create`, read `universe_history`, run the main 15 bps result plus 30/50 bps diagnostic results, calculate SPY and equal-weight reports, and persist only the main result's trades/equity. Include scenario metrics in `metrics_json["cost_sensitivity"]` and both benchmarks in `metrics_json["benchmarks"]`.

- [ ] **Step 4: Run GREEN and accounting regression**

Run the Step 2 command, then:

```bash
backend/.venv/bin/python -m pytest backend/tests/domain/test_portfolio.py backend/tests/api/test_endpoints.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/domain/factors.py backend/src/us_stock_quant/domain/backtest.py backend/src/us_stock_quant/domain/performance.py backend/src/us_stock_quant/application/services.py
```

Expected: accounting, look-ahead, cost, and API tests pass.

- [ ] **Step 5: Commit Task 3**

```bash
git add us-stock-quant/backend/src/us_stock_quant/domain/factors.py \
  us-stock-quant/backend/src/us_stock_quant/domain/backtest.py \
  us-stock-quant/backend/src/us_stock_quant/domain/performance.py \
  us-stock-quant/backend/src/us_stock_quant/application/services.py \
  us-stock-quant/backend/tests/domain/test_factors.py \
  us-stock-quant/backend/tests/domain/test_backtest.py \
  us-stock-quant/backend/tests/domain/test_lookahead.py \
  us-stock-quant/backend/tests/domain/test_performance.py \
  us-stock-quant/backend/tests/application/test_services.py
git commit -m "feat: validate price baseline v2"
```

---

### Task 4: Persist immutable strategy evidence and expose a strict API

**Files:**
- Create: `backend/src/us_stock_quant/domain/strategy_evidence.py`
- Create: `backend/alembic/versions/20260813_0006_strategy_evidence.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/research.py`
- Test: `backend/tests/domain/test_strategy_evidence.py`
- Test: `backend/tests/infrastructure/test_strategy_evidence_migration.py`
- Test: `backend/tests/application/test_services.py`
- Test: `backend/tests/api/test_endpoints.py`

**Interfaces:**
- Produces: `EvidenceStatus = Literal["blocked", "unvalidated", "research_only", "paper_ready"]`.
- Produces: `EvidenceCheck(code, state, message, details)` where `state` is `passed`, `failed`, or `limited`.
- Produces: `evaluate_strategy_evidence(inputs: EvidenceInputs) -> StrategyEvidence`.
- Produces: `GET /api/v1/research/strategy-evidence?mode=live` with a strict `StrategyEvidenceRead` response.

- [ ] **Step 1: Write failing state-reduction, migration, service, and API tests**

```python
@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        ([check("price_normalization", "failed")], "blocked"),
        ([check("matching_backtest", "failed")], "unvalidated"),
        ([check("universe_coverage", "limited")], "research_only"),
        (passing_required_checks(), "paper_ready"),
    ],
)
def test_evidence_status_reduction(checks: list[EvidenceCheck], expected: str) -> None:
    assert reduce_evidence_status(checks) == expected
```

Migration tests upgrade a fresh database, downgrade to `20260811_0005`, re-upgrade, assert the one-to-one foreign key and unique checksum, and prove evidence rows cannot be updated or deleted. API tests require exact public fields and confirm demo evidence is excluded from a default LIVE request.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/domain/test_strategy_evidence.py \
  backend/tests/infrastructure/test_strategy_evidence_migration.py \
  backend/tests/application/test_services.py \
  backend/tests/api/test_endpoints.py -q
```

Expected: missing module, table, service method, schema, and route failures.

- [ ] **Step 3: Implement evidence domain, table, service, and API**

Add `StrategyEvidenceORM`:

```python
class StrategyEvidenceORM(Base):
    __tablename__ = "strategy_evidence"
    __table_args__ = (
        CheckConstraint(
            "status IN ('blocked','unvalidated','research_only','paper_ready')",
            name="ck_strategy_evidence_status",
        ),
    )
    backtest_id: Mapped[str] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT"), primary_key=True
    )
    mode: Mapped[str] = mapped_column(String(8), index=True)
    strategy: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(24), index=True)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
```

The migration creates only this table and its immutability triggers. The evidence calculator marks fixed-reference membership plus missing delisted prices as `limited`; missing reference or invalid normalization is `failed`; insufficient holdout is `unvalidated`; missing 20 mature LIVE signal batches is `limited`. `BacktestService.create` inserts the backtest, evidence, equity, and trades in one transaction.

When no matching V2 backtest exists, `ResearchService.strategy_evidence(mode)` returns a non-persisted `unvalidated` read model with check `matching_backtest=failed`. The API schema uses `ConfigDict(extra="forbid", strict=True)` and never returns provider payloads, paths, exception text, or credentials.

- [ ] **Step 4: Run GREEN, migration round trip, and security regression**

Run the Step 2 command, which performs its Alembic round trip against temporary databases, then:

```bash
backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_database.py backend/tests/api -q
backend/.venv/bin/ruff check backend/src backend/tests
```

Expected: migrations and tests pass; Ruff exits 0.

- [ ] **Step 5: Commit Task 4**

```bash
git add us-stock-quant/backend/src/us_stock_quant/domain/strategy_evidence.py \
  us-stock-quant/backend/alembic/versions/20260813_0006_strategy_evidence.py \
  us-stock-quant/backend/src/us_stock_quant/infrastructure/orm.py \
  us-stock-quant/backend/src/us_stock_quant/infrastructure/database.py \
  us-stock-quant/backend/src/us_stock_quant/application/services.py \
  us-stock-quant/backend/src/us_stock_quant/api/schemas.py \
  us-stock-quant/backend/src/us_stock_quant/api/routes/research.py \
  us-stock-quant/backend/tests/domain/test_strategy_evidence.py \
  us-stock-quant/backend/tests/infrastructure/test_strategy_evidence_migration.py \
  us-stock-quant/backend/tests/application/test_services.py \
  us-stock-quant/backend/tests/api/test_endpoints.py
git commit -m "feat: expose immutable strategy evidence"
```

---

### Task 5: Put evidence before performance in the research UI

**Files:**
- Create: `frontend/src/features/research/StrategyEvidencePanel.tsx`
- Create: `frontend/src/features/research/StrategyEvidencePanel.test.tsx`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Modify: `frontend/src/features/research/ResearchPage.tsx`
- Modify: `frontend/src/features/research/ResearchPage.test.tsx`
- Modify: `frontend/src/features/research/SignalJournal.tsx`
- Modify: `frontend/src/styles/research.css`

**Interfaces:**
- Produces: `ApiClient.strategyEvidence(signal?) -> Promise<StrategyEvidence>`.
- Produces: `<StrategyEvidencePanel evidence={evidence} />`.
- Consumes: strict backend status/check DTO; never infers readiness from CAGR or Sharpe.

- [ ] **Step 1: Write failing decoder and UI behavior tests**

```tsx
it("shows evidence limitations before performance and never calls add a buy", async () => {
  renderResearch({ evidence: researchOnlyEvidence, signalAction: "add" });
  const status = await screen.findByRole("status", { name: "策略可信度" });
  expect(status).toHaveTextContent("仅研究")
  expect(status).toHaveTextContent("历史退市价格覆盖不足")
  expect(screen.getByText("研究候选")).toBeInTheDocument()
  expect(screen.queryByText("买入")).not.toBeInTheDocument()
  expect(status.compareDocumentPosition(screen.getByText("因子实验室")))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING)
})
```

Client tests inject extra `api_key`, raw errors, an unknown status, non-boolean check fields, and NaN numeric details; the decoder must reject invalid shapes and discard no fields by blind casting.

- [ ] **Step 2: Run focused frontend tests and record RED**

```bash
cd frontend && npm test -- --run \
  src/api/client.test.ts \
  src/features/research/StrategyEvidencePanel.test.tsx \
  src/features/research/ResearchPage.test.tsx
```

Expected: missing contract/client/component and misleading `add` copy failures.

- [ ] **Step 3: Implement the strict client and status-first panel**

Define exact unions and objects:

```typescript
export type EvidenceStatus = "blocked" | "unvalidated" | "research_only" | "paper_ready";
export type EvidenceCheckState = "passed" | "failed" | "limited";
export interface StrategyEvidence {
  strategy: "price-baseline-v2" | "current-multifactor-v2";
  mode: DataMode;
  status: EvidenceStatus;
  backtest_id: string | null;
  snapshot_id: string;
  checks: Array<{ code: string; state: EvidenceCheckState; message: string }>;
  limitations: string[];
  created_at: string | null;
}
```

`decodeStrategyEvidence` validates every scalar, union, array, and exact public key. `ResearchPage` loads evidence in the first `Promise.all`, renders the panel immediately after the heading, and disables “运行价格策略 V2” only when a hard prerequisite is blocked. `SignalJournal` maps stored `add` to visible “研究候选” and adds the fixed note “研究记录，不是交易指令”.

- [ ] **Step 4: Run GREEN, full frontend, typecheck, and build**

```bash
cd frontend && npm test -- --run
cd frontend && npm run typecheck
cd frontend && npm run build
```

Expected: all frontend tests, TypeScript, and production build pass without React act warnings.

- [ ] **Step 5: Commit Task 5**

```bash
git add us-stock-quant/frontend/src/features/research/StrategyEvidencePanel.tsx \
  us-stock-quant/frontend/src/features/research/StrategyEvidencePanel.test.tsx \
  us-stock-quant/frontend/src/api/contracts.ts \
  us-stock-quant/frontend/src/api/client.ts \
  us-stock-quant/frontend/src/api/client.test.ts \
  us-stock-quant/frontend/src/features/research/ResearchPage.tsx \
  us-stock-quant/frontend/src/features/research/ResearchPage.test.tsx \
  us-stock-quant/frontend/src/features/research/SignalJournal.tsx \
  us-stock-quant/frontend/src/styles/research.css
git commit -m "feat: show strategy validation status"
```

---

### Task 6: Prove the complete boundary and document what remains unvalidated

**Files:**
- Create: `backend/tests/integration/test_strategy_validation.py`
- Modify: `frontend/e2e/demo-workflow.spec.ts`
- Modify: `README.md`
- Modify: `docs/data-methodology.md`
- Modify: `docs/operations.md`
- Modify: `docs/architecture.md`

**Interfaces:**
- Consumes: all Tasks 1–5.
- Produces: one offline acceptance test demonstrating LIVE/demo isolation, deterministic evidence, and no order entry point.
- Produces: operational instructions for refreshing the pinned historical reference and interpreting each evidence state.

- [ ] **Step 1: Write failing integration and browser acceptance tests**

Backend integration creates fixture-backed LIVE data and asserts:

```python
def test_live_strategy_stays_research_only_when_delisted_price_coverage_is_incomplete(
    live_container: Container,
) -> None:
    backtest_id = live_container.backtests.create(DataMode.LIVE)
    evidence = live_container.research.strategy_evidence(DataMode.LIVE)
    assert evidence["backtest_id"] == backtest_id
    assert evidence["status"] == "research_only"
    assert "missing_delisted_prices" in {item["code"] for item in evidence["checks"]}
    assert not hasattr(live_container, "orders")
```

Playwright asserts the LIVE research page shows `仅研究`, `价格策略 V2`, `研究候选`, and `研究记录，不是交易指令`; it must not show a demo snapshot, `可实盘`, `自动下单`, or a buy button.

- [ ] **Step 2: Run acceptance tests and record RED if documentation/UI wiring is incomplete**

```bash
backend/.venv/bin/python -m pytest backend/tests/integration/test_strategy_validation.py -q
cd frontend && npm run e2e -- --grep "strategy evidence"
```

Expected before final wiring: at least one exact evidence or copy assertion fails; after the minimal corrections both commands pass.

- [ ] **Step 3: Update documentation with exact operational boundaries**

Document these exact facts:

- The pinned historical membership reduces but does not eliminate survivorship bias.
- Yahoo's missing delisted price history prevents `paper_ready` and is shown as a limitation.
- Price Baseline V2 is separate from the current four-factor screen.
- SEC point-in-time fundamentals and the signal-outcome closure are separate next implementation plans.
- No strategy state promises returns, and no API submits orders.
- `blocked`, `unvalidated`, `research_only`, and `paper_ready` each have a concrete operator response.

- [ ] **Step 4: Run the full fresh verification gate**

```bash
make verify
make e2e
node scripts/verify-no-secret.mjs
git diff --check
```

Expected: backend and frontend tests pass, Ruff/typecheck/build pass, Playwright passes, no provider secret is found, and diff-check is clean. The official opt-in live-provider smoke may remain explicitly skipped.

- [ ] **Step 5: Commit Task 6**

```bash
git add us-stock-quant/backend/tests/integration/test_strategy_validation.py \
  us-stock-quant/frontend/e2e/demo-workflow.spec.ts \
  us-stock-quant/README.md \
  us-stock-quant/docs/data-methodology.md \
  us-stock-quant/docs/operations.md \
  us-stock-quant/docs/architecture.md
git commit -m "docs: define strategy validation operations"
```

## Deferred Follow-On Plans

The approved design's remaining independent subsystems receive separate implementation plans after this foundation is green:

1. SEC point-in-time fact history and `current-multifactor-v2` historical validation.
2. Automatic 1/5/20-session LIVE signal outcomes and paper-observation readiness.

Neither follow-on may weaken or bypass the evidence states introduced here.
