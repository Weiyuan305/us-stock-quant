# Holding Data Overlay Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow valid U.S. holdings outside the fixed 60-stock research universe to be saved, synchronized from real providers, included in holding-scoped news, and analyzed in portfolio and Today decisions without changing the fixed screening output.

**Architecture:** Keep the immutable 60-stock live snapshot as the screening and backtest baseline. Add an immutable SQLite-backed holding-data overlay, synchronize each held ticker independently through validated provider cascades, score external holdings out-of-sample against the frozen base distribution, and merge only ready overlay data at portfolio/news/Today read boundaries. Portfolio saves are immediate; background sync state is durable and honest.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, pandas, httpx, Pydantic v2, React 19, TypeScript 7, Vitest, Testing Library, Playwright.

## Global Constraints

- The fixed 60-stock universe, screening rows, scores, ranks, backtests, and public screening statistics must remain byte-for-byte unchanged by portfolio imports.
- The holding overlay exists only in `live` mode; no provider failure may fall back to demo data.
- A holding must have at least 253 valid adjusted daily sessions before full multifactor scoring.
- The target portfolio remains 20 positions, 5% per position, at most 5 positions per sector, and no leverage.
- External holdings that cannot receive a model target return `review` with null target amounts; being outside the fixed universe never means an automatic exit.
- News and AI evidence do not directly alter factor scores or target weights in this iteration.
- Providers receive only ticker symbols and necessary date ranges, never shares, cost basis, cash balance, portfolio name, or account value.
- Raw provider payloads, authorization material, environment variables, and raw exception text must not be persisted or returned.
- Sync progress uses real stages, not invented percentages.
- Existing unrelated changes in the parent A-share project must never be staged or modified.

---

### Task 1: Holding Overlay Domain Contracts and Out-of-Sample Scoring

**Files:**
- Create: `backend/src/us_stock_quant/domain/holding_overlay.py`
- Create: `backend/tests/domain/test_holding_overlay.py`
- Modify: `backend/src/us_stock_quant/domain/models.py`

**Interfaces:**
- Consumes: existing `PriceFactors`, factor weight constants, screening eligibility thresholds, and `PortfolioCandidate`.
- Produces: `HoldingSyncStage`, `HoldingSyncState`, `HoldingDataStatus`, `HoldingFactorEvidence`, `ReferenceFactorDistribution`, and `score_holding_against_reference(reference_frame, holding_row)`.

- [ ] **Step 1: Write failing domain tests**

```python
def test_external_score_does_not_mutate_reference_rows(reference_frame, intc_row):
    before = reference_frame.copy(deep=True)
    evidence = score_holding_against_reference(reference_frame, intc_row)
    pd.testing.assert_frame_equal(reference_frame, before)
    assert evidence.analysis_origin == "holding_overlay"
    assert 1 <= evidence.shadow_rank <= len(reference_frame) + 1


def test_ineligible_holding_has_no_target_candidate(reference_frame, illiquid_row):
    evidence = score_holding_against_reference(reference_frame, illiquid_row)
    assert evidence.eligible is False
    assert evidence.candidate is None
    assert "liquidity_below_minimum" in evidence.reason_codes
```

- [ ] **Step 2: Run the focused tests and preserve RED evidence**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_holding_overlay.py -q`

Expected: collection fails with `ModuleNotFoundError: us_stock_quant.domain.holding_overlay`.

- [ ] **Step 3: Implement strict domain values and frozen-reference scoring**

```python
class HoldingSyncStage(StrEnum):
    VALIDATING = "validating"
    PRICES = "prices"
    FUNDAMENTALS = "fundamentals"
    NEWS = "news"
    DECISION = "decision"
    COMPLETE = "complete"


class HoldingSyncState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    PARTIAL = "partial"
    FAILED = "failed"


def score_holding_against_reference(
    reference_frame: pd.DataFrame,
    holding_row: Mapping[str, object],
) -> HoldingFactorEvidence:
    distribution = ReferenceFactorDistribution.from_frame(reference_frame)
    return distribution.score(holding_row)
```

The implementation must copy inputs, use strict finite numeric validation, freeze winsorization bounds from the reference only, compute the external percentile without appending it to the reference, and derive shadow rank from the existing fixed total scores.

- [ ] **Step 4: Run domain tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_holding_overlay.py backend/tests/domain/test_portfolio.py -q`

Expected: all pass and existing portfolio constants remain unchanged.

- [ ] **Step 5: Commit the domain boundary**

```bash
git add backend/src/us_stock_quant/domain/holding_overlay.py backend/src/us_stock_quant/domain/models.py backend/tests/domain/test_holding_overlay.py
git commit -m "feat: define holding overlay scoring"
```

---

### Task 2: Immutable Holding Data Schema and Repository

**Files:**
- Create: `backend/alembic/versions/20260814_0009_holding_overlay.py`
- Create: `backend/src/us_stock_quant/infrastructure/holding_repositories.py`
- Create: `backend/tests/infrastructure/test_holding_overlay_migration.py`
- Create: `backend/tests/infrastructure/test_holding_repositories.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/tests/infrastructure/test_database.py`
- Modify: `backend/tests/infrastructure/test_portfolio_cash_migration.py`

**Interfaces:**
- Consumes: Task 1 enums and factor evidence.
- Produces: immutable record dataclasses plus `HoldingRepository` methods `queue_portfolio`, `positions_for_sync`, `commit_ticker_snapshot`, `latest_ticker_snapshot`, `sync_status`, `mark_stage`, `mark_failure`, `claim_sync`, and `recover_interrupted`.

- [ ] **Step 1: Write migration and repository tests first**

```python
def test_commit_snapshot_is_atomic_and_keeps_previous_active(repository, failure_hook):
    first = repository.commit_ticker_snapshot(ready_snapshot("INTC", checksum="one"))
    failure_hook.raise_before_activation()
    with pytest.raises(RuntimeError):
        repository.commit_ticker_snapshot(ready_snapshot("INTC", checksum="two"))
    assert repository.latest_ticker_snapshot("INTC").id == first.id


def test_concurrent_same_checksum_returns_committed_winner(repository):
    left = repository.commit_ticker_snapshot(ready_snapshot("INTC", checksum="same"))
    right = repository.commit_ticker_snapshot(ready_snapshot("INTC", checksum="same"))
    assert right.id == left.id
```

- [ ] **Step 2: Verify the schema tests fail before the migration exists**

Run: `backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_holding_overlay_migration.py backend/tests/infrastructure/test_holding_repositories.py -q`

Expected: failures for missing revision `20260814_0009` and missing repository module.

- [ ] **Step 3: Add exact ORM tables and Alembic upgrade/downgrade**

Create tables with named constraints:

```text
holding_instruments(ticker PK, name, exchange, sector, cik, listing_state, identity_source, validated_at)
holding_data_snapshots(id PK, ticker FK, checksum, first_session, last_session, sources_json, created_at, active, UNIQUE(ticker,checksum))
holding_bars(snapshot_id FK, ticker, session, OHLC, adjustment fields, volume, source, fetched_at, UNIQUE(snapshot_id,ticker,session))
holding_fundamentals(snapshot_id FK, ticker, observed_at, available_at, normalized factor columns, factor_coverage, provider)
portfolio_holding_syncs(portfolio_id FK, ticker, run_id, stage, state, role_status_json, safe_error_json, last_success_at, updated_at, UNIQUE(portfolio_id,ticker))
holding_factor_snapshots(id PK, base_snapshot_id FK, ticker, holding_checksum, evidence_json, created_at, UNIQUE(base_snapshot_id,ticker,holding_checksum))
```

All state/check columns use explicit `CHECK` constraints. The downgrade removes only these six tables in reverse dependency order.

- [ ] **Step 4: Implement repository records and transactional commands**

```python
@dataclass(frozen=True, slots=True)
class HoldingTickerSnapshotRecord:
    id: str
    ticker: str
    checksum: str
    bars: Sequence[HoldingBarRecord]
    fundamentals: HoldingFundamentalRecord | None
    sources: Mapping[str, str]
    created_at: datetime


```

`HoldingRepository.commit_ticker_snapshot(record)` returns the already committed record when the checksum exists; otherwise it inserts the immutable children, deactivates the prior ticker snapshot, activates the new record, and returns it in one `session.begin()` transaction. `sync_status(portfolio_id)` reconstructs the strict aggregate from all per-ticker rows. Safe errors accept only fixed code/retryable pairs.

- [ ] **Step 5: Run migration round-trip and repository suites**

Run: `backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_holding_overlay_migration.py backend/tests/infrastructure/test_holding_repositories.py backend/tests/infrastructure/test_database.py backend/tests/infrastructure/test_portfolio_cash_migration.py -q`

Expected: upgrade, downgrade, re-upgrade, rollback, concurrency, and FK checks all pass.

- [ ] **Step 6: Commit persistence**

```bash
git add backend/alembic/versions/20260814_0009_holding_overlay.py backend/src/us_stock_quant/infrastructure/orm.py backend/src/us_stock_quant/infrastructure/holding_repositories.py backend/tests/infrastructure/test_holding_overlay_migration.py backend/tests/infrastructure/test_holding_repositories.py backend/tests/infrastructure/test_database.py backend/tests/infrastructure/test_portfolio_cash_migration.py
git commit -m "feat: persist immutable holding data"
```

---

### Task 3: Real Holding Identity and Historical Price Providers

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/massive_history_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/holding_data_provider.py`
- Create: `backend/tests/infrastructure/test_massive_history_provider.py`
- Create: `backend/tests/infrastructure/test_holding_data_provider.py`
- Create: `backend/tests/fixtures/massive_intc_daily.json`
- Modify: `backend/src/us_stock_quant/infrastructure/nasdaq_provider.py`
- Modify: `backend/src/us_stock_quant/infrastructure/yahoo_provider.py`

**Interfaces:**
- Consumes: `NasdaqUniverseProvider.current()`, `YahooProvider.prices()`, optional Massive key, and optional SEC fundamental provider.
- Produces: `MassiveHistoryProvider.prices(tickers, start, end)`, `HoldingDataProvider.validate(ticker)`, and `HoldingDataProvider.fetch(ticker, start, end, decision_time)`.

- [ ] **Step 1: Write offline provider contract tests**

```python
def test_massive_maps_adjusted_daily_bars_and_follows_same_host_next_url(provider, transport):
    transport.enqueue_json(load_fixture("massive_intc_daily.json"))
    frame = provider.prices(["INTC"], date(2025, 1, 1), date(2026, 1, 1))
    assert frame["ticker"].unique().tolist() == ["INTC"]
    assert frame["session"].is_monotonic_increasing
    assert (frame["adjusted_close"] > 0).all()


def test_massive_rejects_cross_host_next_url_without_sending_key(provider, transport):
    transport.enqueue_json({"status": "OK", "results": [], "next_url": "https://evil.invalid/page"})
    with pytest.raises(ProviderError, match="schema changed"):
        provider.prices(["INTC"], date(2025, 1, 1), date(2026, 1, 1))
    assert all("evil.invalid" not in str(request.url) for request in transport.requests)


def test_cascade_uses_massive_when_yahoo_is_retryably_unavailable(cascade, yahoo, massive):
    yahoo.error = ProviderError("safe", category="network", retryable=True)
    bundle = cascade.fetch("INTC", date(2025, 1, 1), date(2026, 1, 1), NOW)
    assert bundle.sources["history"] == "massive"
    assert massive.requested_tickers == ["INTC"]


def test_cascade_never_sends_position_details(cascade, recording_transport):
    cascade.fetch("INTC", date(2025, 1, 1), date(2026, 1, 1), NOW)
    serialized = "\n".join(str(request.url) for request in recording_transport.requests)
    assert "shares" not in serialized
    assert "cost_basis" not in serialized
    assert "cash_balance" not in serialized
```

- [ ] **Step 2: Run tests and confirm missing adapters are the only RED reason**

Run: `backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_massive_history_provider.py backend/tests/infrastructure/test_holding_data_provider.py -q`

Expected: collection failures for the two missing modules.

- [ ] **Step 3: Implement the Massive Custom Bars adapter**

```python
class MassiveHistoryProvider:
    URL = "https://api.massive.com/v2/aggs/ticker/{ticker}/range/1/day/{start}/{end}"
```

Use a bearer authorization header, `adjusted=true`, `sort=asc`, `limit=50000`, 30-second timeout, no redirects, 16 MiB response limit, same-scheme/same-host `next_url`, strict OHLC/volume/session mapping, and fixed ProviderError categories for authentication, license, rate limit, network, unavailable, and schema change.

- [ ] **Step 4: Implement the identity/history/fundamental cascade**

```python
@dataclass(frozen=True, slots=True)
class HoldingDataBundle:
    identity: HoldingIdentity
    bars: pd.DataFrame
    fundamentals: Mapping[str, object] | None
    sources: Mapping[str, str]
```

`HoldingDataProvider.validate(ticker)` returns a strict `HoldingIdentity` from the Nasdaq listing frame. `fetch(ticker, start, end, decision_time)` returns the bundle above. Yahoo is first for history; only retryable/unavailable outcomes fall through to configured Massive. SEC failure leaves fundamentals absent and records partial coverage. Provider errors are safe and never interpolate raw exceptions.

- [ ] **Step 5: Run focused and existing market-provider tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_massive_history_provider.py backend/tests/infrastructure/test_holding_data_provider.py backend/tests/infrastructure/test_massive_eod_provider.py -q`

Expected: all pass without network access.

- [ ] **Step 6: Commit providers**

```bash
git add backend/src/us_stock_quant/infrastructure/massive_history_provider.py backend/src/us_stock_quant/infrastructure/holding_data_provider.py backend/src/us_stock_quant/infrastructure/nasdaq_provider.py backend/src/us_stock_quant/infrastructure/yahoo_provider.py backend/tests/infrastructure/test_massive_history_provider.py backend/tests/infrastructure/test_holding_data_provider.py backend/tests/fixtures/massive_intc_daily.json
git commit -m "feat: fetch real holding market data"
```

---

### Task 4: Durable Per-Ticker Holding Sync Orchestration

**Files:**
- Create: `backend/src/us_stock_quant/application/holding_sync.py`
- Create: `backend/tests/application/test_holding_sync.py`
- Modify: `backend/src/us_stock_quant/application/run_manager.py`
- Create: `backend/tests/application/test_run_manager.py`

**Interfaces:**
- Consumes: `HoldingRepository`, `HoldingDataProvider`, `DataService`, `ScreeningService`, Task 1 scoring, and `RunManager`.
- Produces: `HoldingSyncService.submit(portfolio_id) -> str`, `sync(portfolio_id) -> str`, `retry(portfolio_id) -> str`, `status(portfolio_id) -> PortfolioHoldingSyncRecord`, `recover_interrupted()`, and an optional `on_portfolio_ready(portfolio_id)` callback invoked only for the still-current live portfolio.

- [ ] **Step 1: Write orchestration tests for real stages and partial success**

```python
def test_sync_commits_intc_then_scores_against_unchanged_base(service, repository, screenings):
    before = screenings.latest(DataMode.LIVE)
    service.sync("portfolio-intc")
    assert repository.latest_ticker_snapshot("INTC") is not None
    assert screenings.latest(DataMode.LIVE) == before


def test_one_failed_ticker_does_not_roll_back_ready_ticker(service, repository, provider):
    provider.fail_for.add("BROKEN")
    service.sync("portfolio-two-symbols")
    assert repository.sync_item("portfolio-two-symbols", "INTC").state is HoldingSyncState.READY
    assert repository.sync_item("portfolio-two-symbols", "BROKEN").state is HoldingSyncState.FAILED


def test_base_snapshot_change_recomputes_factor_evidence(service, repository, data):
    data.switch_after_fetch = True
    service.sync("portfolio-intc")
    evidence = repository.latest_factor_evidence("INTC")
    assert evidence.base_snapshot_id == data.active_snapshot(DataMode.LIVE).id


def test_duplicate_submit_returns_existing_running_run(service, runs):
    first = service.submit("portfolio-intc")
    second = service.submit("portfolio-intc")
    assert second == first
    assert runs.count(kind="holding_sync") == 1


def test_restart_marks_orphan_running_rows_retryable(service, repository):
    repository.seed_running("portfolio-intc", "INTC", run_id="run-dead")
    service.recover_interrupted()
    item = repository.sync_item("portfolio-intc", "INTC")
    assert item.state is HoldingSyncState.FAILED
    assert item.safe_error.code == "sync_interrupted"
    assert item.safe_error.retryable is True
```

- [ ] **Step 2: Confirm RED**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_holding_sync.py backend/tests/application/test_run_manager.py -q`

Expected: missing `holding_sync` module and failing RunManager deduplication contract.

- [ ] **Step 3: Add safe run deduplication and stage-aware sync**

```python
class HoldingSyncService:
    def submit(self, portfolio_id: str) -> str:
        existing = self.repository.claim_sync(portfolio_id)
        if existing.run_id is not None:
            return existing.run_id
        return self.runs.submit(
            "holding_sync",
            lambda: self.sync(portfolio_id),
            request={"portfolio_id": portfolio_id},
        )
```

Each ticker advances durable stages. Successful bundles commit independently. After remote fetch, re-read the active base snapshot; if it changed, generate evidence against the new snapshot before marking decision-ready.

After all ticker attempts, compare `portfolio_id` with `PortfolioService.default(DataMode.LIVE)["id"]`. Invoke `on_portfolio_ready(portfolio_id)` only when they still match, so an older background task cannot refresh news or Today for a replaced portfolio.

- [ ] **Step 4: Run orchestration and run-manager tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_holding_sync.py backend/tests/application/test_run_manager.py -q`

Expected: all pass, including restart and race cases.

- [ ] **Step 5: Commit orchestration**

```bash
git add backend/src/us_stock_quant/application/holding_sync.py backend/src/us_stock_quant/application/run_manager.py backend/tests/application/test_holding_sync.py backend/tests/application/test_run_manager.py
git commit -m "feat: synchronize portfolio holdings"
```

---

### Task 5: Portfolio Import and Partial Overlay Analysis

**Files:**
- Create: `backend/src/us_stock_quant/application/holding_analysis.py`
- Create: `backend/tests/application/test_holding_analysis.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/tests/application/test_services.py`
- Modify: `backend/tests/application/test_today_decision.py`

**Interfaces:**
- Consumes: holding repository snapshots/evidence and existing base frames.
- Produces: saved outside-universe positions, analysis union with `analysis_origin`, `sync_state`, `factor_evidence`, `data_coverage`, and `unavailable_positions`.

- [ ] **Step 1: Write INTC import and partial-analysis tests**

```python
def test_import_preserves_intc_outside_fixed_universe(portfolio_service):
    result = portfolio_service.import_portfolio(
        "My holdings", [{"ticker": "INTC", "shares": 10, "cost_basis": 22}], mode=DataMode.LIVE
    )
    assert result["invalid_tickers"] == []
    assert portfolio_service.default(DataMode.LIVE)["positions"][0]["ticker"] == "INTC"


def test_pending_external_holding_is_reported_without_crashing_analysis(service, portfolio_id):
    analysis = service.analysis(portfolio_id, mode=DataMode.LIVE)
    assert [item["ticker"] for item in analysis["unavailable_positions"]] == ["INTC"]
    assert analysis["positions"][0]["ticker"] == "AAPL"


def test_ready_external_holding_participates_in_risk_matrix(service, ready_intc_portfolio_id):
    analysis = service.analysis(ready_intc_portfolio_id, mode=DataMode.LIVE)
    assert {item["ticker"] for item in analysis["positions"]} == {"AAPL", "INTC"}
    assert set(analysis["correlation"]) == {"AAPL", "INTC"}
    intc = next(item for item in analysis["positions"] if item["ticker"] == "INTC")
    assert intc["analysis_origin"] == "holding_overlay"
```

- [ ] **Step 2: Run the focused tests and confirm current universe rejection**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_holding_analysis.py backend/tests/application/test_services.py backend/tests/application/test_today_decision.py -q`

Expected: INTC remains in `invalid_tickers` and current analysis raises on missing history.

- [ ] **Step 3: Implement overlay-aware import and analysis**

```python
@dataclass(frozen=True, slots=True)
class PortfolioAnalysisInputs:
    histories: Mapping[str, pd.DataFrame]
    sectors: Mapping[str, str]
    origins: Mapping[str, Literal["screening_universe", "holding_overlay"]]
    unavailable: Sequence[UnavailableHolding]
```

Syntactically valid live tickers are saved and queued. Base histories are read unchanged; ready overlay histories are appended only in memory. Pending/failed overlay tickers are excluded from numeric matrices and returned explicitly. If none are analyzable, raise `PortfolioDataNotReadyError` with fixed safe details.

- [ ] **Step 4: Map shadow candidates without forcing automatic exits**

Ready eligible overlay holdings join only the user-specific target-plan candidate list. `PortfolioAction.REVIEW` with no target remains `review`; Today must not translate it into `exit` or zero target fields.

- [ ] **Step 5: Run portfolio and Today service tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_holding_analysis.py backend/tests/application/test_services.py backend/tests/application/test_today_decision.py backend/tests/domain/test_portfolio.py -q`

Expected: all pass; existing fixed-universe cases remain unchanged.

- [ ] **Step 6: Commit portfolio analysis**

```bash
git add backend/src/us_stock_quant/application/holding_analysis.py backend/src/us_stock_quant/application/services.py backend/tests/application/test_holding_analysis.py backend/tests/application/test_services.py backend/tests/application/test_today_decision.py
git commit -m "feat: analyze external portfolio holdings"
```

---

### Task 6: Holding-Scoped News Universe and Refresh

**Files:**
- Modify: `backend/src/us_stock_quant/application/news_universe.py`
- Modify: `backend/src/us_stock_quant/application/news_service.py`
- Modify: `backend/src/us_stock_quant/application/news_ingestion.py`
- Modify: `backend/src/us_stock_quant/infrastructure/news_repositories.py`
- Modify: `backend/tests/application/test_news_universe.py`
- Modify: `backend/tests/application/test_news_service.py`
- Modify: `backend/tests/application/test_news_ingestion.py`

**Interfaces:**
- Consumes: ready `holding_instruments`, current default live portfolio, and existing NewsScope.HOLDINGS.
- Produces: merged effective universe and `NewsService.refresh_holdings(portfolio_id, generic_run_id=None)`.

- [ ] **Step 1: Write news-universe and scoped-refresh tests**

```python
def test_news_universe_merges_ready_intc_without_changing_base_rows(service, base_rows):
    result = service.resolve(DataMode.LIVE)
    assert next(item for item in result.identities if item.ticker == "INTC").is_holding is True
    assert [item for item in result.identities if item.ticker != "INTC"] == base_rows


def test_news_holding_count_uses_current_portfolio_not_prior_run(news_service):
    page = news_service.events(mode=DataMode.LIVE, limit=20)
    assert page["snapshot"]["holding_count"] == 2


def test_holding_refresh_requests_only_holding_scope(news_service, coordinator):
    news_service.refresh_holdings("portfolio-intc")
    assert coordinator.last_request.scope is NewsScope.HOLDINGS


def test_removed_holding_is_not_flagged_in_next_universe(service, replace_portfolio):
    replace_portfolio(with_tickers=["AAPL"])
    result = service.resolve(DataMode.LIVE)
    assert all(item.ticker != "INTC" for item in result.identities)
```

- [ ] **Step 2: Verify the current universe drops INTC**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_news_universe.py backend/tests/application/test_news_service.py backend/tests/application/test_news_ingestion.py -q`

Expected: new INTC merge/count/scope assertions fail.

- [ ] **Step 3: Merge overlay identities and expose scope in refresh**

```python
def refresh_holdings(self, portfolio_id: str, generic_run_id: str | None = None) -> NewsRunResult:
    return self.refresh(
        mode=DataMode.LIVE,
        phase=NewsRunPhase.FIXED,
        scope=NewsScope.HOLDINGS,
        slot=f"portfolio-{portfolio_id}",
        generic_run_id=generic_run_id,
    )
```

Overlay identities use `rank=None`, `is_top30=False`, and `is_holding=True`. Base identities remain byte-identical. Public state export excludes overlay-only identities and current-holding flags.

- [ ] **Step 4: Run the full news regression group**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_news_universe.py backend/tests/application/test_news_service.py backend/tests/application/test_news_ingestion.py backend/tests/infrastructure/test_news_repositories.py -q`

Expected: all pass and existing budget/cursor/provider behavior remains intact.

- [ ] **Step 5: Commit news integration**

```bash
git add backend/src/us_stock_quant/application/news_universe.py backend/src/us_stock_quant/application/news_service.py backend/src/us_stock_quant/application/news_ingestion.py backend/src/us_stock_quant/infrastructure/news_repositories.py backend/tests/application/test_news_universe.py backend/tests/application/test_news_service.py backend/tests/application/test_news_ingestion.py
git commit -m "feat: refresh news for portfolio holdings"
```

---

### Task 7: Today Decision Overlay Amounts and News Evidence

**Files:**
- Create: `backend/src/us_stock_quant/application/holding_decisions.py`
- Create: `backend/tests/application/test_holding_decisions.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/infrastructure/news_repositories.py`
- Modify: `backend/tests/application/test_today_decision.py`

**Interfaces:**
- Consumes: ready overlay evidence, account basis, target plan, and safe recent news summaries.
- Produces: Today action fields `analysis_origin`, `data_status`, `factor_coverage`, `shadow_score`, `shadow_rank`, nullable target amounts, and `news_evidence`.

- [ ] **Step 1: Write amount and review-semantics tests**

```python
def test_eligible_intc_gets_five_percent_target_amount_and_shares(builder, eligible_evidence):
    action = builder.build(holding("INTC", shares=10, price=20), eligible_evidence, account_value=10_000)
    assert action["target_weight"] == 0.05
    assert action["target_value"] == 500
    assert action["target_shares"] == 25
    assert action["share_delta"] == 15


def test_ineligible_intc_review_has_null_target_fields(builder, ineligible_evidence):
    action = builder.build(holding("INTC", shares=10, price=20), ineligible_evidence, account_value=10_000)
    assert action["action"] == "review"
    for key in ("target_weight", "target_value", "target_shares", "share_delta", "dollar_delta"):
        assert action[key] is None


def test_news_evidence_does_not_change_target_weight(builder, eligible_evidence):
    positive = builder.build(holding("INTC", shares=10, price=20), eligible_evidence, account_value=10_000, news=[news("positive")])
    negative = builder.build(holding("INTC", shares=10, price=20), eligible_evidence, account_value=10_000, news=[news("negative")])
    assert positive["target_weight"] == negative["target_weight"] == 0.05


def test_pending_intc_is_visible_in_unavailable_positions(today_service):
    result = today_service.get(DataMode.LIVE)
    assert result["unavailable_positions"][0]["ticker"] == "INTC"
```

- [ ] **Step 2: Run tests and confirm current automatic-exit behavior fails**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_holding_decisions.py backend/tests/application/test_today_decision.py -q`

Expected: current code returns `exit` and zero-dollar targets for the out-of-universe holding.

- [ ] **Step 3: Implement explicit overlay action construction**

```python
def empty_review_targets() -> dict[str, None]:
    return {
        "target_shares": None,
        "share_delta": None,
        "target_value": None,
        "dollar_delta": None,
        "target_weight": None,
        "weight_delta": None,
    }
```

When target is absent, action is `review` and `target_shares`, `share_delta`, `target_value`, `dollar_delta`, `target_weight`, and `weight_delta` are null. When selected, target weight is exactly 0.05 and calculations use the reproducible daily reference price.

- [ ] **Step 4: Run Today and portfolio regression tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_holding_decisions.py backend/tests/application/test_today_decision.py backend/tests/application/test_holding_analysis.py -q`

Expected: all pass with existing funding and no-leverage invariants.

- [ ] **Step 5: Commit decisions**

```bash
git add backend/src/us_stock_quant/application/holding_decisions.py backend/src/us_stock_quant/application/services.py backend/src/us_stock_quant/infrastructure/news_repositories.py backend/tests/application/test_holding_decisions.py backend/tests/application/test_today_decision.py
git commit -m "feat: decide actions for external holdings"
```

---

### Task 8: Container Wiring, API Contracts, Recovery, and Safe Errors

**Files:**
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/api/app.py`
- Modify: `backend/src/us_stock_quant/api/routes/portfolio.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/errors.py`
- Create: `backend/tests/api/test_portfolio_overlay_routes.py`
- Create: `backend/tests/application/test_container.py`
- Modify: `backend/tests/api/test_endpoints.py`

**Interfaces:**
- Consumes: Tasks 2–7 services.
- Produces: import response with sync metadata, GET/POST sync routes, partial analysis DTO, safe 409, startup recovery, and container lifecycle closure.

- [ ] **Step 1: Write strict route and lifecycle tests**

```python
def test_import_intc_returns_201_and_queued_sync(client):
    response = client.post("/api/v1/portfolio/import", json=intc_payload())
    assert response.status_code == 201
    assert response.json()["sync_state"] == "queued"
    assert response.json()["sync_run_id"].startswith("run-")


def test_get_sync_returns_strict_per_ticker_status(client, imported_intc):
    response = client.get(f"/api/v1/portfolio/{imported_intc}/sync")
    assert response.status_code == 200
    assert response.json()["items"][0]["ticker"] == "INTC"


def test_retry_returns_same_run_when_already_running(client, running_intc):
    response = client.post(f"/api/v1/portfolio/{running_intc.portfolio_id}/sync")
    assert response.status_code == 202
    assert response.json()["run_id"] == running_intc.run_id


def test_analysis_not_ready_returns_safe_409_without_raw_error(client, pending_intc):
    response = client.get(f"/api/v1/portfolio/{pending_intc}/analysis")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "portfolio_data_not_ready"
    assert response.json()["error"]["details"] == {"tickers": ["INTC"]}


def test_startup_recovers_interrupted_holding_syncs(container_factory, repository):
    repository.seed_running("portfolio-intc", "INTC", run_id="run-dead")
    with container_factory():
        pass
    assert repository.sync_item("portfolio-intc", "INTC").safe_error.code == "sync_interrupted"
```

- [ ] **Step 2: Verify route tests fail with missing fields and routes**

Run: `backend/.venv/bin/python -m pytest backend/tests/api/test_portfolio_overlay_routes.py backend/tests/application/test_container.py backend/tests/api/test_endpoints.py -q`

Expected: import rejects INTC or omits `sync_run_id`; sync routes return 404.

- [ ] **Step 3: Add strict Pydantic DTOs and routes**

```python
class HoldingPositionSyncRead(StrictApiModel):
    ticker: str
    stage: Literal["validating", "prices", "fundamentals", "news", "decision", "complete"]
    state: Literal["queued", "running", "ready", "partial", "failed"]
    sources: dict[str, str]
    data_as_of: date | None
    last_success_at: datetime | None
    error: SafeHoldingErrorRead | None


@router.get("/{portfolio_id}/sync", response_model=PortfolioHoldingSyncRead)
def sync_status(portfolio_id: str, container: Container = Depends(get_container)):
    return container.holding_sync.status(portfolio_id)


@router.post("/{portfolio_id}/sync", response_model=RunAccepted, status_code=202)
def retry_sync(portfolio_id: str, container: Container = Depends(get_container)):
    return RunAccepted(run_id=container.holding_sync.retry(portfolio_id))
```

- [ ] **Step 4: Wire providers and startup recovery**

Construct one shared `HoldingRepository`, optional `MassiveHistoryProvider`, `HoldingDataProvider`, and `HoldingSyncService`. After constructing `NewsService`, register `lambda portfolio_id: news.refresh_holdings(portfolio_id)` as the holding-sync ready callback. On lifespan start call `recover_interrupted()` before background schedulers. Close any owned http clients through the existing container boundary.

- [ ] **Step 5: Run API and container tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/api/test_portfolio_overlay_routes.py backend/tests/application/test_container.py backend/tests/api/test_endpoints.py -q`

Expected: all pass with strict response validation and safe failures.

- [ ] **Step 6: Commit backend composition**

```bash
git add backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/api/app.py backend/src/us_stock_quant/api/routes/portfolio.py backend/src/us_stock_quant/api/schemas.py backend/src/us_stock_quant/api/errors.py backend/tests/api/test_portfolio_overlay_routes.py backend/tests/application/test_container.py backend/tests/api/test_endpoints.py
git commit -m "feat: expose holding synchronization API"
```

---

### Task 9: Frontend Strict Client Contracts and Polling

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Create: `frontend/src/api/useHoldingSync.ts`
- Create: `frontend/src/api/useHoldingSync.test.tsx`

**Interfaces:**
- Consumes: Task 8 API DTOs and existing generic Run polling.
- Produces: `HoldingSyncStatus`, expanded `PortfolioAnalysis`, `importPortfolio`, `holdingSync`, `retryHoldingSync`, and an abort-safe polling hook.

- [ ] **Step 1: Write strict-decoder and stale-request tests**

```typescript
it("decodes queued INTC sync metadata and strict ticker stages", async () => {
  const fetcher = vi.fn(async () => new Response(JSON.stringify(syncJson), { status: 200 }));
  const result = await new ApiClient("", fetcher).holdingSync("portfolio-intc");
  expect(result.items[0]).toMatchObject({ ticker: "INTC", stage: "prices", state: "running" });
});

it("rejects secret-shaped non-object error details", async () => {
  const item = Object.assign({}, syncJson.items[0], { error: { code: "provider_failed", retryable: true, details: "api_key=secret" } });
  const payload = Object.assign({}, syncJson, { items: [item] });
  const fetcher = vi.fn(async () => new Response(JSON.stringify(payload), { status: 200 }));
  await expect(new ApiClient("", fetcher).holdingSync("portfolio-intc")).rejects.toMatchObject({ code: "invalid_response" });
});

it("does not let an old portfolio poll overwrite the new portfolio", async () => {
  const harness = renderHook(() => useHoldingSync(currentPortfolioId));
  rerenderWithPortfolio(harness, "portfolio-new");
  oldRequest.resolve(oldSyncJson);
  newRequest.resolve(newSyncJson);
  await waitFor(() => expect(harness.result.current.status?.portfolio_id).toBe("portfolio-new"));
});
```

- [ ] **Step 2: Run frontend client tests and confirm RED**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/api/useHoldingSync.test.tsx`

Expected: missing methods/types and decoder failures.

- [ ] **Step 3: Add strict contracts and client methods**

```typescript
export type HoldingSyncStage = "validating" | "prices" | "fundamentals" | "news" | "decision" | "complete";
export type HoldingSyncState = "queued" | "running" | "ready" | "partial" | "failed";

async holdingSync(portfolioId: string, signal?: AbortSignal): Promise<PortfolioHoldingSync> {
  const value = await this.request<unknown>(`/api/v1/portfolio/${encodeURIComponent(portfolioId)}/sync`, { signal });
  return decodePortfolioHoldingSync(value);
}

async retryHoldingSync(portfolioId: string): Promise<Run> {
  const value = await this.post<unknown>(`/api/v1/portfolio/${encodeURIComponent(portfolioId)}/sync`, {});
  return decodeGenericRun(value);
}
```

Decoders reject unknown enum values, non-finite numbers, non-object errors, and extra sensitive nested content. Polling stops at all terminal per-ticker states and aborts when portfolio ID changes.

- [ ] **Step 4: Run client tests and typecheck**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/api/useHoldingSync.test.tsx && npm run typecheck`

Expected: all pass.

- [ ] **Step 5: Commit frontend data boundary**

```bash
git add frontend/src/api/contracts.ts frontend/src/api/client.ts frontend/src/api/client.test.ts frontend/src/api/useHoldingSync.ts frontend/src/api/useHoldingSync.test.tsx
git commit -m "feat: add holding sync client"
```

---

### Task 10: Portfolio Sync UI and Partial Diagnostics

**Files:**
- Create: `frontend/src/features/portfolio/HoldingSyncPanel.tsx`
- Create: `frontend/src/features/portfolio/HoldingSyncPanel.test.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.test.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioImportPanel.tsx`
- Modify: `frontend/src/styles.css`

**Interfaces:**
- Consumes: Task 9 hook/contracts.
- Produces: immediate save flow, stage/source/as-of status, partial diagnostics, retry, and no fake zero/exit display.

- [ ] **Step 1: Write component behavior tests**

```typescript
it("saves INTC, shows validating, and unlocks the editor before sync completes", async () => {
  renderPortfolio({ importResult: queuedIntcImport, syncResult: runningIntcSync });
  await userEvent.type(screen.getByLabelText("股票代码"), "INTC");
  await userEvent.type(screen.getByLabelText("数量"), "10");
  await userEvent.click(screen.getByRole("button", { name: "保存并分析" }));
  expect(await screen.findByText("验证代码")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "保存并分析" })).toBeEnabled();
});

it("shows ready AAPL while INTC remains retryable without replacing the page", async () => {
  renderPortfolio({ analysis: partialAnalysis, syncResult: partialIntcSync });
  expect(await screen.findByText("AAPL")).toBeInTheDocument();
  expect(screen.getByText("INTC 数据待修复")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试 INTC" })).toBeEnabled();
});

it("renders review with blank target values instead of $0 and exit", () => {
  renderPortfolio({ analysis: reviewIntcAnalysis, syncResult: readyIntcSync });
  expect(screen.getByText("专项复核")).toBeInTheDocument();
  expect(screen.queryByText("建议清仓")).not.toBeInTheDocument();
  expect(screen.queryByText("目标 $0")).not.toBeInTheDocument();
});
```

- [ ] **Step 2: Run portfolio component tests and confirm RED**

Run: `cd frontend && npm test -- --run src/features/portfolio/HoldingSyncPanel.test.tsx src/features/portfolio/PortfolioPage.test.tsx`

Expected: missing panel and current import waits for immediate analysis.

- [ ] **Step 3: Implement the sync panel and save-first page flow**

```tsx
<HoldingSyncPanel
  status={sync.status}
  onRetry={() => sync.retry()}
  retrying={sync.retrying}
/>
```

Change the submit button copy to `正在保存…`. After 201, show sync immediately, keep the saved rows, poll safely, and refresh analysis when usable data changes. Render sources and dates with semantic `<time>` elements.

- [ ] **Step 4: Add responsive styles and accessibility behavior**

At 390px, each ticker uses two rows: ticker/stage/state first, source/date/retry second. Controls have at least 44px touch height, status changes use a non-disruptive live region, and no content creates horizontal overflow.

- [ ] **Step 5: Run portfolio tests, typecheck, and build**

Run: `cd frontend && npm test -- --run src/features/portfolio/HoldingSyncPanel.test.tsx src/features/portfolio/PortfolioPage.test.tsx src/features/portfolio/PortfolioImportPanel.test.tsx && npm run typecheck && npm run build`

Expected: all pass.

- [ ] **Step 6: Commit portfolio UI**

```bash
git add frontend/src/features/portfolio/HoldingSyncPanel.tsx frontend/src/features/portfolio/HoldingSyncPanel.test.tsx frontend/src/features/portfolio/PortfolioPage.tsx frontend/src/features/portfolio/PortfolioPage.test.tsx frontend/src/features/portfolio/PortfolioImportPanel.tsx frontend/src/styles.css
git commit -m "feat: show holding synchronization"
```

---

### Task 11: Today and News UI Evidence

**Files:**
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`
- Modify: `frontend/src/features/news/NewsStatusRail.tsx`
- Modify: `frontend/src/features/news/NewsPage.test.tsx`
- Modify: `frontend/src/styles.css`

**Interfaces:**
- Consumes: expanded Today action and current News snapshot contracts.
- Produces: explicit `固定研究池` / `持仓专项分析` labels, shadow evidence, safe review cards, current holding count, and news evidence links.

- [ ] **Step 1: Write Today and News behavior tests**

```typescript
it("labels INTC as holding overlay and shows exact five-percent amount evidence", () => {
  renderToday(readyIntcDecision);
  expect(screen.getByText("持仓专项分析")).toBeInTheDocument();
  expect(screen.getByText("目标权重 5.0%")).toBeInTheDocument();
});

it("shows review reasons without sell dollars when overlay target is absent", () => {
  renderToday(reviewIntcDecision);
  expect(screen.getByText("因子覆盖不足，专项复核")).toBeInTheDocument();
  expect(screen.queryByText(/卖出 \$/)).not.toBeInTheDocument();
});

it("shows current holding_count including INTC before a later news run succeeds", () => {
  renderNews(makeNewsStatus({ holding_count: 2 }));
  expect(screen.getByText("已跟踪持仓 2")).toBeInTheDocument();
});
```

- [ ] **Step 2: Run page tests and confirm RED**

Run: `cd frontend && npm test -- --run src/features/today/TodayPage.test.tsx src/features/news/NewsPage.test.tsx`

Expected: overlay labels/evidence are missing or zero targets are rendered.

- [ ] **Step 3: Implement evidence rendering**

Render model amount fields only when non-null. For review, show factor coverage, shadow position, unavailable reason, data session, and recent news evidence. News source health remains independent from holding sync state.

- [ ] **Step 4: Run page tests and frontend full suite**

Run: `cd frontend && npm test -- --run && npm run typecheck && npm run build`

Expected: all frontend tests, typecheck, and production build pass.

- [ ] **Step 5: Commit Today/News UI**

```bash
git add frontend/src/features/today/TodayPage.tsx frontend/src/features/today/TodayPage.test.tsx frontend/src/features/news/NewsStatusRail.tsx frontend/src/features/news/NewsPage.test.tsx frontend/src/styles.css
git commit -m "feat: explain external holding decisions"
```

---

### Task 12: End-to-End Invariants, Operations, and Completion Audit

**Files:**
- Create: `backend/tests/integration/test_holding_overlay_workflow.py`
- Create: `frontend/e2e/holding-overlay.spec.ts`
- Modify: `README.md`
- Modify: `docs/operations.md`
- Modify: `scripts/verify-no-secret.mjs`

**Interfaces:**
- Consumes: the complete vertical feature.
- Produces: executable proof for INTC, immutable screening, holding news, Today output, removal, privacy, responsive UI, and no-order boundaries.

- [ ] **Step 1: Write the integrated backend workflow test**

```python
def test_intc_overlay_does_not_change_screening_and_reaches_news_and_today(app):
    before = app.screenings.latest(DataMode.LIVE)
    portfolio = import_intc(app)
    app.holding_sync.sync(portfolio["id"])
    after = app.screenings.latest(DataMode.LIVE)
    assert after == before
    assert "INTC" in holding_news_symbols(app)
    assert today_action(app, "INTC")["analysis_origin"] == "holding_overlay"
```

Also assert removal, provider failure with last-good cache, no demo source, no order rows/calls, and no private holding identity in public news export.

- [ ] **Step 2: Run backend integration and full backend tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/integration/test_holding_overlay_workflow.py -q`

Expected: integrated workflow passes offline.

Run: `backend/.venv/bin/python -m pytest backend/tests -q`

Expected: the complete backend suite passes; only explicitly opt-in live smoke tests may skip.

- [ ] **Step 3: Add Playwright desktop/mobile acceptance**

```typescript
test("INTC sync reaches holding news and Today without changing screening", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/portfolio");
  await page.getByLabel("股票代码").fill("INTC");
  await page.getByLabel("数量").fill("10");
  await page.getByRole("button", { name: "保存并分析" }).click();
  await expect(page.getByText("同步行情")).toBeVisible();
  await expect(page.getByText("持仓专项分析")).toBeVisible();
  await page.getByRole("link", { name: "新闻" }).click();
  await expect(page.getByText("已跟踪持仓 1")).toBeVisible();
  await page.getByRole("link", { name: "今日决策" }).click();
  await expect(page.getByText("INTC")).toBeVisible();
});
```

Use deterministic E2E provider fixtures through the real API/service stack. Test 1440x1000 and 390x844, console errors, retry, no horizontal overflow, and no `$0`/automatic-exit placeholder for review.

- [ ] **Step 4: Document operation and privacy**

Document Yahoo primary/Massive fallback, provider-plan limitations, local-only holdings, stage meanings, retry, stale cache, 253-session requirement, 70% factor coverage, fixed-60 invariant, and the absence of broker/order operations.

- [ ] **Step 5: Run all gates**

Run: `make verify`

Expected: backend tests, frontend tests, Ruff, typecheck, and production build pass.

Run: `make e2e`

Expected: complete Playwright suite passes.

Run: `node scripts/verify-no-secret.mjs && git diff --check`

Expected: `No provider secrets found.` and no whitespace errors.

- [ ] **Step 6: Perform requirement-by-requirement completion audit**

Verify from current evidence:

```text
INTC saved outside fixed 60
fixed screening response unchanged
real price/fundamental sources with safe fallbacks
current holding news and holding_count
Today overlay action or explicit review
partial and stale recovery
restart and concurrency behavior
desktop/mobile UI
no demo fallback
no provider secret exposure
no order/broker writes
```

- [ ] **Step 7: Commit acceptance and operations**

```bash
git add backend/tests/integration/test_holding_overlay_workflow.py frontend/e2e/holding-overlay.spec.ts README.md docs/operations.md scripts/verify-no-secret.mjs
git commit -m "test: verify holding overlay workflow"
```
