# Multi-Source Realtime Data Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add auditable Nasdaq, SEC, U.S. Treasury, Alpaca, and Twelve Data integrations so Northstar can build multi-source daily snapshots and monitor holdings plus Top 20 quotes without letting intraday data alter research signals.

**Architecture:** Keep vendor SDKs and HTTP shapes inside infrastructure adapters. A new daily coordinator composes immutable daily snapshots, while a separate asynchronous QuoteHub manages ephemeral intraday quotes and broadcasts normalized events. Daily research continues to reference snapshot IDs only; realtime quotes live in a replaceable cache and may generate observation alerts but never feed screening or backtests.

**Tech Stack:** Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy 2, Alembic, pandas, httpx, websockets, pytest, React 19, TypeScript 7, Vite 8, Vitest, Testing Library, Playwright, SQLite, Parquet.

## Global Constraints

- Run test, build, and application commands from `/Users/weiyuan/jinrong/us-stock-quant`. Run each `git add`/`git commit` block from repository root `/Users/weiyuan/jinrong`, where the listed `us-stock-quant/...` paths resolve.
- Keep the fixed 60-stock research universe for this phase; Nasdaq validates it but does not expand screening to all U.S. listings.
- Daily completed-session data alone may drive factors, ranking, portfolio targets, backtests, experiments, and signals.
- Realtime quotes may update monitoring, P&L, weight drift, and observation alerts only.
- Alpaca Basic is an IEX feed capped at 30 streaming symbols; never label it as full SIP coverage.
- Twelve Data is a paced REST fallback and close validator; budget no more than 8 symbol credits per minute and 800 per UTC day.
- Missing provider credentials must produce `unconfigured` or `partial` states, never a full-page failure.
- Never persist or emit plaintext API keys. `.env.example` contains variable names only.
- SEC requests require a declared `SEC_USER_AGENT`; do not send requests without it and stay below 10 requests per second.
- Preserve demo/live physical and logical isolation and atomic snapshot promotion.
- Do not store a complete realtime tick history. Persist only latest quotes and append-only alerts.
- Do not connect brokerage orders, automatic trading, push notifications, news sentiment, or commercial market-data distribution.
- Implement every behavior with red-green-refactor TDD and commit only the files listed for that task.

---

### Task 1: Domain contracts, provider errors, and secret-safe settings

**Files:**
- Create: `backend/src/us_stock_quant/domain/market_data.py`
- Create: `backend/src/us_stock_quant/infrastructure/provider_errors.py`
- Create: `backend/src/us_stock_quant/infrastructure/settings.py`
- Modify: `backend/src/us_stock_quant/application/ports.py`
- Modify: `backend/src/us_stock_quant/infrastructure/yahoo_provider.py`
- Modify: `backend/src/us_stock_quant/infrastructure/sp500_provider.py`
- Modify: `backend/pyproject.toml`
- Modify: `.gitignore`
- Create: `.env.example`
- Test: `backend/tests/domain/test_market_data.py`
- Test: `backend/tests/infrastructure/test_settings.py`
- Test: `backend/tests/infrastructure/test_provider_mapping.py`

**Interfaces:**
- Produces: `NormalizedQuote`, `QuoteLatency`, `MarketSession`, `MonitoringPlan`, `PriceCheck`, `ProviderHealth`, `select_monitoring_symbols()`, `classify_quote_latency()`, and `reconcile_close()`.
- Produces: `ProviderError(category: str, message: str, retryable: bool, status_code: int | None = None)`.
- Produces: `ProviderSettings.load(project_root: Path) -> ProviderSettings` and `ProviderSettings.configuration_status() -> dict[str, bool | str]`.
- Produces protocols consumed by later tasks: `DailyBarProvider`, `FundamentalProvider`, `MacroRateProvider`, `RealtimeQuoteProvider`, `QuoteFallbackProvider`, and `UniverseProvider`.

- [x] **Step 1: Write failing domain tests**

```python
from datetime import UTC, datetime, timedelta

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
    classify_quote_latency,
    reconcile_close,
    select_monitoring_symbols,
)


def test_monitoring_plan_prioritizes_weighted_positions_then_ranked_candidates() -> None:
    plan = select_monitoring_symbols(
        {"MSFT": 0.30, "AAPL": 0.50, "NVDA": 0.20},
        ["NVDA", "META", "AMZN"],
        stream_limit=4,
    )
    assert plan.streaming == ("AAPL", "MSFT", "NVDA", "META")
    assert plan.polling == ("AMZN",)


def test_quote_latency_is_realtime_only_inside_regular_session_and_fifteen_seconds() -> None:
    now = datetime(2026, 8, 7, 15, 0, tzinfo=UTC)
    quote = NormalizedQuote(
        ticker="AAPL", price=220.0, bid=219.9, ask=220.1, last_size=10,
        market_timestamp=now - timedelta(seconds=5), received_at=now,
        provider="alpaca", feed="iex", latency_state=QuoteLatency.REALTIME,
        market_session=MarketSession.REGULAR,
    )
    assert classify_quote_latency(quote, now) is QuoteLatency.REALTIME
    assert reconcile_close(100.0, 100.49).accepted is True
    assert reconcile_close(100.0, 100.60).accepted is False
```

- [x] **Step 2: Run domain tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_market_data.py -q`

Expected: collection fails because `us_stock_quant.domain.market_data` does not exist.

- [x] **Step 3: Implement immutable domain values and pure functions**

Implement exact public signatures:

```python
class QuoteLatency(StrEnum):
    REALTIME = "realtime"
    DELAYED = "delayed"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


class MarketSession(StrEnum):
    PRE = "pre"
    REGULAR = "regular"
    POST = "post"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class NormalizedQuote:
    ticker: str
    price: float
    bid: float | None
    ask: float | None
    last_size: float | None
    market_timestamp: datetime
    received_at: datetime
    provider: str
    feed: str
    latency_state: QuoteLatency
    market_session: MarketSession


@dataclass(frozen=True, slots=True)
class MonitoringPlan:
    streaming: tuple[str, ...]
    polling: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PriceCheck:
    primary: float
    secondary: float
    difference: float
    threshold: float
    accepted: bool


def select_monitoring_symbols(
    position_weights: Mapping[str, float], ranked: Sequence[str], *, stream_limit: int = 30
) -> MonitoringPlan:
    """Return the deterministic streaming and polling partitions described below."""


def classify_quote_latency(quote: NormalizedQuote, now: datetime) -> QuoteLatency:
    """Classify one quote using the exact age and session boundaries described below."""


def reconcile_close(primary: float, secondary: float) -> PriceCheck:
    threshold = max(abs(primary) * 0.005, 0.05)
    difference = abs(primary - secondary)
    return PriceCheck(primary, secondary, difference, threshold, difference <= threshold)
```

`select_monitoring_symbols()` must uppercase/deduplicate symbols, sort positions by descending weight then ticker, fill remaining streaming capacity from ranking order, and put all overflow in `polling`. `classify_quote_latency()` returns realtime only for regular-session quotes at most 15 seconds old, delayed through 15 minutes, stale afterward, and never treats `CLOSED` as a failure.

- [x] **Step 4: Write failing settings and provider-error tests**

```python
from pathlib import Path

from us_stock_quant.infrastructure.settings import ProviderSettings


def test_settings_report_configuration_without_exposing_secret_values(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "ALPACA_API_KEY=key-value\nALPACA_SECRET_KEY=secret-value\nSEC_USER_AGENT=Northstar test@example.com\n",
        encoding="utf-8",
    )
    settings = ProviderSettings.load(tmp_path)
    status = settings.configuration_status()
    assert status == {
        "usage_tier": "personal_research",
        "alpaca": True,
        "twelve_data": False,
        "sec": True,
    }
    assert "key-value" not in repr(settings)
    assert "secret-value" not in repr(settings)
```

- [x] **Step 5: Run settings tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_settings.py -q`

Expected: collection fails because `us_stock_quant.infrastructure.settings` does not exist.

- [x] **Step 6: Implement settings, common provider errors, and protocols**

Use `pydantic_settings.BaseSettings` with `SettingsConfigDict(env_file=None, extra="ignore")`. `load()` passes `_env_file=project_root / ".env"`. Secret fields use `SecretStr | None`, and `configuration_status()` returns booleans only. Add `websockets>=15,<18` as an explicit project dependency.

Move `ProviderError` from `yahoo_provider.py` into `provider_errors.py`, preserving calls that pass only `retryable`. Define categories `authentication`, `rate_limited`, `network`, `schema_changed`, `license`, and `unavailable`. Update Yahoo and S&P imports.

Define protocols with these signatures:

```python
class DailyBarProvider(Protocol):
    def prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        """Return normalized completed-session OHLCV rows."""

class FundamentalProvider(Protocol):
    def fundamentals(
        self, tickers: list[str], decision_time: datetime, latest_prices: Mapping[str, float]
    ) -> pd.DataFrame:
        """Return point-in-time fundamental rows available by decision_time."""

class MacroRateProvider(Protocol):
    def rates(self, year: int) -> pd.DataFrame:
        """Return normalized Treasury rate rows for one year."""

class RealtimeQuoteProvider(Protocol):
    async def stream(self, tickers: tuple[str, ...]) -> AsyncIterator[NormalizedQuote]:
        """Yield normalized quotes until cancellation or provider failure."""

class QuoteFallbackProvider(Protocol):
    def latest_quotes(self, tickers: list[str]) -> list[NormalizedQuote]:
        """Return the newest available fallback quote per requested ticker."""

    def latest_closes(self, tickers: list[str]) -> dict[str, float]:
        """Return the newest completed close per requested ticker."""
```

Add `.env`, `backend/.env`, and `frontend/.env` to `.gitignore`. `.env.example` contains only the four documented names plus comments.

- [x] **Step 7: Run focused and regression tests**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_market_data.py backend/tests/infrastructure/test_settings.py backend/tests/infrastructure/test_provider_mapping.py -q`

Expected: all tests pass.

- [x] **Step 8: Commit**

```bash
git add us-stock-quant/.env.example us-stock-quant/.gitignore us-stock-quant/backend/pyproject.toml us-stock-quant/backend/src/us_stock_quant/domain/market_data.py us-stock-quant/backend/src/us_stock_quant/application/ports.py us-stock-quant/backend/src/us_stock_quant/infrastructure/provider_errors.py us-stock-quant/backend/src/us_stock_quant/infrastructure/settings.py us-stock-quant/backend/src/us_stock_quant/infrastructure/yahoo_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/sp500_provider.py us-stock-quant/backend/tests/domain/test_market_data.py us-stock-quant/backend/tests/infrastructure/test_settings.py us-stock-quant/backend/tests/infrastructure/test_provider_mapping.py
git commit -m "feat: define multi-source market data contracts"
```

### Task 2: Nasdaq universe and U.S. Treasury adapters

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/nasdaq_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/treasury_provider.py`
- Test: `backend/tests/infrastructure/test_nasdaq_provider.py`
- Test: `backend/tests/infrastructure/test_treasury_provider.py`

**Interfaces:**
- Consumes: `ProviderError` and the existing 60-symbol list supplied by the coordinator.
- Produces: `NasdaqUniverseProvider.current() -> pd.DataFrame` with columns `ticker,name,exchange,test_issue,financial_status,active`.
- Produces: `TreasuryRateProvider.rates(year: int) -> pd.DataFrame` with columns `observation_date,term,value,provider,fetched_at`.

- [x] **Step 1: Write failing mapping tests with official response shapes**

```python
def test_nasdaq_mapping_combines_nasdaq_and_other_listings() -> None:
    nasdaq = "Symbol|Security Name|Market Category|Test Issue|Financial Status\nAAPL|Apple Inc.|Q|N|N\nFile Creation Time: 0807202603:00||||\n"
    other = "ACT Symbol|Security Name|Exchange|Test Issue\nIBM|IBM Common Stock|N|N\nFile Creation Time: 0807202603:00|||\n"
    frame = NasdaqUniverseProvider.map_files(nasdaq, other)
    assert frame.set_index("ticker").loc["AAPL", "active"]
    assert frame.set_index("ticker").loc["IBM", "exchange"] == "NYSE"


def test_treasury_mapping_extracts_bill_and_ten_year_rates() -> None:
    frame = TreasuryRateProvider.map_xml(TREASURY_XML)
    assert set(frame["term"]) >= {"3M", "10Y"}
    assert frame["value"].between(0, 25).all()
```

- [x] **Step 2: Run tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_nasdaq_provider.py backend/tests/infrastructure/test_treasury_provider.py -q`

Expected: collection fails because both providers are missing.

- [x] **Step 3: Implement Nasdaq adapter**

Use `httpx.Client(timeout=30, follow_redirects=True)` and these official HTTPS files:

```python
NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
```

Parse pipe-delimited content, discard `File Creation Time` rows, normalize dots to hyphens, map exchange codes (`N=NYSE`, `A=NYSE American`, `P=NYSE Arca`, `Z=Cboe BZX`, `V=IEX`), set `active=False` for test issues or non-normal financial status, and preserve file timestamps in `DataFrame.attrs["source_timestamps"]`.

- [x] **Step 4: Implement Treasury adapter**

Request both `daily_treasury_bill_rates` and `daily_treasury_yield_curve` for the requested year. Parse Atom XML namespaces with `xml.etree.ElementTree`; map 13-week or 3-month bill to `3M`, and `BC_10YEAR` to `10Y`. Keep every observation, UTC `fetched_at`, and official URL in `DataFrame.attrs`.

- [x] **Step 5: Verify mappings and provider error categories**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_nasdaq_provider.py backend/tests/infrastructure/test_treasury_provider.py -q`

Expected: all tests pass, including 429 -> `rate_limited`, timeout -> `network`, and missing columns -> `schema_changed`.

- [x] **Step 6: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/nasdaq_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/treasury_provider.py us-stock-quant/backend/tests/infrastructure/test_nasdaq_provider.py us-stock-quant/backend/tests/infrastructure/test_treasury_provider.py
git commit -m "feat: add official universe and treasury providers"
```

### Task 3: Point-in-time SEC fundamentals

**Files:**
- Create: `backend/src/us_stock_quant/domain/fundamentals.py`
- Create: `backend/src/us_stock_quant/infrastructure/sec_provider.py`
- Test: `backend/tests/domain/test_fundamentals.py`
- Test: `backend/tests/infrastructure/test_sec_provider.py`

**Interfaces:**
- Consumes: `FundamentalProvider`, `ProviderError`, decision time, and latest adjusted closes.
- Produces: `FinancialFact`, `CompanyFundamentals`, `quarterly_values()`, and `compute_company_fundamentals()`.
- Produces: `SecFundamentalProvider.fundamentals(tickers, decision_time, latest_prices) -> pd.DataFrame` using only facts filed by decision time.

- [x] **Step 1: Write failing point-in-time domain tests**

```python
def test_quarterly_resolver_derives_q4_and_excludes_late_filing() -> None:
    facts = [
        fact("NetIncomeLoss", 10, "2025-03-31", "2025-05-01", "CY2025Q1"),
        fact("NetIncomeLoss", 11, "2025-06-30", "2025-08-01", "CY2025Q2"),
        fact("NetIncomeLoss", 12, "2025-09-30", "2025-11-01", "CY2025Q3"),
        fact("NetIncomeLoss", 50, "2025-12-31", "2026-02-01", "CY2025"),
        fact("NetIncomeLoss", 99, "2026-03-31", "2026-05-10", "CY2026Q1"),
    ]
    values = quarterly_values(facts, decision_time=datetime(2026, 3, 1, tzinfo=UTC))
    assert values == [10, 11, 12, 17]


def test_company_fundamentals_leave_unsupported_debt_missing() -> None:
    result = compute_company_fundamentals(FACTS, decision_time=DECISION, price=200)
    assert result.return_on_equity is not None
    assert result.debt_to_equity is None
    assert result.available_at <= DECISION
```

- [x] **Step 2: Run domain tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_fundamentals.py -q`

Expected: collection fails because `domain.fundamentals` does not exist.

- [x] **Step 3: Implement SEC fact resolution**

Define immutable `FinancialFact` with ticker, CIK, taxonomy, tag, value, unit, start/end, fiscal year/period, form, filed time, accession, frame, and `available_at=filed_at`.

`quarterly_values()` must:

1. Ignore forms outside `10-Q`, `10-K`, `20-F`, and `40-F`.
2. Ignore facts filed after `decision_time`.
3. Prefer explicit quarter frames such as `CY2025Q1`.
4. Derive Q4 as annual value minus Q1, Q2, and Q3 for the same fiscal year.
5. Deduplicate amendments by keeping the latest filed fact available at decision time.
6. Return the latest four completed quarters or an empty list when four reliable quarters do not exist.

`compute_company_fundamentals()` maps revenue, net income, operating cash flow, capex, equity, debt, and shares outstanding. It calculates the seven approved metrics and returns `None` per unsupported metric rather than zero.

- [x] **Step 4: Write failing SEC adapter tests**

```python
def test_sec_provider_declares_user_agent_and_maps_companyfacts() -> None:
    transport = RecordingTransport([COMPANY_TICKERS_JSON, AAPL_COMPANYFACTS_JSON])
    provider = SecFundamentalProvider("Northstar research@example.com", transport=transport)
    frame = provider.fundamentals(["AAPL"], DECISION, {"AAPL": 200.0})
    assert transport.requests[0].headers["user-agent"] == "Northstar research@example.com"
    assert frame.loc[0, "ticker"] == "AAPL"
    assert frame.loc[0, "provider"] == "sec-edgar"
    assert frame.loc[0, "available_at"] <= DECISION


def test_sec_provider_refuses_to_request_without_declared_user_agent() -> None:
    with pytest.raises(ProviderError, match="SEC_USER_AGENT"):
        SecFundamentalProvider("")
```

- [x] **Step 5: Run SEC adapter tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_sec_provider.py -q`

Expected: collection fails because `sec_provider` does not exist.

- [x] **Step 6: Implement SEC adapter and request pacing**

Fetch ticker-to-CIK mapping once from `https://www.sec.gov/files/company_tickers.json`, then company facts from `https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json`. Use an injected transport and clock for tests. Enforce at least 120 ms between requests, gzip acceptance, a 30-second timeout, and no request when the user agent is blank.

Return one fundamentals row per requested ticker with columns:

```text
ticker, observed_at, available_at, return_on_equity, net_margin,
free_cash_flow_margin, debt_to_equity, earnings_yield,
free_cash_flow_yield, factor_coverage, provider
```

- [x] **Step 7: Run focused tests**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_fundamentals.py backend/tests/infrastructure/test_sec_provider.py -q`

Expected: all tests pass.

- [x] **Step 8: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/domain/fundamentals.py us-stock-quant/backend/src/us_stock_quant/infrastructure/sec_provider.py us-stock-quant/backend/tests/domain/test_fundamentals.py us-stock-quant/backend/tests/infrastructure/test_sec_provider.py
git commit -m "feat: add point-in-time SEC fundamentals"
```

### Task 4: Twelve Data close validation and fallback budget

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/twelve_data_provider.py`
- Test: `backend/tests/infrastructure/test_twelve_data_provider.py`

**Interfaces:**
- Consumes: `NormalizedQuote`, `QuoteFallbackProvider`, `ProviderError`, API key, injected transport, and clock.
- Produces: `CreditBudget.reserve(symbol_count: int, now: datetime) -> bool`.
- Produces: `TwelveDataProvider.latest_closes(tickers) -> dict[str, float]` and `latest_quotes(tickers) -> list[NormalizedQuote]`.

- [x] **Step 1: Write failing budget and mapping tests**

```python
def test_credit_budget_allows_eight_per_minute_and_eight_hundred_per_day() -> None:
    budget = CreditBudget(per_minute=8, per_day=800)
    assert budget.reserve(8, NOW)
    assert not budget.reserve(1, NOW)
    assert budget.reserve(1, NOW + timedelta(minutes=1))


def test_latest_quotes_preserve_twelve_data_source_and_market_time() -> None:
    provider = TwelveDataProvider(SecretStr("test-key"), transport=FIXED_TRANSPORT, clock=CLOCK)
    quotes = provider.latest_quotes(["AAPL", "MSFT"])
    assert [item.ticker for item in quotes] == ["AAPL", "MSFT"]
    assert all(item.provider == "twelve-data" for item in quotes)
    assert all(item.latency_state in {QuoteLatency.REALTIME, QuoteLatency.DELAYED} for item in quotes)
```

- [x] **Step 2: Run tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_twelve_data_provider.py -q`

Expected: collection fails because the provider does not exist.

- [x] **Step 3: Implement paced REST provider**

Use the official `/quote` endpoint with comma-separated symbols where supported, but charge one credit per symbol. Send the API key in the `Authorization: apikey ...` header. Split calls so no batch exceeds available minute credits. Normalize `close`, `previous_close`, `timestamp`, `is_market_open`, bid, and ask.

Map HTTP 401 to `authentication`, 403 to `license`, 429 to `rate_limited`, timeout/DNS to `network`, and unexpected JSON to `schema_changed`. Never include the request header or API key in exception text.

- [x] **Step 4: Verify focused tests**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_twelve_data_provider.py -q`

Expected: all tests pass, including daily reset at 00:00 UTC and no HTTP request when the local budget rejects a reservation.

- [x] **Step 5: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/twelve_data_provider.py us-stock-quant/backend/tests/infrastructure/test_twelve_data_provider.py
git commit -m "feat: add twelve data validation provider"
```

### Task 5: Multi-source daily snapshot coordinator

**Files:**
- Create: `backend/src/us_stock_quant/application/data_coordinator.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/cli.py`
- Test: `backend/tests/application/test_data_coordinator.py`
- Modify: `backend/tests/application/test_live_refresh.py`
- Modify: `backend/tests/api/test_async_runs.py`

**Interfaces:**
- Consumes all providers from Tasks 1-4 plus `SnapshotStore`, `Database`, `DemoProvider`, `TradingCalendar`, and the fixed 60-symbol seed.
- Produces: `DailySnapshotCoordinator.refresh(years: int = 10) -> SnapshotRef`.
- Keeps: `DataService.refresh_live(years=10)` as a compatibility delegate to the coordinator.
- Produces manifest metadata keys `providers`, `crosscheck_status`, `fundamental_coverage`, `macro_latest_date`, `universe_source_timestamp`, and `exclusions`.

- [x] **Step 1: Write failing coordinator tests**

```python
def test_coordinator_builds_auditable_multi_source_snapshot(tmp_path: Path) -> None:
    coordinator = make_coordinator(tmp_path, sec=FakeSec(), twelve=FakeTwelve(), treasury=FakeTreasury())
    snapshot = coordinator.refresh(years=2)
    manifest = load_manifest(tmp_path, snapshot.id)
    assert snapshot.state is DataState.FRESH
    assert manifest["metadata"]["providers"] == {
        "bars": "yahoo-finance-free",
        "fundamentals": "sec-edgar",
        "macro": "us-treasury",
        "universe": "nasdaq-trader",
        "close_check": "twelve-data",
    }
    assert manifest["metadata"]["crosscheck_status"] == "passed"


def test_missing_optional_credentials_create_partial_snapshot_without_using_yahoo_fundamentals(tmp_path: Path) -> None:
    coordinator = make_coordinator(tmp_path, sec=None, twelve=None, treasury=FakeTreasury())
    snapshot = coordinator.refresh(years=2)
    fundamentals = read_frame(tmp_path, snapshot.id, "fundamentals")
    assert snapshot.state is DataState.PARTIAL
    assert fundamentals["provider"].eq("unavailable").all()
    assert fundamentals.filter(like="yield").isna().all().all()
```

- [x] **Step 2: Run tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_data_coordinator.py -q`

Expected: collection fails because `DailySnapshotCoordinator` does not exist.

- [x] **Step 3: Implement coordinator orchestration**

Move network orchestration out of `DataService.refresh_live()` into `DailySnapshotCoordinator`. Preserve the current atomic stage/promote behavior. Exact sequence:

1. Load the fixed 60 seed symbols and intersect with active Nasdaq listings.
2. Download Yahoo daily bars and exclude symbols below 252 sessions.
3. Determine latest completed session and latest adjusted closes.
4. Request SEC fundamentals only when configured; otherwise generate one NaN row per usable ticker with provider `unavailable`.
5. Request Treasury rates and construct `3M` and `10Y` market series; keep Yahoo SPY, QQQ, and VIX.
6. Pace Twelve Data validation in groups of eight; stop after 12 minutes or local budget exhaustion.
7. Add `pending_review` exclusions for close checks outside `max(0.5%, $0.05)`.
8. Mark snapshot `PARTIAL` for missing optional providers, fundamental coverage below 80%, or isolated symbols; use `BLOCKED` only for existing freshness rules.
9. Hash all frames and metadata, stage, validate, promote, then activate the snapshot in SQLite.

Do not call Yahoo `.info` or `YahooProvider.fundamentals()` in the new live path.

- [x] **Step 4: Preserve idempotency and compatibility**

`DataService.refresh_live()` delegates to `self.live_coordinator.refresh()`. Existing injected `yahoo_provider` tests must be updated to construct a coordinator with fakes. Repeating the same sources and session returns the existing snapshot ID and does not duplicate screenings.

- [x] **Step 5: Verify coordinator, API refresh, and live screening**

Run: `backend/.venv/bin/pytest backend/tests/application/test_data_coordinator.py backend/tests/application/test_live_refresh.py backend/tests/api/test_async_runs.py -q`

Expected: all tests pass; live refresh creates a screening from the promoted snapshot and a failed staged refresh leaves the previous active snapshot unchanged.

- [x] **Step 6: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/data_coordinator.py us-stock-quant/backend/src/us_stock_quant/application/services.py us-stock-quant/backend/src/us_stock_quant/application/container.py us-stock-quant/backend/src/us_stock_quant/cli.py us-stock-quant/backend/tests/application/test_data_coordinator.py us-stock-quant/backend/tests/application/test_live_refresh.py us-stock-quant/backend/tests/api/test_async_runs.py
git commit -m "feat: coordinate auditable daily data sources"
```

### Task 6: Latest quote and append-only alert persistence

**Files:**
- Create: `backend/alembic/versions/20260807_0002_market_monitoring.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Modify: `backend/src/us_stock_quant/infrastructure/repositories.py`
- Test: `backend/tests/infrastructure/test_quote_repositories.py`
- Modify: `backend/tests/infrastructure/test_immutability.py`

**Interfaces:**
- Consumes: `NormalizedQuote`.
- Produces: `LatestQuoteRepository.upsert(quote)`, `get(ticker)`, and `list(tickers=None)`.
- Produces: `MarketAlertRecord` and `MarketAlertRepository.add(record)`, `list(active_only=False)`, and `resolve(alert_id, resolved_at)`.

- [x] **Step 1: Write failing repository and immutability tests**

```python
def test_latest_quote_upsert_replaces_only_when_market_time_is_newer(database: Database) -> None:
    repo = LatestQuoteRepository(database)
    repo.upsert(quote("AAPL", 200, MARKET_TIME))
    repo.upsert(quote("AAPL", 199, MARKET_TIME - timedelta(seconds=1)))
    assert repo.get("AAPL").price == 200


def test_market_alert_payload_is_append_only_but_may_be_resolved(database: Database) -> None:
    repo = MarketAlertRepository(database)
    repo.add(ALERT)
    repo.resolve(ALERT.id, RESOLVED_AT)
    with pytest.raises(IntegrityError):
        database.session_factory().execute(text("UPDATE market_alerts SET message='changed'"))
```

- [x] **Step 2: Run tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_quote_repositories.py backend/tests/infrastructure/test_immutability.py -q`

Expected: tests fail because tables and repositories are missing.

- [x] **Step 3: Add ORM models and migration**

`latest_quotes` has primary key ticker and every normalized quote field. It is mutable cache state.

`market_alerts` has ID, ticker, kind, severity, message, threshold JSON, quote JSON, provider, market timestamp, created timestamp, and nullable resolved timestamp. Add triggers that reject UPDATE/DELETE of semantic fields while allowing only `resolved_at` to change. The Alembic migration must create tables, indexes, and triggers and provide a complete downgrade.

- [x] **Step 4: Implement repositories**

Use SQLite `INSERT ... ON CONFLICT DO UPDATE` with a `WHERE excluded.market_timestamp > latest_quotes.market_timestamp` condition. Alert resolution updates only `resolved_at`; payload and thresholds remain immutable.

- [x] **Step 5: Verify fresh database and upgrade path**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_quote_repositories.py backend/tests/infrastructure/test_immutability.py backend/tests/infrastructure/test_database.py -q`

Run: `backend/.venv/bin/python -m us_stock_quant.cli --runtime /private/tmp/northstar-multisource-plan db-upgrade`

Expected: tests pass and Alembic reaches revision `20260807_0002` on a new database.

- [x] **Step 6: Commit**

```bash
git add us-stock-quant/backend/alembic/versions/20260807_0002_market_monitoring.py us-stock-quant/backend/src/us_stock_quant/infrastructure/orm.py us-stock-quant/backend/src/us_stock_quant/infrastructure/database.py us-stock-quant/backend/src/us_stock_quant/infrastructure/repositories.py us-stock-quant/backend/tests/infrastructure/test_quote_repositories.py us-stock-quant/backend/tests/infrastructure/test_immutability.py
git commit -m "feat: persist latest quotes and market alerts"
```

### Task 7: Alpaca stream, QuoteHub, fallback, and observation alerts

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/alpaca_provider.py`
- Create: `backend/src/us_stock_quant/application/quote_hub.py`
- Create: `backend/src/us_stock_quant/application/alerts.py`
- Test: `backend/tests/infrastructure/test_alpaca_provider.py`
- Test: `backend/tests/application/test_quote_hub.py`
- Test: `backend/tests/application/test_alerts.py`

**Interfaces:**
- Consumes: `RealtimeQuoteProvider`, `TwelveDataProvider`, quote and alert repositories, settings, clock, portfolio weights, and ranked tickers.
- Produces: `AlpacaQuoteProvider.stream(tickers) -> AsyncIterator[NormalizedQuote]`.
- Produces: `QuoteHub.start()`, `stop()`, `set_monitoring_plan(plan)`, `latest(tickers=None)`, and `subscribe() -> AsyncIterator[dict]`.
- Produces: `RiskAlertService.evaluate(quote, previous_close, daily_volatility, target_weight, live_weight) -> list[MarketAlertRecord]`.

- [x] **Step 1: Write failing Alpaca authentication and mapping tests**

```python
@pytest.mark.asyncio
async def test_alpaca_stream_authenticates_subscribes_and_maps_iex_trade() -> None:
    socket = FakeSocket(
        incoming=[
            [{"T": "success", "msg": "connected"}],
            [{"T": "success", "msg": "authenticated"}],
            [{"T": "t", "S": "AAPL", "p": 220.5, "s": 10, "t": "2026-08-07T14:30:01Z"}],
        ]
    )
    provider = AlpacaQuoteProvider(SecretStr("key"), SecretStr("secret"), socket_factory=lambda _: socket)
    quote = await anext(provider.stream(("AAPL",)))
    assert socket.sent[0] == {"action": "auth", "key": "key", "secret": "secret"}
    assert socket.sent[1] == {"action": "subscribe", "trades": ["AAPL"], "quotes": ["AAPL"]}
    assert quote.provider == "alpaca" and quote.feed == "iex"
```

- [x] **Step 2: Run Alpaca tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_alpaca_provider.py -q`

Expected: collection fails because `alpaca_provider` does not exist.

- [x] **Step 3: Implement Alpaca provider**

Connect to `wss://stream.data.alpaca.markets/v2/iex` with the `websockets` async client. Authenticate before subscribing. Map trade and quote messages into one `NormalizedQuote` per update; keep the last bid/ask per ticker and attach them to later trades. Convert all timestamps to UTC. Reject more than 30 unique symbols before connecting. Map authentication failures to nonretryable `authentication`, subscription-limit errors to `license`, and disconnects/timeouts to retryable `network`.

The provider exposes only secret-safe status; `repr(provider)` must not contain either credential.

- [x] **Step 4: Write failing QuoteHub and alert tests**

```python
@pytest.mark.asyncio
async def test_quote_hub_reconnects_once_and_falls_back_for_stale_symbol() -> None:
    primary = DisconnectingPrimary([quote("AAPL", 200, NOW - timedelta(seconds=20))])
    fallback = FakeFallback([quote("AAPL", 201, NOW, provider="twelve-data")])
    hub = QuoteHub(primary, fallback, QUOTE_REPO, ALERT_SERVICE, clock=lambda: NOW)
    hub.set_monitoring_plan(MonitoringPlan(("AAPL",), ()))
    await hub.run_cycle()
    assert hub.latest()[0].price == 201
    assert hub.latest()[0].provider == "twelve-data"
    assert primary.connection_attempts == 1


def test_alerts_use_named_thresholds_and_ignore_non_regular_sessions() -> None:
    service = RiskAlertService()
    alerts = service.evaluate(
        quote("AAPL", 94, NOW, session=MarketSession.REGULAR),
        previous_close=100, daily_volatility=0.02, target_weight=0.10, live_weight=0.13,
    )
    assert {item.kind for item in alerts} == {"daily_drop", "volatility_deviation", "weight_drift"}
    assert service.evaluate(
        quote("AAPL", 94, NOW, session=MarketSession.POST),
        previous_close=100, daily_volatility=0.02, target_weight=0.10, live_weight=0.13,
    ) == []
```

- [x] **Step 5: Run QuoteHub and alert tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_quote_hub.py backend/tests/application/test_alerts.py -q`

Expected: collection fails because QuoteHub and RiskAlertService do not exist.

- [x] **Step 6: Implement QuoteHub and alert service**

QuoteHub owns exactly one primary stream task. `set_monitoring_plan()` restarts the subscription only when the symbol tuple changes. A subscriber receives an initial snapshot event and later quote/status/alert events through a bounded `asyncio.Queue`; when full, discard the oldest quote update but never discard status or alert events.

Reconnect delays are 1, 2, 4, 8, 16, and at most 30 seconds. Stale regular-session symbols are grouped for Twelve Data without exceeding its local budget. Every accepted quote is upserted in `latest_quotes` before broadcast.

Risk alert defaults are named constants:

```python
DAILY_DROP = -0.03
VOLATILITY_MULTIPLE = 2.0
WEIGHT_DRIFT = 0.02
```

Deduplicate active alerts by `(ticker, kind, threshold config)` and resolve them when the condition clears. Alerts are observation-only and contain no buy/sell action.

- [x] **Step 7: Verify focused async behavior**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_alpaca_provider.py backend/tests/application/test_quote_hub.py backend/tests/application/test_alerts.py -q`

Expected: all tests pass without open task warnings.

- [x] **Step 8: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/alpaca_provider.py us-stock-quant/backend/src/us_stock_quant/application/quote_hub.py us-stock-quant/backend/src/us_stock_quant/application/alerts.py us-stock-quant/backend/tests/infrastructure/test_alpaca_provider.py us-stock-quant/backend/tests/application/test_quote_hub.py us-stock-quant/backend/tests/application/test_alerts.py
git commit -m "feat: stream monitored quotes with safe fallback"
```

### Task 8: Provider health, quote, alert, and WebSocket APIs

**Files:**
- Create: `backend/src/us_stock_quant/application/provider_health.py`
- Create: `backend/src/us_stock_quant/application/monitoring.py`
- Create: `backend/src/us_stock_quant/api/routes/providers.py`
- Create: `backend/src/us_stock_quant/api/routes/quotes.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/app.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Test: `backend/tests/application/test_monitoring.py`
- Test: `backend/tests/api/test_market_monitoring_endpoints.py`
- Modify: `backend/tests/api/test_endpoints.py`

**Interfaces:**
- Consumes: settings, provider adapters, latest screening, default portfolio, QuoteHub, repositories, and app lifespan.
- Produces REST routes `GET /api/v1/providers/status`, `GET /api/v1/quotes`, `GET /api/v1/alerts`.
- Produces WebSocket route `/api/v1/quotes/stream`.
- Extends portfolio analysis with `positions: [{ticker, shares, cost_basis, reference_price}]`.

- [x] **Step 1: Write failing monitoring-universe service test**

```python
def test_monitoring_service_uses_default_portfolio_then_top_twenty() -> None:
    plan = MonitoringUniverseService(PORTFOLIOS, SCREENINGS).current_plan()
    assert plan.streaming[:2] == ("AAPL", "MSFT")
    assert len(plan.streaming) <= 30
    assert len(set(plan.streaming + plan.polling)) == len(plan.streaming + plan.polling)
```

- [x] **Step 2: Run service test and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_monitoring.py -q`

Expected: collection fails because `MonitoringUniverseService` does not exist.

- [x] **Step 3: Implement provider health and monitoring services**

`ProviderHealthService.status()` returns this stable shape for each provider:

```python
{
    "provider": "alpaca",
    "role": "realtime_quotes",
    "configured": True,
    "state": "healthy",  # healthy, degraded, unavailable, unconfigured
    "last_success_at": "2026-08-07T14:30:00Z",
    "message": "IEX realtime feed",
    "usage": {"streaming_symbols": 18, "streaming_limit": 30},
}
```

Never expose credentials, request headers, or exception reprs. `MonitoringUniverseService` reads positions and latest live screening, calls the Task 1 pure selection function, and updates QuoteHub only when the plan changes.

- [x] **Step 4: Write failing REST and WebSocket tests**

```python
def test_provider_status_and_quotes_never_expose_credentials(client: TestClient) -> None:
    response = client.get("/api/v1/providers/status")
    assert response.status_code == 200
    text = response.text
    assert "test-secret" not in text and "test-key" not in text
    assert {item["provider"] for item in response.json()["providers"]} >= {
        "nasdaq-trader", "yahoo-finance", "sec-edgar", "us-treasury", "alpaca", "twelve-data"
    }


def test_quote_websocket_sends_snapshot_then_updates(client: TestClient) -> None:
    with client.websocket_connect("/api/v1/quotes/stream") as socket:
        assert socket.receive_json()["type"] == "snapshot"
        APP_CONTAINER.quote_hub.publish_for_test(AAPL_QUOTE)
        event = socket.receive_json()
        assert event["type"] == "quote" and event["quote"]["ticker"] == "AAPL"
```

- [x] **Step 5: Run API tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/api/test_market_monitoring_endpoints.py -q`

Expected: routes return 404 or WebSocket cannot connect.

- [x] **Step 6: Implement API routes and application lifespan**

REST contracts:

```text
GET /api/v1/providers/status -> {usage_tier, providers, generated_at}
GET /api/v1/quotes?symbols=AAPL,MSFT -> {quotes, generated_at}
GET /api/v1/alerts?active_only=true -> {alerts}
```

WebSocket emits `snapshot`, `quote`, `provider_status`, `alert`, and heartbeat events. The app lifespan starts QuoteHub only when Alpaca credentials are configured, always stops and awaits it on shutdown, and leaves daily research available when realtime is unconfigured.

Container construction must inject provider settings and fakes cleanly in tests. Add all four routes to the OpenAPI required-route assertion; WebSocket is asserted separately because it is not an HTTP path operation.

- [x] **Step 7: Add position details to portfolio analysis**

Extend the existing analysis payload with normalized stored positions and the daily reference price. The service must not calculate live P&L; the frontend combines these immutable inputs with the latest quote. Add an API assertion that shares and cost basis round-trip unchanged.

- [x] **Step 8: Verify API and service tests**

Run: `backend/.venv/bin/pytest backend/tests/application/test_monitoring.py backend/tests/api/test_market_monitoring_endpoints.py backend/tests/api/test_endpoints.py -q`

Expected: all tests pass and app shutdown leaves no pending QuoteHub task.

- [x] **Step 9: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/provider_health.py us-stock-quant/backend/src/us_stock_quant/application/monitoring.py us-stock-quant/backend/src/us_stock_quant/api/routes/providers.py us-stock-quant/backend/src/us_stock_quant/api/routes/quotes.py us-stock-quant/backend/src/us_stock_quant/api/routes/__init__.py us-stock-quant/backend/src/us_stock_quant/api/app.py us-stock-quant/backend/src/us_stock_quant/api/schemas.py us-stock-quant/backend/src/us_stock_quant/application/container.py us-stock-quant/backend/src/us_stock_quant/application/services.py us-stock-quant/backend/tests/application/test_monitoring.py us-stock-quant/backend/tests/api/test_market_monitoring_endpoints.py us-stock-quant/backend/tests/api/test_endpoints.py
git commit -m "feat: expose provider and realtime monitoring APIs"
```

### Task 9: Frontend provider and quote data layer

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Create: `frontend/src/api/quoteStream.ts`
- Create: `frontend/src/api/quoteStream.test.ts`
- Create: `frontend/src/api/useQuotes.ts`
- Test: `frontend/src/api/useQuotes.test.tsx`

**Interfaces:**
- Consumes REST and WebSocket contracts from Task 8.
- Produces TypeScript types `ProviderHealth`, `RealtimeQuote`, `MarketAlert`, `QuoteEvent`, and `PositionDetail`.
- Produces `QuoteStream.connect()`, `close()`, and `subscribe(listener)`.
- Produces `useQuotes(symbols) -> {quotes, connectionState, alerts, retry}`.

- [x] **Step 1: Write failing client-contract tests**

```typescript
it("maps provider status and quote payloads without accepting secret-like fields", async () => {
  const api = clientWithResponses(PROVIDER_STATUS, QUOTES);
  expect((await api.providerStatus()).providers[0].configured).toBe(true);
  expect((await api.quotes(["AAPL"])).quotes[0].provider).toBe("alpaca");
});

it("reconnects the quote stream and preserves the latest quote", async () => {
  const sockets = new FakeSocketFactory();
  const stream = new QuoteStream("/api/v1/quotes/stream", sockets.create);
  const events: QuoteEvent[] = [];
  stream.subscribe((event) => events.push(event));
  stream.connect();
  sockets.latest.message({ type: "quote", quote: AAPL_QUOTE });
  sockets.latest.closeUnexpectedly();
  await vi.advanceTimersByTimeAsync(1000);
  expect(sockets.instances).toHaveLength(2);
  expect(events.at(-1)?.type).toBe("quote");
});
```

- [x] **Step 2: Run frontend data tests and verify RED**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/api/quoteStream.test.ts src/api/useQuotes.test.tsx`

Expected: TypeScript/Vitest fails because the new contracts and classes do not exist.

- [x] **Step 3: Implement REST contracts and explicit decoders**

Add client methods:

```typescript
providerStatus(signal?: AbortSignal): Promise<ProviderStatusResponse>
quotes(symbols: string[], signal?: AbortSignal): Promise<QuotesResponse>
alerts(activeOnly?: boolean, signal?: AbortSignal): Promise<{ alerts: MarketAlert[] }>
```

Validate required arrays and strings before casting. Ignore unknown fields, and never retain a field whose key contains `key`, `secret`, or `token` in provider status objects.

- [x] **Step 4: Implement QuoteStream and hook**

QuoteStream uses the page origin to create `ws://` or `wss://` URL, injects a socket factory for tests, sends no credentials, reconnects at 1, 2, 4, 8, 16, then 30 seconds, and stops reconnecting after explicit `close()`.

`useQuotes()` loads the REST snapshot first, then overlays WebSocket updates by ticker. It returns `unconfigured` when provider health says Alpaca is missing, and removes all listeners on unmount.

- [x] **Step 5: Run tests and typecheck**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/api/quoteStream.test.ts src/api/useQuotes.test.tsx`

Run: `cd frontend && npm run typecheck`

Expected: all focused tests pass and TypeScript reports no errors.

- [x] **Step 6: Commit**

```bash
git add us-stock-quant/frontend/src/api/contracts.ts us-stock-quant/frontend/src/api/client.ts us-stock-quant/frontend/src/api/client.test.ts us-stock-quant/frontend/src/api/quoteStream.ts us-stock-quant/frontend/src/api/quoteStream.test.ts us-stock-quant/frontend/src/api/useQuotes.ts us-stock-quant/frontend/src/api/useQuotes.test.tsx
git commit -m "feat: add realtime quote client state"
```

### Task 10: Apple-style monitoring UI across decision pages

**Files:**
- Create: `frontend/src/components/ProviderHealthPanel.tsx`
- Create: `frontend/src/components/ProviderHealthPanel.test.tsx`
- Create: `frontend/src/components/LiveQuote.tsx`
- Create: `frontend/src/components/LiveQuote.test.tsx`
- Create: `frontend/src/features/today/RealtimeMonitor.tsx`
- Create: `frontend/src/features/today/RealtimeMonitor.test.tsx`
- Modify: `frontend/src/app/App.tsx`
- Modify: `frontend/src/app/App.test.tsx`
- Modify: `frontend/src/components/DataStatusBanner.tsx`
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`
- Modify: `frontend/src/features/screening/ScreeningPage.tsx`
- Modify: `frontend/src/features/screening/ScreeningPage.test.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.test.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.test.tsx`
- Modify: `frontend/src/styles/global.css`
- Modify: `frontend/src/styles/market.css`
- Modify: `frontend/src/styles/research.css`

**Interfaces:**
- Consumes: provider health, quotes, alerts, position details, daily screening, and existing Apple-style tokens.
- Produces: compact monitoring section, provider-health sheet, reusable live quote display, and realtime portfolio calculations.

- [x] **Step 1: Write failing component tests for state language and accessibility**

```typescript
it.each([
  ["realtime", "实时"],
  ["delayed", "延迟"],
  ["stale", "已过期"],
  ["unavailable", "不可用"],
])("shows %s state as text as well as color", (state, label) => {
  render(<LiveQuote quote={{ ...AAPL_QUOTE, latency_state: state }} />);
  expect(screen.getByText(label)).toBeInTheDocument();
});

it("does not render credential values in provider health", () => {
  render(<ProviderHealthPanel open providers={PROVIDERS} onClose={() => undefined} />);
  expect(screen.getByText("Alpaca IEX")).toBeInTheDocument();
  expect(document.body.textContent).not.toMatch(/secret|api-key-value/i);
});
```

- [x] **Step 2: Run component tests and verify RED**

Run: `cd frontend && npm test -- --run src/components/ProviderHealthPanel.test.tsx src/components/LiveQuote.test.tsx src/features/today/RealtimeMonitor.test.tsx`

Expected: tests fail because the components are missing.

- [x] **Step 3: Implement provider-health sheet and LiveQuote**

The header data-state control gains a separate button that opens an accessible dialog/sheet. The sheet shows source role, configured state, latest success, feed boundary, quota usage, and error summary. Missing keys link to official registration pages and local configuration documentation; no secret input exists.

`LiveQuote` always renders price, signed change, source, market time, and textual state. Use `aria-live="polite"`; transition opacity/transform only, with no flashing background.

- [x] **Step 4: Implement Today realtime monitor in approved hierarchy**

Load daily status, overview, screening, provider health, quotes, and alerts. Preserve order:

```text
数据状态 -> 市场环境 -> 今日动作 -> 优先候选 -> 实时监控 -> 组合风险 -> 最近研究
```

The monitor shows at most five priority rows by default and an expand button. Unconfigured state shows one compact setup card. Realtime events may update only quote/alert elements; screening scores and ranks remain the daily payload.

- [x] **Step 5: Add observation-only quotes to screening and stock pages**

Screening adds a “盘中观察” column without changing default rank order. Stock detail adds `LiveQuote` beside the daily close and keeps the K-line daily-only. Both pages label the ranking session as `排名截至 {session} 收盘`.

- [x] **Step 6: Add realtime portfolio valuation**

Use stored shares and cost basis plus latest quote to derive current market value, daily/reference P&L, and live weights in a pure frontend helper. Show weight drift and concentration change, but keep existing target actions unchanged. Missing or stale quotes fall back to daily reference price with an explicit label.

- [x] **Step 7: Run all affected frontend tests**

Run: `cd frontend && npm test -- --run src/app/App.test.tsx src/components/ProviderHealthPanel.test.tsx src/components/LiveQuote.test.tsx src/features/today/RealtimeMonitor.test.tsx src/features/today/TodayPage.test.tsx src/features/screening/ScreeningPage.test.tsx src/features/stocks/StockDetailPage.test.tsx src/features/portfolio/PortfolioPage.test.tsx`

Run: `cd frontend && npm run typecheck`

Expected: all tests pass; Today ordering assertion includes realtime monitor between candidates and portfolio risk.

- [x] **Step 8: Commit**

```bash
git add us-stock-quant/frontend/src/components/ProviderHealthPanel.tsx us-stock-quant/frontend/src/components/ProviderHealthPanel.test.tsx us-stock-quant/frontend/src/components/LiveQuote.tsx us-stock-quant/frontend/src/components/LiveQuote.test.tsx us-stock-quant/frontend/src/features/today/RealtimeMonitor.tsx us-stock-quant/frontend/src/features/today/RealtimeMonitor.test.tsx us-stock-quant/frontend/src/app/App.tsx us-stock-quant/frontend/src/app/App.test.tsx us-stock-quant/frontend/src/components/DataStatusBanner.tsx us-stock-quant/frontend/src/features/today/TodayPage.tsx us-stock-quant/frontend/src/features/today/TodayPage.test.tsx us-stock-quant/frontend/src/features/screening/ScreeningPage.tsx us-stock-quant/frontend/src/features/screening/ScreeningPage.test.tsx us-stock-quant/frontend/src/features/stocks/StockDetailPage.tsx us-stock-quant/frontend/src/features/stocks/StockDetailPage.test.tsx us-stock-quant/frontend/src/features/portfolio/PortfolioPage.tsx us-stock-quant/frontend/src/features/portfolio/PortfolioPage.test.tsx us-stock-quant/frontend/src/styles/global.css us-stock-quant/frontend/src/styles/market.css us-stock-quant/frontend/src/styles/research.css
git commit -m "feat: add realtime monitoring workspace"
```

### Task 11: Operations, security verification, and end-to-end workflows

**Files:**
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/data-methodology.md`
- Modify: `docs/operations.md`
- Modify: `scripts/smoke.sh`
- Create: `scripts/verify-no-secret.mjs`
- Create: `scripts/verify-no-secret.test.mjs`
- Create: `backend/src/us_stock_quant/infrastructure/e2e_quote_provider.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Test: `backend/tests/integration/test_e2e_quote_provider.py`
- Test: `backend/tests/integration/test_official_provider_smoke.py`
- Modify: `frontend/e2e/demo-workflow.spec.ts`
- Create: `frontend/e2e/realtime-monitoring.spec.ts`
- Modify: `frontend/playwright.config.ts`

**Interfaces:**
- Consumes all completed backend/frontend behavior.
- Produces exact local configuration and operational recovery instructions.
- Produces deterministic E2E coverage using a fake provider mode, plus an opt-in real-provider smoke command.

- [x] **Step 1: Write failing security scanner fixture test**

Create `scripts/verify-no-secret.test.mjs` with Node's built-in test runner. The test creates and removes its own fixture under `/private/tmp`, asserts that a file containing a known fake Alpaca secret fails, and asserts `.env.example` passes. The scanner checks tracked files, frontend `dist`, runtime logs, and SQLite text values for configured secret values and common key prefixes; it prints paths only, never matching secret text.

Run: `node --test scripts/verify-no-secret.test.mjs`

Expected: test fails because `scripts/verify-no-secret.mjs` does not exist.

- [x] **Step 2: Implement and verify the scanner**

Implement the scanner and run:

```bash
node --test scripts/verify-no-secret.test.mjs
node scripts/verify-no-secret.mjs
```

Expected: the scanner tests pass and the repository scan prints `No provider secrets found.`

- [x] **Step 3: Add deterministic realtime E2E mode**

Add `E2EQuoteProvider`, selected in the application container only when `NORTHSTAR_E2E_QUOTES=1`. Its integration test proves the default container never selects it and that explicit E2E mode emits a fixed AAPL/MSFT sequence through the real QuoteHub/API. Playwright asserts:

- provider health opens from the header;
- Today displays realtime monitor after candidates;
- a quote update changes display price without changing rank/score text;
- stock detail shows daily close and realtime quote separately;
- portfolio live value updates while actions remain unchanged;
- disconnect changes state to delayed/stale rather than removing content;
- iPhone 390x844 has no horizontal page overflow.

Add an opt-in `test_official_provider_smoke.py` marked `integration`. It skips unless `NORTHSTAR_LIVE_SMOKE=1` and all required configuration booleans are true; when enabled it checks one approved Alpaca quote, one Twelve Data close, one SEC company fact, and one Treasury rate without printing credentials.

- [x] **Step 4: Update docs with exact registration and configuration**

Document official Alpaca and Twelve Data signup links, `.env` copy instructions, SEC User-Agent format, personal-use boundaries, free feed coverage, rate limits, source responsibilities, fallback behavior, and the fact that private-fund/commercial use requires licensed data.

Add commands:

```bash
cp .env.example .env
make db-upgrade
make live
make api
make web
```

Document provider health endpoint, how to disable realtime by removing keys, and how to recover from rate limits without deleting the previous valid snapshot.

- [x] **Step 5: Run smoke and E2E**

Run: `./scripts/smoke.sh`

Run: `cd frontend && npm run e2e`

Expected: demo/live fixture smoke succeeds; desktop and iPhone workflows pass.

- [x] **Step 6: Commit**

```bash
git add us-stock-quant/README.md us-stock-quant/docs/architecture.md us-stock-quant/docs/data-methodology.md us-stock-quant/docs/operations.md us-stock-quant/scripts/smoke.sh us-stock-quant/scripts/verify-no-secret.mjs us-stock-quant/scripts/verify-no-secret.test.mjs us-stock-quant/backend/src/us_stock_quant/infrastructure/e2e_quote_provider.py us-stock-quant/backend/src/us_stock_quant/application/container.py us-stock-quant/backend/tests/integration/test_e2e_quote_provider.py us-stock-quant/backend/tests/integration/test_official_provider_smoke.py us-stock-quant/frontend/e2e/demo-workflow.spec.ts us-stock-quant/frontend/e2e/realtime-monitoring.spec.ts us-stock-quant/frontend/playwright.config.ts
git commit -m "docs: operationalize multi-source monitoring"
```

### Task 12: Full quality gate and delivery evidence

**Files:**
- No production files are planned in this task. If a quality-gate command fails, return to the task that owns the failing file, apply the smallest TDD fix there, and amend that task's verification evidence rather than bundling unrelated cleanup here.
- Modify: `docs/superpowers/plans/2026-08-07-multi-source-realtime-data.md` to mark every completed checkbox.

**Interfaces:**
- Consumes the entire implementation.
- Produces a clean branch with evidence for daily data, realtime fallback, UI, security, and documentation.

- [x] **Step 1: Install locked dependencies and upgrade a fresh database**

Run: `make install`

Run: `backend/.venv/bin/python -m us_stock_quant.cli --runtime /private/tmp/northstar-multisource-final db-upgrade`

Expected: dependency install succeeds with no npm vulnerabilities and database reaches `20260807_0002`.

- [x] **Step 2: Run backend full suite and lint**

Run: `backend/.venv/bin/pytest backend/tests -q`

Run: `backend/.venv/bin/ruff check backend/src backend/tests`

Expected: zero failures and zero Ruff errors.

- [x] **Step 3: Run frontend full suite, typecheck, and production build**

Run: `cd frontend && npm test -- --run`

Run: `cd frontend && npm run typecheck`

Run: `cd frontend && npm run build`

Expected: zero test failures, zero TypeScript errors, and a successful Vite production build.

- [x] **Step 4: Run security scan, smoke, and Playwright**

Run: `node scripts/verify-no-secret.mjs`

Run: `./scripts/smoke.sh`

Run: `cd frontend && npm run e2e`

Expected: no secret findings and all desktop/iPhone browser tests pass.

- [x] **Step 5: Run opt-in official-provider smoke only when credentials are configured**

Check only configuration booleans with:

```bash
backend/.venv/bin/python -c 'from pathlib import Path; from us_stock_quant.infrastructure.settings import ProviderSettings; print(ProviderSettings.load(Path.cwd()).configuration_status())'
```

If Alpaca, Twelve Data, and SEC are configured, run:

```bash
NORTHSTAR_LIVE_SMOKE=1 backend/.venv/bin/pytest backend/tests/integration/test_official_provider_smoke.py -q
```

Expected: provider status is healthy, one approved quote is received, one Twelve Data close validates, one SEC company fact maps, and one Treasury rate maps. If credentials are absent, report this check as not run rather than passed.

- [x] **Step 6: Verify scope and repository hygiene**

Run: `git diff --check`

Run: `git status --short`

Run: `git diff --name-only b1f5a1b..HEAD`

Expected: no whitespace errors, no secret/config/runtime artifacts, and only the planned `us-stock-quant` files changed. Existing A-share changes in the main worktree are outside the isolated execution worktree and must not appear.

- [x] **Step 7: Mark the plan complete and commit delivery evidence**

Change every completed `- [ ]` in this plan to `- [x]`, then run:

```bash
git add us-stock-quant/docs/superpowers/plans/2026-08-07-multi-source-realtime-data.md
git commit -m "docs: mark multi-source plan complete"
```

- [x] **Step 8: Prepare final report**

Report exact provider roles, live snapshot status, test counts, build result, E2E counts, security result, commit range, and whether official-key smoke ran. State clearly that free realtime coverage is not full SIP and remains personal-research only.
