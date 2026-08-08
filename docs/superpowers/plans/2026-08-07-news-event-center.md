# News and Event Center Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a source-traceable News and Event Center that covers Northstar's latest successful screening universe, clusters nine free-first sources into deterministic events, selectively enriches important events with AI, and presents them in a desktop event-first page plus an iPhone-safe More flow without changing quant scores or signals.

**Architecture:** Keep vendor responses inside independent provider adapters and persist only normalized metadata, short excerpts, links, immutable event versions, and audited run state. A `NewsRunCoordinator` snapshots the effective universe, ingests each provider under cursor and quota controls, resolves tickers, clusters source items, calculates deterministic importance, and optionally appends AI analysis. FastAPI exposes a read/query boundary and reuses `RunManager` only for user-triggered background execution. The local app persists to SQLite; scheduled GitHub Actions restore and publish a sanitized news-only JSONL state artifact because this phase intentionally has no shared cloud database.

**Tech Stack:** Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy 2, Alembic, httpx, yfinance, exchange-calendars, pytest, React 19, TypeScript 7, Vite 8, Vitest, Testing Library, Playwright, SQLite, GitHub Actions.

**Design Reference:** `docs/superpowers/specs/2026-08-07-news-event-center-design.md`

## Global Constraints

- Run application, test, build, and lint commands from `/Users/weiyuan/jinrong/us-stock-quant`. Run every listed `git add` and `git commit` block from Git root `/Users/weiyuan/jinrong`.
- Preserve every unrelated deletion and the untracked `a-share-quant/` directory in the parent worktree. Stage only the exact paths listed in each task.
- The effective universe is the latest successful screening universe for the requested mode. If that cannot be read, use the latest persisted news-universe snapshot and label it `previous_success`; never silently substitute a different set. Only a first-run automation bootstrap may create a fresh live screening.
- Run normalization, ticker resolution, clustering, classification, and importance rules over the complete effective universe. Automatic AI is limited to holdings, Top 30, `critical`, and `high` events.
- `NewsImportance` is a separate information-domain field. No news field or AI output may update screening rows, factor scores, ranks, target weights, signal batches, backtests, portfolio positions, or orders.
- Save titles, license-safe short excerpts, provider/source names, source timestamps, canonical links, hashes, structured analysis, and safe error metadata only. Do not persist full paid articles or raw provider payloads.
- A configured key means only `configured`. A source becomes `healthy` only after a successful capability probe or fetch; missing keys, denied entitlements, and delayed feeds must be reported without ambiguity.
- Apply per-provider cursors, call budgets, bounded retries, and circuit breakers. Manual refresh uses the same budgets and cannot bypass a `429` or a daily cap.
- Marketaux may use at most 64 requests per UTC day. Alpha Vantage may use at most 8 proactive requests per UTC day. SEC pacing stays below 10 requests/second. Other source policies are encoded as internal schedules rather than invented vendor guarantees.
- One provider failure produces `partial` when another core source succeeds. Previous successful events remain readable. Only a run with no acceptable current source and no usable cached state is `failed`.
- Default unit, API, frontend, and end-to-end tests are offline and deterministic. Live smoke tests are explicit opt-in tests and must never print credentials.
- The GitHub workflow uses `America/New_York`, records scheduled and actual timestamps separately, and serializes runs. It uploads a sanitized news-only artifact; it never uploads `quant.sqlite3`, positions, holding flags, environment variables, full articles, or model prompts containing private data.
- GitHub Actions state and the local browser are separate stores in this phase. The workflow produces auditable artifacts but does not magically synchronize them into a laptop or future iPhone. Shared cross-device history requires a later deployed backend/storage design.
- Implement each behavior red-green-refactor. Do not leave `TODO`, `FIXME`, stub providers, fake healthy states, placeholder buttons, or unvalidated `as` casts in production paths.

## File Structure Map

```text
backend/src/us_stock_quant/
├── domain/news.py                         # immutable news values and enums only
├── application/
│   ├── news_ports.py                      # provider and AI protocols
│   ├── news_processing.py                 # normalize, resolve, cluster, importance
│   ├── news_universe.py                   # latest/previous universe selection
│   ├── news_ingestion.py                  # provider budgets, cursors, partial runs
│   ├── news_ai.py                         # optional OpenAI-compatible enrichment
│   ├── news_scheduler.py                  # ET slots and online due-source policy
│   └── news_service.py                    # API/CLI-facing query and command facade
├── infrastructure/
│   ├── news_repositories.py               # news persistence and export/import
│   ├── news_provider_base.py              # shared HTTP/RSS mapping helpers
│   ├── alpaca_news_provider.py
│   ├── sec_news_provider.py
│   ├── finnhub_news_provider.py
│   ├── marketaux_news_provider.py
│   ├── alpha_vantage_news_provider.py
│   ├── gdelt_news_provider.py
│   ├── yahoo_news_provider.py
│   ├── federal_reserve_news_provider.py
│   ├── openfda_news_provider.py
│   └── demo_news_provider.py
└── api/routes/news.py

frontend/src/
├── features/news/
│   ├── NewsPage.tsx
│   ├── NewsPage.test.tsx
│   ├── NewsEventCard.tsx
│   ├── NewsEventDetail.tsx
│   ├── NewsFilters.tsx
│   └── NewsStatusRail.tsx
├── features/more/MorePage.tsx
└── styles/news.css

.github/workflows/news-refresh.yml         # fixed ET snapshots for standalone repo
scripts/restore_news_state.py              # previous sanitized artifact restoration
data/demo/news.json                        # offline fixture source
```

---

### Task 1: Define immutable news-domain and provider contracts

**Files:**
- Create: `backend/src/us_stock_quant/domain/news.py`
- Create: `backend/src/us_stock_quant/application/news_ports.py`
- Test: `backend/tests/domain/test_news.py`
- Test: `backend/tests/application/test_news_ports.py`

**Interfaces:**
- Produces enums `NewsImportance`, `NewsEventType`, `NewsRunStatus`, `NewsRunPhase`, `NewsProviderState`, and `NewsScope`.
- Produces values `NewsUniverseIdentity`, `ProviderNewsItem`, `RejectedProviderItem`, `NormalizedSourceItem`, `ResolvedSymbol`, `NewsEventVersion`, `ImportanceContribution`, `NewsFetchRequest`, `NewsFetchPage`, `NewsProviderCapabilities`, `NewsProviderProbe`, and `NewsAnalysis`.
- Produces protocols `NewsProvider.fetch()`, `NewsProvider.probe()`, and `NewsAnalyzer.analyze()`.

- [ ] **Step 1: Write failing value and contract tests**

```python
from datetime import UTC, datetime

import pytest

from us_stock_quant.domain.news import (
    NewsImportance,
    NewsProviderCapabilities,
    NewsUniverseIdentity,
    ProviderNewsItem,
)


def test_provider_item_rejects_future_timestamp_and_full_body() -> None:
    now = datetime(2026, 8, 7, 12, tzinfo=UTC)
    with pytest.raises(ValueError, match="future"):
        ProviderNewsItem(
            provider="demo",
            provider_item_id="1",
            source_name="Demo Wire",
            url="https://example.com/a",
            title="Apple files a material report",
            excerpt="short excerpt",
            published_at=datetime(2026, 8, 8, tzinfo=UTC),
            fetched_at=now,
            symbols=("AAPL",),
            is_official=False,
            metadata={},
        )


def test_universe_identity_normalizes_symbol_and_aliases() -> None:
    identity = NewsUniverseIdentity(
        ticker="brk.b", name="Berkshire Hathaway Inc.", aliases=("Berkshire",), cik="1067983"
    )
    assert identity.ticker == "BRK-B"
    assert identity.cik == "0001067983"
    assert identity.aliases == ("BERKSHIRE",)


def test_importance_enum_is_not_a_quant_score() -> None:
    assert [item.value for item in NewsImportance] == [
        "critical", "high", "normal", "low_confidence"
    ]
    assert NewsProviderCapabilities(market_wide=True, symbol_scoped=False).market_wide is True
```

- [ ] **Step 2: Run the focused tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_news.py backend/tests/application/test_news_ports.py -q`

Expected: collection fails because the news modules do not exist.

- [ ] **Step 3: Implement the exact contracts**

```python
class NewsImportance(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    NORMAL = "normal"
    LOW_CONFIDENCE = "low_confidence"


class NewsEventType(StrEnum):
    SEC_FILING = "sec_filing"
    EARNINGS = "earnings"
    GUIDANCE = "guidance"
    MERGER = "merger"
    REGULATORY = "regulatory"
    PRODUCT = "product"
    MANAGEMENT = "management"
    MACRO = "macro"
    RECALL = "recall"
    MARKET = "market"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class NewsUniverseIdentity:
    ticker: str
    name: str
    aliases: tuple[str, ...] = ()
    cik: str | None = None
    sector: str | None = None
    exchange: str | None = None
    rank: int | None = None
    is_top30: bool = False
    is_holding: bool = False


@dataclass(frozen=True, slots=True)
class NewsFetchRequest:
    since: datetime
    until: datetime
    universe: tuple[NewsUniverseIdentity, ...]
    cursor: str | None
    limit: int
    scope: str


@dataclass(frozen=True, slots=True)
class NewsFetchPage:
    items: tuple[ProviderNewsItem, ...]
    next_cursor: str | None
    request_count: int
    exhausted: bool
    rejected: tuple[RejectedProviderItem, ...] = ()


class NewsProvider(Protocol):
    name: str
    capabilities: NewsProviderCapabilities

    def probe(self) -> NewsProviderProbe: ...

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage: ...


class NewsAnalyzer(Protocol):
    def analyze(self, event: NewsEventVersion) -> NewsAnalysis: ...
```

`ProviderNewsItem`, `NormalizedSourceItem`, and `NewsEventVersion` also carry nullable `event_at` for a vendor-supplied future earnings or regulatory-event time; it is never inferred from article publication time. All dataclasses are `frozen=True, slots=True`; timestamps must be timezone-aware UTC; tickers normalize `.` to `-`; CIK values are zero-padded to ten digits; excerpt length is capped at 600 Unicode characters; `metadata` accepts only JSON-compatible scalar/list/dict values and rejects keys matching `key|secret|token|authorization`. Adapters catch item-level validation errors and return `RejectedProviderItem(provider, provider_item_id, reason, safe_fields)` in `NewsFetchPage.rejected`; a single malformed vendor record must not fail the valid page or carry a raw payload into application code.

- [ ] **Step 4: Run focused tests and verify GREEN**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_news.py backend/tests/application/test_news_ports.py -q`

Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/domain/news.py us-stock-quant/backend/src/us_stock_quant/application/news_ports.py us-stock-quant/backend/tests/domain/test_news.py us-stock-quant/backend/tests/application/test_news_ports.py
git commit -m "feat: define news event contracts"
```

### Task 2: Implement deterministic normalization, ticker resolution, clustering, and importance

**Files:**
- Create: `backend/src/us_stock_quant/application/news_processing.py`
- Test: `backend/tests/application/test_news_processing.py`

**Interfaces:**
- Produces `normalize_source_item(item) -> NormalizedSourceItem`.
- Produces `TickerResolver.resolve(item, universe) -> tuple[ResolvedSymbol, ...]`.
- Produces `EventClusterer.assign(item, candidates) -> str | None` and `EventClusterer.version(...) -> NewsEventVersion`.
- Produces `ImportanceEngine.score(context) -> tuple[NewsImportance, int, tuple[ImportanceContribution, ...]]`.

- [ ] **Step 1: Write failing pure-function tests**

```python
def test_normalizer_removes_tracking_parameters_and_builds_stable_hash(item_factory) -> None:
    left = item_factory(url="https://wire.test/a?utm_source=x&id=7#top", title="  Apple  Reports Results ")
    right = item_factory(url="https://wire.test/a?id=7", title="Apple Reports Results")
    assert normalize_source_item(left).canonical_url == "https://wire.test/a?id=7"
    assert normalize_source_item(left).content_hash == normalize_source_item(right).content_hash


def test_resolver_prefers_explicit_symbol_then_cik_and_quarantines_weak_name(item_factory) -> None:
    universe = (
        NewsUniverseIdentity("AAPL", "Apple Inc.", ("APPLE COMPUTER",), "0000320193"),
        NewsUniverseIdentity("APP", "AppLovin Corporation", (), "0001751008"),
    )
    explicit = TickerResolver().resolve(item_factory(symbols=("AAPL",)), universe)
    weak = TickerResolver().resolve(item_factory(title="Apple harvest outlook", symbols=()), universe)
    assert explicit[0].ticker == "AAPL" and explicit[0].confidence == 1.0
    assert weak == ()


def test_clusterer_merges_cross_source_reprints_but_versions_conflicts(item_factory) -> None:
    first = normalize_source_item(item_factory(provider="alpaca", title="Nvidia issues new guidance"))
    second = normalize_source_item(item_factory(provider="finnhub", title="NVIDIA releases updated guidance"))
    assert EventClusterer(similarity_threshold=0.92, window_hours=36).same_event(
        first, second, symbols=("NVDA",)
    ) is True


def test_importance_exposes_each_rule_without_touching_factor_scores() -> None:
    result = ImportanceEngine().score(
        ImportanceContext(
            event_type=NewsEventType.SEC_FILING,
            official=True,
            holding=True,
            top30=True,
            independent_sources=2,
            affected_symbols=1,
            age_hours=1,
            conflicting_sources=False,
            minimum_symbol_confidence=0.98,
        )
    )
    assert result.importance is NewsImportance.CRITICAL
    assert result.score == 100
    assert [entry.rule for entry in result.contributions] == [
        "official", "material_event", "holding", "top30", "corroboration", "recency"
    ]
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_processing.py -q`

Expected: collection fails because `news_processing` does not exist.

- [ ] **Step 3: Implement canonicalization and matching rules**

Use `urllib.parse` to lowercase scheme/host, remove fragments, remove `utm_*`, `ref`, `source`, and `campaign`, retain other query pairs sorted, collapse whitespace, and compute SHA-256 from normalized title plus canonical URL. Resolution order is explicit provider ticker (`1.00`), exact CIK (`1.00`), exact normalized legal/common name (`0.94`), and unambiguous alias token match (`0.86`). Results below `0.80` are not returned. Generic names shorter than five characters and English stop words never resolve by name alone.

Use provider ID first, canonical URL second, then fuzzy matching only when source items share at least one high-confidence ticker, are within 36 hours, and `difflib.SequenceMatcher` title similarity is at least `0.92`. A changed source set, conflict flag, symbol set, event type, or importance result creates `version + 1`; the old version remains unchanged.

- [ ] **Step 4: Implement the exact deterministic importance weights**

```python
WEIGHTS = {
    "official": 30,
    "material_event": 25,
    "holding": 20,
    "top30": 12,
    "corroboration": 10,
    "broad_impact": 8,
    "recency": 10,
    "conflict": -10,
}

MATERIAL_TYPES = {
    NewsEventType.SEC_FILING,
    NewsEventType.EARNINGS,
    NewsEventType.GUIDANCE,
    NewsEventType.MERGER,
    NewsEventType.REGULATORY,
    NewsEventType.RECALL,
}


def classify_importance(score: int, minimum_confidence: float) -> NewsImportance:
    if minimum_confidence < 0.80:
        return NewsImportance.LOW_CONFIDENCE
    if score >= 70:
        return NewsImportance.CRITICAL
    if score >= 45:
        return NewsImportance.HIGH
    return NewsImportance.NORMAL
```

`corroboration` is awarded at two or more independent source names, `broad_impact` at three or more affected symbols or one mapped sector-wide event, and `recency` at six hours or less. Clamp the final score to `0..100`. Store contributions in the stable order used by the test.

- [ ] **Step 5: Run focused tests and regressions**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_processing.py backend/tests/domain/test_news.py -q`

Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/news_processing.py us-stock-quant/backend/tests/application/test_news_processing.py
git commit -m "feat: process deterministic news events"
```

### Task 3: Add audited news persistence, immutability, and repository queries

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Create: `backend/src/us_stock_quant/infrastructure/news_repositories.py`
- Create: `backend/alembic/versions/20260807_0003_news_event_center.py`
- Test: `backend/tests/infrastructure/test_news_repositories.py`
- Modify: `backend/tests/infrastructure/test_immutability.py`
- Modify: `backend/tests/infrastructure/test_database.py`

**Interfaces:**
- Produces `NewsRepository` commands for universe snapshots, source items, quarantine, event versions, AI analyses, reviews, runs, provider run items, and cursors.
- Produces keyset-paginated `list_events()`, `get_event()`, `ticker_timeline()`, `list_runs()`, and `status_summary()` queries.
- Adds Alembic revision `20260807_0003` with `down_revision = "20260807_0002"`.

- [ ] **Step 1: Write failing schema and repository tests**

```python
def test_source_item_and_event_version_are_idempotent(news_repository, source_record, event_record) -> None:
    first_id = news_repository.add_source_item(source_record)
    second_id = news_repository.add_source_item(source_record)
    assert first_id == second_id
    assert news_repository.add_event_version(event_record) is True
    assert news_repository.add_event_version(event_record) is False


def test_terminal_event_payload_is_append_only(database, news_repository, event_record) -> None:
    news_repository.add_event_version(event_record)
    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(text("UPDATE news_events SET title='changed' WHERE id=:id"), {"id": event_record.id})


def test_event_query_uses_stable_keyset_cursor(news_repository, seeded_events) -> None:
    first = news_repository.list_events(limit=2)
    second = news_repository.list_events(limit=2, cursor=first.next_cursor)
    assert [item.id for item in first.items] == ["event-3", "event-2"]
    assert [item.id for item in second.items] == ["event-1"]
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_news_repositories.py backend/tests/infrastructure/test_immutability.py -q`

Expected: news ORM classes and repository are missing.

- [ ] **Step 3: Add the exact relational schema to ORM and Alembic**

Create these tables and constraints in both `orm.py` and revision `20260807_0003`:

| Table | Exact semantic columns and uniqueness |
| --- | --- |
| `news_universe_snapshots` | `id`, nullable `screening_id`, nullable `market_snapshot_id`, `mode`, `source_state`, `symbol_count`, `created_at`; check mode and source state |
| `news_universe_symbols` | integer `id`, `universe_id`, `ticker`, `name`, nullable `sector`, nullable `cik`, nullable `rank`, `is_top30`, `is_holding`; unique `(universe_id,ticker)` |
| `news_source_items` | `id`, `provider`, nullable `provider_item_id`, unique `idempotency_key`, `source_name`, `canonical_url`, `title`, nullable `excerpt`, `published_at`, nullable `event_at`, `fetched_at`, `content_hash`, `is_official`, `metadata_json` |
| `news_quarantine_items` | `id`, `run_id`, `provider`, `reason`, `safe_payload_json`, `created_at` |
| `news_events` | `id`, `cluster_id`, `version`, `title`, nullable `summary`, `event_type`, `importance`, `importance_score`, `importance_reasons_json`, `official`, `conflicting_sources`, `low_confidence`, `published_at`, nullable `event_at`, `first_seen_at`, `last_seen_at`, `created_at`; unique `(cluster_id,version)` |
| `news_event_sources` | integer `id`, `event_id`, `source_item_id`; unique `(event_id,source_item_id)` |
| `news_event_symbols` | integer `id`, `event_id`, `ticker`, `confidence`, `match_basis`, `is_holding`, `is_top30`; unique `(event_id,ticker)` |
| `news_ai_analyses` | `id`, `event_id`, `event_version`, `prompt_version`, `model`, `state`, `analysis_json`, nullable `safe_error_json`, `created_at`; unique `(event_id,event_version,prompt_version,model)` |
| `news_event_reviews` | `id`, `event_id`, `review_kind`, `before_json`, `after_json`, `reason`, `created_at`; no user identity until authentication exists |
| `news_ingestion_runs` | `id`, nullable `generic_run_id`, `phase`, `mode`, `slot`, nullable `scheduled_for`, `started_at`, nullable `completed_at`, `status`, `universe_id`, `requested_providers_json`, count fields `source_count,event_count,symbol_count,unmatched_count`, nullable `report_id`, `error_summary_json` |
| `news_provider_run_items` | integer `id`, `run_id`, `provider`, `status`, `requests_used`, `items_received`, `items_added`, `symbols_polled`, `symbols_pending`, nullable cursor/timestamp/retry/error fields; unique `(run_id,provider)` |
| `news_provider_cursors` | integer `id`, `provider`, `scope`, nullable `cursor`, nullable `last_success_at`, nullable `budget_date`, `requests_used`, `consecutive_failures`, nullable `circuit_open_until`, `updated_at`; unique `(provider,scope)` |

Foreign keys from append-only facts use `ondelete="RESTRICT"`. Index event time/importance/type, source published time/provider, symbol ticker/event, run start/status, and cursor provider/scope.

- [ ] **Step 4: Implement immutable and state-transition triggers**

Add source items, universe snapshots/symbols, event versions/associations, AI analyses, reviews, and quarantine to `IMMUTABLE_TABLES`. Add delete protection for runs, provider run items, and cursors. Add a run trigger that permits only `running -> succeeded|partial|failed|skipped` and forbids any update after a terminal state. Add a cursor trigger that permits update only to cursor, last success, budget, failure count, circuit time, and updated time.

- [ ] **Step 5: Implement repository records and query contracts**

```python
@dataclass(frozen=True, slots=True)
class EventPage:
    items: tuple[NewsEventRecord, ...]
    next_cursor: str | None


class NewsRepository:
    def add_universe_snapshot(self, snapshot: NewsUniverseSnapshotRecord) -> str: ...
    def latest_universe(self, mode: DataMode) -> NewsUniverseSnapshotRecord | None: ...
    def add_source_item(self, item: SourceItemRecord) -> str: ...
    def add_quarantine_item(self, item: QuarantineRecord) -> None: ...
    def add_event_version(self, event: EventVersionRecord) -> bool: ...
    def add_ai_analysis(self, analysis: AiAnalysisRecord) -> bool: ...
    def create_run(self, run: NewsRunRecord) -> None: ...
    def finish_run(self, run_id: str, result: NewsRunResult) -> None: ...
    def upsert_cursor(self, cursor: ProviderCursorRecord) -> None: ...
    def list_events(self, query: NewsEventQuery, *, limit: int, cursor: str | None = None) -> EventPage: ...
```

Encode the cursor as URL-safe base64 JSON containing only `created_at` and `id`; reject malformed or extra-key cursors with `ValueError("invalid news cursor")`. Repository filters compose `symbol`, `importance`, `event_type`, `official_only`, `scope`, and `ai_state`. List queries return only the newest version per `cluster_id` using a subquery.

- [ ] **Step 6: Run migration, repository, and immutability tests**

Run: `backend/.venv/bin/alembic -c backend/alembic.ini upgrade head && backend/.venv/bin/pytest backend/tests/infrastructure/test_news_repositories.py backend/tests/infrastructure/test_immutability.py backend/tests/infrastructure/test_database.py -q`

Expected: migration reaches `20260807_0003`; all tests pass.

- [ ] **Step 7: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/orm.py us-stock-quant/backend/src/us_stock_quant/infrastructure/database.py us-stock-quant/backend/src/us_stock_quant/infrastructure/news_repositories.py us-stock-quant/backend/alembic/versions/20260807_0003_news_event_center.py us-stock-quant/backend/tests/infrastructure/test_news_repositories.py us-stock-quant/backend/tests/infrastructure/test_immutability.py us-stock-quant/backend/tests/infrastructure/test_database.py
git commit -m "feat: persist audited news events"
```

### Task 4: Add secret-safe settings, provider registry, HTTP helpers, and quota policy

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/settings.py`
- Modify: `.env.example`
- Create: `backend/src/us_stock_quant/infrastructure/news_provider_base.py`
- Test: `backend/tests/infrastructure/test_news_provider_base.py`
- Modify: `backend/tests/infrastructure/test_settings.py`

**Interfaces:**
- Adds optional settings `FINNHUB_API_KEY`, `MARKETAUX_API_TOKEN`, `ALPHA_VANTAGE_API_KEY`, `NEWS_AI_BASE_URL`, `NEWS_AI_API_KEY`, `NEWS_AI_MODEL`, and `NEWS_BACKGROUND_ENABLED`.
- Produces `NewsHttpClient`, `sanitize_provider_error()`, `parse_retry_after()`, `ProviderBudgetPolicy`, and `NewsProviderRegistry`.

- [ ] **Step 1: Write failing settings, sanitization, and quota tests**

```python
def test_news_settings_never_expose_tokens(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "FINNHUB_API_KEY=finn-secret\nMARKETAUX_API_TOKEN=market-secret\n"
        "NEWS_AI_BASE_URL=https://llm.example/v1\nNEWS_AI_API_KEY=model-secret\nNEWS_AI_MODEL=my-model\n",
        encoding="utf-8",
    )
    settings = ProviderSettings.load(tmp_path)
    assert settings.news_configuration_status()["finnhub"] is True
    assert "secret" not in repr(settings)
    assert "secret" not in json.dumps(settings.news_configuration_status())


def test_budget_rejects_manual_refresh_after_daily_cap() -> None:
    policy = ProviderBudgetPolicy.daily("marketaux", cap=64)
    assert policy.allow(used=63, requested=1).allowed is True
    assert policy.allow(used=64, requested=1).reason == "daily_budget_exhausted"


def test_safe_error_removes_query_tokens_and_response_bodies() -> None:
    error = sanitize_provider_error(
        "https://api.test/news?api_token=hidden", status_code=429, body="secret body"
    )
    assert error == {"category": "rate_limited", "status_code": 429, "retryable": True}
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_news_provider_base.py backend/tests/infrastructure/test_settings.py -q`

Expected: missing news settings and helper module failures.

- [ ] **Step 3: Extend settings and `.env.example`**

All credential fields use `SecretStr | None` and the existing blank-to-`None` validator. `NEWS_AI_BASE_URL` and `NEWS_AI_MODEL` are non-secret nullable strings. `NEWS_BACKGROUND_ENABLED` is a boolean defaulting to `True`; the scheduler still performs no network call until a live news universe exists. `news_configuration_status()` returns booleans for Alpaca, SEC, Finnhub, Marketaux, Alpha Vantage, and AI plus constant `True` capability flags for GDELT, Yahoo, Federal Reserve, and openFDA.

`.env.example` documents names and free-tier purpose only. It must contain no example token resembling a usable key.

- [ ] **Step 4: Implement shared helpers and internal budgets**

```python
DEFAULT_POLICIES = {
    "alpaca": ProviderBudgetPolicy.per_run("alpaca", cap=20),
    "sec": ProviderBudgetPolicy.per_second("sec", cap=8),
    "finnhub": ProviderBudgetPolicy.per_run("finnhub", cap=20),
    "marketaux": ProviderBudgetPolicy.daily("marketaux", cap=64),
    "alpha_vantage": ProviderBudgetPolicy.daily("alpha_vantage", cap=8),
    "gdelt": ProviderBudgetPolicy.per_run("gdelt", cap=4),
    "yahoo": ProviderBudgetPolicy.per_run("yahoo", cap=10),
    "federal_reserve": ProviderBudgetPolicy.per_run("federal_reserve", cap=12),
    "openfda": ProviderBudgetPolicy.per_run("openfda", cap=4),
}
```

`NewsHttpClient` uses `httpx.Client(timeout=15.0, follow_redirects=True)`, verifies content type before parsing, caps response reads at 5 MiB, maps `401/403/429/5xx` to `ProviderError`, honors numeric or HTTP-date `Retry-After`, and never places URL query strings or response bodies in exception messages. The registry preserves the nine-source display order and returns unconfigured adapters as explicit health records rather than omitting them.

- [ ] **Step 5: Run focused tests and secret scan**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_news_provider_base.py backend/tests/infrastructure/test_settings.py -q && node scripts/verify-no-secret.mjs`

Expected: all tests pass; secret scan reports success.

- [ ] **Step 6: Commit**

```bash
git add us-stock-quant/.env.example us-stock-quant/backend/src/us_stock_quant/infrastructure/settings.py us-stock-quant/backend/src/us_stock_quant/infrastructure/news_provider_base.py us-stock-quant/backend/tests/infrastructure/test_news_provider_base.py us-stock-quant/backend/tests/infrastructure/test_settings.py
git commit -m "feat: govern news provider access"
```

### Task 5: Implement Alpaca News and SEC official-event adapters

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/alpaca_news_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/sec_news_provider.py`
- Test: `backend/tests/infrastructure/test_alpaca_news_provider.py`
- Test: `backend/tests/infrastructure/test_sec_news_provider.py`
- Add fixture: `backend/tests/fixtures/news/alpaca_page.json`
- Add fixture: `backend/tests/fixtures/news/sec_atom.xml`
- Add fixture: `backend/tests/fixtures/news/sec_submission.json`

**Interfaces:**
- Produces `AlpacaNewsProvider.probe()` and paginated REST `fetch()`; exposes a separately testable `stream_url` for the later online scheduler.
- Produces `SecNewsProvider.fetch()` from current-filings Atom plus targeted submissions; every mapped item is official.

- [ ] **Step 1: Write failing fixture-driven adapter tests**

```python
def test_alpaca_maps_entitlement_and_pagination(fake_http, alpaca_page) -> None:
    provider = AlpacaNewsProvider(SecretStr("key"), SecretStr("secret"), client=fake_http)
    page = provider.fetch(news_request(cursor=None))
    assert page.request_count == 1
    assert page.next_cursor == "next-page-token"
    assert page.items[0].provider_item_id == "39012894"
    assert page.items[0].symbols == ("AAPL", "MSFT")
    assert page.items[0].metadata == {"author": "Reuters", "images": 0}
    assert "content" not in page.items[0].metadata


def test_alpaca_denied_news_entitlement_is_unavailable_not_unconfigured(fake_http_403) -> None:
    probe = AlpacaNewsProvider(SecretStr("key"), SecretStr("secret"), client=fake_http_403).probe()
    assert probe.configured is True
    assert probe.state is NewsProviderState.UNAVAILABLE
    assert probe.message == "Alpaca credentials do not include News access."


def test_sec_maps_atom_and_submission_without_exceeding_pacing(fake_sec_http) -> None:
    page = SecNewsProvider("Northstar test@example.com", client=fake_sec_http).fetch(news_request())
    assert {item.provider_item_id for item in page.items} == {
        "0000320193-26-000081", "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009"
    }
    assert all(item.is_official for item in page.items)
    assert fake_sec_http.maximum_requests_in_one_second <= 8
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_alpaca_news_provider.py backend/tests/infrastructure/test_sec_news_provider.py -q`

Expected: adapter imports fail.

- [ ] **Step 3: Implement Alpaca News mapping and capability probe**

Use `GET https://data.alpaca.markets/v1beta1/news` with `start`, `end`, `symbols`, `limit`, `sort=asc`, and `page_token`. Send `APCA-API-KEY-ID` and `APCA-API-SECRET-KEY` headers. Persist Alpaca's ID, headline, summary capped at 600 characters, source, author, symbols, timestamps, and links only; discard article body and image URLs. Probe with `limit=1` and a seven-day window, mapping `401` to authentication, `403` to unavailable entitlement, and a valid empty result to healthy.

Define `stream_url = "wss://stream.data.alpaca.markets/v1beta1/news"` but do not start a second socket in this task. The scheduler task owns lifecycle, resume, and REST backfill.

- [ ] **Step 4: Implement SEC official mappings**

Use the declared User-Agent for `https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&output=atom&count=100` and `https://data.sec.gov/submissions/CIK##########.json`. Normalize accession numbers as provider IDs, map filing links to `https://www.sec.gov/Archives/...` when available, store form type and CIK in metadata, and classify `8-K`, `10-Q`, `10-K`, `6-K`, `S-4`, and `SC 13D` as material candidates. Stop the adapter before any request when User-Agent is absent. An empty official feed is healthy.

- [ ] **Step 5: Run adapter and shared contract tests**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_alpaca_news_provider.py backend/tests/infrastructure/test_sec_news_provider.py backend/tests/infrastructure/test_news_provider_base.py -q`

Expected: all tests pass without network access.

- [ ] **Step 6: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/alpaca_news_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/sec_news_provider.py us-stock-quant/backend/tests/infrastructure/test_alpaca_news_provider.py us-stock-quant/backend/tests/infrastructure/test_sec_news_provider.py us-stock-quant/backend/tests/fixtures/news/alpaca_page.json us-stock-quant/backend/tests/fixtures/news/sec_atom.xml us-stock-quant/backend/tests/fixtures/news/sec_submission.json
git commit -m "feat: ingest Alpaca and SEC news"
```

### Task 6: Implement Finnhub, Marketaux, and Alpha Vantage adapters

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/finnhub_news_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/marketaux_news_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/alpha_vantage_news_provider.py`
- Test: `backend/tests/infrastructure/test_finnhub_news_provider.py`
- Test: `backend/tests/infrastructure/test_marketaux_news_provider.py`
- Test: `backend/tests/infrastructure/test_alpha_vantage_news_provider.py`
- Add fixtures: `backend/tests/fixtures/news/finnhub_company_news.json`
- Add fixtures: `backend/tests/fixtures/news/marketaux_page.json`
- Add fixtures: `backend/tests/fixtures/news/alpha_vantage_feed.json`

**Interfaces:**
- Produces three configured-only providers with deterministic batching and no per-symbol full-universe burst.
- Finnhub prioritizes holdings and Top 30, then rotates the remaining universe in persisted groups.
- Marketaux batches symbols/time windows; Alpha Vantage batches tickers/topics and respects the hard internal daily caps.

- [ ] **Step 1: Write failing batching, mapping, and quota tests**

```python
def test_finnhub_selects_priority_symbols_then_rotating_group(provider, universe) -> None:
    page = provider.fetch(news_request(universe=universe, scope="group:2"))
    assert provider.requested_symbols[:3] == ["AAPL", "NVDA", "MSFT"]  # holdings then Top 30
    assert len(provider.requested_symbols) <= 20
    assert page.next_cursor == "group:3"


def test_marketaux_batches_symbols_and_stops_at_remaining_daily_budget(provider, universe) -> None:
    page = provider.fetch(news_request(universe=universe, limit=100), requests_remaining=2)
    assert page.request_count == 2
    assert all(len(batch) <= 50 for batch in provider.requested_symbol_batches)
    assert page.exhausted is False


def test_alpha_vantage_maps_sentiment_as_metadata_not_importance(provider) -> None:
    item = provider.fetch(news_request()).items[0]
    assert item.metadata["overall_sentiment_label"] == "Somewhat-Bullish"
    assert "importance" not in item.metadata
    assert len(item.excerpt or "") <= 600
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_finnhub_news_provider.py backend/tests/infrastructure/test_marketaux_news_provider.py backend/tests/infrastructure/test_alpha_vantage_news_provider.py -q`

Expected: adapter imports fail.

- [ ] **Step 3: Implement Finnhub company-news rotation**

Call `GET https://finnhub.io/api/v1/company-news` with `symbol`, `from`, `to`, and `token`. Query no more than 20 symbols in one pipeline invocation. Sort identities by `is_holding desc`, `is_top30 desc`, `rank asc nulls last`, then ticker; include all priority symbols before the cursor-based remainder group. Convert Unix timestamps to UTC and store category, source, and related ticker only. A successful empty array advances the symbol-group cursor.

- [ ] **Step 4: Implement Marketaux and Alpha Vantage batching**

Marketaux calls `GET https://api.marketaux.com/v1/news/all` with `api_token`, `symbols`, `published_after`, `published_before`, `language=en`, and `limit=3`. Use at most 50 symbols per query and stop when the coordinator-provided remaining budget reaches zero. Persist entity matches and source domain but discard raw entity payload details not needed for matching.

Alpha Vantage calls `GET https://www.alphavantage.co/query` with `function=NEWS_SENTIMENT`, comma-separated `tickers` only for priority groups, optional market `topics`, `time_from`, `time_to`, `limit=50`, and `apikey`. Store vendor sentiment in metadata for display/audit only. Detect the provider's `Information` and `Note` rate-limit bodies before attempting feed mapping.

- [ ] **Step 5: Run focused tests**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_finnhub_news_provider.py backend/tests/infrastructure/test_marketaux_news_provider.py backend/tests/infrastructure/test_alpha_vantage_news_provider.py -q`

Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/finnhub_news_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/marketaux_news_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/alpha_vantage_news_provider.py us-stock-quant/backend/tests/infrastructure/test_finnhub_news_provider.py us-stock-quant/backend/tests/infrastructure/test_marketaux_news_provider.py us-stock-quant/backend/tests/infrastructure/test_alpha_vantage_news_provider.py us-stock-quant/backend/tests/fixtures/news/finnhub_company_news.json us-stock-quant/backend/tests/fixtures/news/marketaux_page.json us-stock-quant/backend/tests/fixtures/news/alpha_vantage_feed.json
git commit -m "feat: add free news cross checks"
```

### Task 7: Implement GDELT, Yahoo, Federal Reserve, openFDA, and deterministic demo news

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/gdelt_news_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/yahoo_news_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/federal_reserve_news_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/openfda_news_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/demo_news_provider.py`
- Create: `data/demo/news.json`
- Test: `backend/tests/infrastructure/test_public_news_providers.py`
- Test: `backend/tests/infrastructure/test_demo_news_provider.py`
- Add fixtures: `backend/tests/fixtures/news/gdelt_articles.json`
- Add fixtures: `backend/tests/fixtures/news/yahoo_news.json`
- Add fixtures: `backend/tests/fixtures/news/federal_reserve_feed.xml`
- Add fixtures: `backend/tests/fixtures/news/openfda_enforcement.json`

**Interfaces:**
- Produces four no-key public adapters and one offline-only demo adapter.
- Public adapters expose discovery/official-source semantics honestly; they never claim each universe symbol was queried when the endpoint was market-wide.

- [ ] **Step 1: Write failing public-provider contract tests**

```python
@pytest.mark.parametrize(
    ("provider_name", "expected_official"),
    [("gdelt", False), ("yahoo", False), ("federal_reserve", True), ("openfda", True)],
)
def test_public_provider_maps_fixture_without_raw_body(provider_factory, provider_name, expected_official) -> None:
    provider = provider_factory(provider_name)
    page = provider.fetch(news_request())
    assert page.request_count >= 1
    assert all(item.is_official is expected_official for item in page.items)
    assert all("raw" not in item.metadata and "body" not in item.metadata for item in page.items)


def test_demo_provider_is_stable_and_covers_multiple_event_types(project_root) -> None:
    page = DemoNewsProvider(project_root / "data/demo/news.json").fetch(news_request())
    assert [item.provider_item_id for item in page.items] == [
        "demo-sec-1", "demo-earnings-1", "demo-macro-1", "demo-recall-1", "demo-market-1", "demo-product-1"
    ]
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_public_news_providers.py backend/tests/infrastructure/test_demo_news_provider.py -q`

Expected: missing provider imports and demo fixture.

- [ ] **Step 3: Implement market discovery and Yahoo adapters**

GDELT uses the DOC 2.0 endpoint with `mode=artlist`, `format=json`, `maxrecords=250`, and UTC `startdatetime/enddatetime`. Build one market query from company names/tickers in chunks; store source country/language/domain as metadata. Mark it discovery-only in capabilities and never let a sole GDELT item become `official`.

Yahoo uses the installed `yfinance` boundary and maps `Ticker(symbol).get_news(count=10, tab="news")` behind an injectable client factory. Limit each invocation to the coordinator-selected symbol group. Yahoo is `unofficial`, `no_sla`, and healthy only after a valid response; schema changes produce `schema_changed`, not an empty success.

- [ ] **Step 4: Implement official Federal Reserve and openFDA adapters**

Federal Reserve reads the configured official feed allowlist for press releases, monetary policy, speeches/testimony, enforcement, and statistical releases. Use RSS GUID as provider ID, the official link as canonical URL, and feed category as metadata. When the official payload provides a future release time, map it to `event_at`; otherwise leave it null. `304 Not Modified` is a healthy zero-item result and advances the HTTP validator cursor.

openFDA queries drug and device enforcement endpoints with report-date windows, uses `recall_number` plus dataset as provider ID, and maps recalling firm, classification, status, and affected products to safe metadata. Run at most once daily per dataset and report the dataset's `last_updated` value separately from item publication time.

- [ ] **Step 5: Add the six-event offline fixture**

`data/demo/news.json` contains exactly six deterministic items: SEC filing (`AAPL`), earnings/guidance with a future `event_at` (`NVDA`), Federal Reserve macro, openFDA recall (`LLY`), cross-source market event (`MSFT`,`AMZN`), and product announcement (`META`). Use fixed 2026-08-07 UTC publication timestamps, example.com links, short Chinese-readable excerpts, and no claim that the content is live.

- [ ] **Step 6: Run focused tests**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_public_news_providers.py backend/tests/infrastructure/test_demo_news_provider.py -q`

Expected: all tests pass offline.

- [ ] **Step 7: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/infrastructure/gdelt_news_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/yahoo_news_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/federal_reserve_news_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/openfda_news_provider.py us-stock-quant/backend/src/us_stock_quant/infrastructure/demo_news_provider.py us-stock-quant/data/demo/news.json us-stock-quant/backend/tests/infrastructure/test_public_news_providers.py us-stock-quant/backend/tests/infrastructure/test_demo_news_provider.py us-stock-quant/backend/tests/fixtures/news/gdelt_articles.json us-stock-quant/backend/tests/fixtures/news/yahoo_news.json us-stock-quant/backend/tests/fixtures/news/federal_reserve_feed.xml us-stock-quant/backend/tests/fixtures/news/openfda_enforcement.json
git commit -m "feat: add public and demo news sources"
```

### Task 8: Select the full universe and orchestrate idempotent partial ingestion

**Files:**
- Create: `backend/src/us_stock_quant/application/news_universe.py`
- Create: `backend/src/us_stock_quant/application/news_ingestion.py`
- Test: `backend/tests/application/test_news_universe.py`
- Test: `backend/tests/application/test_news_ingestion.py`

**Interfaces:**
- Produces `NewsUniverseService.resolve(mode) -> EffectiveNewsUniverse`.
- Produces `NewsRunRequest`, `NewsRunCoordinator.run(request) -> NewsRunResult`, provider cursor transitions, quarantine, and run summaries.
- Reuses `ScreeningService.latest()`, `PortfolioService.default()`, deterministic processing, provider registry, budgets, and `NewsRepository`.

- [ ] **Step 1: Write failing universe fallback and ingestion tests**

```python
def test_universe_uses_every_latest_screening_row_not_only_top30(services) -> None:
    universe = NewsUniverseService(*services).resolve(DataMode.LIVE)
    assert len(universe.identities) == 60
    assert sum(item.is_top30 for item in universe.identities) == 30
    assert universe.source_state == "latest_screening"


def test_universe_falls_back_only_to_previous_success(repository, failing_screenings) -> None:
    universe = NewsUniverseService(failing_screenings, repository, portfolio=None).resolve(DataMode.LIVE)
    assert universe.source_state == "previous_success"
    assert universe.snapshot_id == "news-universe-live-previous"


def test_one_provider_failure_marks_partial_and_advances_only_successful_cursor(coordinator) -> None:
    result = coordinator.run(fixed_request(providers=("alpaca", "sec", "gdelt")))
    assert result.status is NewsRunStatus.PARTIAL
    assert result.provider_statuses == {"alpaca": "succeeded", "sec": "failed", "gdelt": "succeeded"}
    assert coordinator.repository.cursor("sec", "market").cursor == "old-sec"
    assert coordinator.repository.cursor("alpaca", "market").cursor == "new-alpaca"


def test_repeated_window_is_idempotent(coordinator) -> None:
    first = coordinator.run(incremental_request())
    second = coordinator.run(incremental_request())
    assert first.source_count > 0
    assert second.source_count == 0
    assert coordinator.repository.visible_event_count() == first.event_count
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_universe.py backend/tests/application/test_news_ingestion.py -q`

Expected: universe and ingestion modules are missing.

- [ ] **Step 3: Implement complete-universe selection**

Read every row from the latest successful screening, including excluded/outside rows, because coverage is the screened pool rather than only eligible recommendations. Add legal name/sector from the active snapshot universe frame and CIK from the SEC ticker map when present. Mark Top 30 by non-null ascending rank among eligible rows; mark holdings from the default portfolio without changing the portfolio. Persist the effective snapshot before provider calls.

If latest screening raises or its market snapshot cannot be read, load the newest persisted universe for the same mode and set `source_state="previous_success"`. If neither exists, raise `DomainError(code="news_universe_unavailable")`; only the GitHub bootstrap command added later may generate a live screening first.

- [ ] **Step 4: Implement the provider loop and run-state rules**

```python
for provider in registry.selected(request.providers):
    cursor = repository.get_cursor(provider.name, request.scope_for(provider))
    decision = budgets.allow(provider.name, cursor, request.phase)
    if not decision.allowed:
        repository.add_provider_result(skipped_result(provider.name, decision.reason))
        continue
    try:
        page = provider.fetch(build_fetch_request(request, universe, cursor))
        process_page_in_one_transaction(page, universe, run_id)
    except ProviderError as error:
        record_safe_failure(provider.name, error)
    else:
        advance_cursor_after_commit(provider.name, page)
finish_run_from_provider_results(run_id)
```

Commit source items, quarantine rows, event versions, associations, and the new cursor in one database transaction per provider page. Never advance a cursor when validation or persistence fails. Continue after a provider failure. Status rules are `succeeded` when at least one core provider succeeds and none fail, `partial` when at least one succeeds and at least one fails, `skipped` when all selected providers are budget/calendar skips, and `failed` when no provider succeeds and usable cached events do not exist.

Quarantine every `NewsFetchPage.rejected` entry, including future timestamps beyond five minutes, non-HTTP(S) URLs, invalid JSON shapes, excerpts above the post-normalization cap, and unresolved items that claim a ticker outside the effective universe. Safe quarantine payload contains provider ID, title hash, URL host, and validation field names only.

- [ ] **Step 5: Implement coverage counters and AI eligibility**

For every run persist universe version/count, market-wide provider states, distinct symbols polled, symbols pending, unmatched items, source count, event count, and affected-symbol count. A successful symbol check with zero articles counts as covered. `should_analyze(event)` returns true only for `critical`, `high`, any holding association, or any Top 30 association; it does not invoke a model yet.

- [ ] **Step 6: Run focused tests and provider regressions**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_universe.py backend/tests/application/test_news_ingestion.py backend/tests/infrastructure/test_*news_provider.py backend/tests/infrastructure/test_public_news_providers.py -q`

Expected: all tests pass.

- [ ] **Step 7: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/news_universe.py us-stock-quant/backend/src/us_stock_quant/application/news_ingestion.py us-stock-quant/backend/tests/application/test_news_universe.py us-stock-quant/backend/tests/application/test_news_ingestion.py
git commit -m "feat: orchestrate news ingestion"
```

### Task 9: Add optional, versioned AI enrichment without coupling it to event availability

**Files:**
- Create: `backend/src/us_stock_quant/application/news_ai.py`
- Test: `backend/tests/application/test_news_ai.py`

**Interfaces:**
- Produces `DisabledNewsAnalyzer`, `OpenAICompatibleNewsAnalyzer`, and `AIEnrichmentService.enrich(event) -> AiAnalysisRecord | None`.
- Calls `{NEWS_AI_BASE_URL.rstrip('/')}/chat/completions` with the configured model and validates a strict JSON response.

- [ ] **Step 1: Write failing disabled, success, schema-error, and idempotency tests**

```python
def test_disabled_ai_leaves_event_available(repository, eligible_event) -> None:
    service = AIEnrichmentService(DisabledNewsAnalyzer(), repository)
    assert service.enrich(eligible_event) is None
    assert repository.get_event(eligible_event.id) is not None


def test_ai_persists_only_valid_structured_chinese_analysis(fake_llm, repository, eligible_event) -> None:
    record = AIEnrichmentService(fake_llm, repository).enrich(eligible_event)
    assert record.analysis["impact_direction"] == "mixed"
    assert record.analysis["horizon"] == "days"
    assert record.analysis["confirmed_facts"] == ["公司提交了 8-K。"]
    assert record.prompt_version == "news-v1"


def test_invalid_model_json_appends_safe_failed_analysis(fake_invalid_llm, repository, eligible_event) -> None:
    record = AIEnrichmentService(fake_invalid_llm, repository).enrich(eligible_event)
    assert record.state == "failed"
    assert record.safe_error == {"code": "invalid_ai_response", "retryable": False}
    assert repository.get_event(eligible_event.id) is not None
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_ai.py -q`

Expected: `news_ai` is missing.

- [ ] **Step 3: Implement the adapter and strict schema**

The system prompt says the model may use only supplied event/source facts, must answer Simplified Chinese, must separate confirmed facts from inference, and must not recommend an order. Do not send portfolio membership, shares, cost basis, quant rank, target weight, or the reason the event was selected for AI. Request `response_format={"type":"json_object"}`, temperature `0.1`, and a 45-second timeout. Validate exactly:

```python
class NewsAnalysisPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary_zh: str = Field(min_length=1, max_length=800)
    confirmed_facts: list[str] = Field(max_length=12)
    impact_direction: Literal["positive", "negative", "mixed", "uncertain"]
    horizon: Literal["intraday", "days", "weeks", "long_term"]
    catalysts: list[str] = Field(max_length=10)
    risks: list[str] = Field(max_length=10)
    uncertainties: list[str] = Field(max_length=10)
    needs_human_review: list[str] = Field(max_length=10)
```

Strip any query string from logged base URLs. Never persist request headers, API keys, raw completion bodies, or chain-of-thought. Store validated structured output, model, `prompt_version="news-v1"`, event ID/version, state, and generation time.

- [ ] **Step 4: Enforce eligibility and version idempotency**

Return `None` for non-eligible events. Before a call, look up the unique tuple `(event_id,event_version,prompt_version,model)`; return the existing record if present. AI failure appends a `failed` analysis record with a safe code and does not change the event. A newer event version may receive a new analysis.

- [ ] **Step 5: Run focused tests and secret scan**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_ai.py -q && node scripts/verify-no-secret.mjs`

Expected: all tests pass; no secret leak.

- [ ] **Step 6: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/news_ai.py us-stock-quant/backend/tests/application/test_news_ai.py
git commit -m "feat: enrich important news with AI"
```

### Task 10: Implement New York schedule semantics and the online incremental layer

**Files:**
- Create: `backend/src/us_stock_quant/application/news_scheduler.py`
- Modify: `backend/src/us_stock_quant/application/news_ports.py`
- Modify: `backend/src/us_stock_quant/infrastructure/alpaca_news_provider.py`
- Test: `backend/tests/application/test_news_scheduler.py`
- Modify: `backend/tests/infrastructure/test_alpaca_news_provider.py`

**Interfaces:**
- Produces `NewsSchedulePolicy.fixed_slot()`, `NewsSchedulePolicy.next_slot()`, and `NewsSchedulePolicy.due_incremental_providers()` using `XNYS` trading sessions and `America/New_York`.
- Produces `AlpacaNewsProvider.stream()` and `NewsIncrementalScheduler.start()/stop()`.
- Fixed slot names are `06:00`, `07:30`, `08:45`, `09:45`, `11:30`, `14:00`, `16:15`, `20:00`, and `non-trading-12:00`.

- [ ] **Step 1: Write failing trading-day, holiday, DST, due-source, and stream-resume tests**

```python
def test_trading_day_has_eight_new_york_slots() -> None:
    policy = NewsSchedulePolicy("XNYS")
    slots = policy.slots_for(date(2026, 8, 7))
    assert [slot.name for slot in slots] == [
        "06:00", "07:30", "08:45", "09:45", "11:30", "14:00", "16:15", "20:00"
    ]
    assert all(slot.scheduled_for.tzinfo.key == "America/New_York" for slot in slots)


def test_market_holiday_has_only_noon_slot() -> None:
    slots = NewsSchedulePolicy("XNYS").slots_for(date(2026, 12, 25))
    assert [(slot.name, slot.scheduled_for.hour) for slot in slots] == [("non-trading-12:00", 12)]


def test_dst_keeps_wall_clock_time_and_changes_utc_offset() -> None:
    winter = NewsSchedulePolicy("XNYS").slot(date(2026, 1, 9), "06:00")
    summer = NewsSchedulePolicy("XNYS").slot(date(2026, 8, 7), "06:00")
    assert winter.scheduled_for.hour == summer.scheduled_for.hour == 6
    assert winter.scheduled_for.utcoffset() != summer.scheduled_for.utcoffset()


def test_incremental_policy_uses_last_success_not_process_start() -> None:
    due = NewsSchedulePolicy("XNYS").due_incremental_providers(
        now=datetime(2026, 8, 7, 14, 30, tzinfo=UTC),
        last_success={"sec": datetime(2026, 8, 7, 14, 10, tzinfo=UTC), "openfda": None},
    )
    assert "sec" in due and "openfda" in due
    assert "alpha_vantage" not in due


@pytest.mark.asyncio
async def test_alpaca_stream_reconnects_then_rest_backfills(fake_websocket, fake_rest) -> None:
    provider = AlpacaNewsProvider(
        SecretStr("key"),
        SecretStr("secret"),
        client=fake_rest,
        websocket_factory=fake_websocket,
    )
    events = await collect_three(provider.stream(cursor="2026-08-07T10:00:00Z"))
    assert [event.provider_item_id for event in events] == ["rest-missed", "socket-1", "socket-2"]
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_scheduler.py backend/tests/infrastructure/test_alpaca_news_provider.py -q`

Expected: scheduler and stream protocol are missing.

- [ ] **Step 3: Implement fixed and incremental policies**

Use `exchange_calendars.get_calendar("XNYS")` to decide trading sessions and `zoneinfo.ZoneInfo("America/New_York")` to construct wall-clock slots. Never infer a trading day from weekday alone. Persist the selected slot's zoned scheduled time converted to UTC; actual start/completion use `datetime.now(UTC)`.

The online cadence is: SEC 15 minutes; GDELT and Yahoo 45 minutes; Finnhub 60 minutes; Marketaux 120 minutes; Federal Reserve 30 minutes; openFDA 24 hours. Alpha Vantage runs only in fixed snapshots. Alpaca REST runs on startup/reconnect and its WebSocket remains continuous when entitled. A source is due from its last successful cursor timestamp, not merely its last attempted run.

- [ ] **Step 4: Implement Alpaca socket lifecycle and bounded scheduler**

Extend `NewsStreamProvider` in `news_ports.py`:

```python
class NewsStreamProvider(Protocol):
    async def stream(self, *, cursor: str | None) -> AsyncIterator[ProviderNewsItem]: ...
```

Authenticate to Alpaca's news stream, subscribe to `news: ["*"]`, map each item through the same REST mapper, and reconnect with delays `1,2,4,8,16,30,60` seconds capped at 60. Before resubscribing, REST-fetch from the last committed timestamp through now. Do not advance the stream cursor before the repository commit succeeds.

`NewsIncrementalScheduler` owns one async polling task, one optional Alpaca stream task, and one `asyncio.Lock`. Every minute it computes due providers and calls the synchronous coordinator through `asyncio.to_thread`. `start()` is idempotent; `stop()` cancels and awaits both tasks. It performs no call when there is no live effective universe or `NEWS_BACKGROUND_ENABLED=false`.

- [ ] **Step 5: Run focused async and calendar tests**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_scheduler.py backend/tests/infrastructure/test_alpaca_news_provider.py -q`

Expected: all tests pass and no background task remains pending.

- [ ] **Step 6: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/news_scheduler.py us-stock-quant/backend/src/us_stock_quant/application/news_ports.py us-stock-quant/backend/src/us_stock_quant/infrastructure/alpaca_news_provider.py us-stock-quant/backend/tests/application/test_news_scheduler.py us-stock-quant/backend/tests/infrastructure/test_alpaca_news_provider.py
git commit -m "feat: schedule incremental news updates"
```

### Task 11: Wire the service, API, CLI, container, and sanitized state exchange

**Files:**
- Create: `backend/src/us_stock_quant/application/news_service.py`
- Create: `backend/src/us_stock_quant/api/routes/news.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/api/app.py`
- Modify: `backend/src/us_stock_quant/cli.py`
- Test: `backend/tests/application/test_news_service.py`
- Create: `backend/tests/api/test_news_endpoints.py`
- Modify: `backend/tests/api/test_async_runs.py`
- Create: `backend/tests/integration/test_news_state_exchange.py`

**Interfaces:**
- Produces `/api/v1/news/events`, `/events/{event_id}`, `/tickers/{symbol}`, `/status`, `/runs`, and `POST /refresh`.
- Produces CLI commands `refresh-news`, `export-news-state`, and `import-news-state`.
- Produces `NewsService` as the only API/CLI facade and starts/stops `NewsIncrementalScheduler` in FastAPI lifespan.
- Produces `NewsService.brief_candidates(mode, as_of, limit)` as a read-only, deterministic interface for the later Daily Investment Brief; it returns only events known by `as_of` and performs no AI call.

- [ ] **Step 1: Write failing API and service tests**

```python
def test_news_list_filters_and_returns_opaque_cursor(client) -> None:
    response = client.get("/api/v1/news/events?importance=critical&scope=holdings&limit=2&mode=demo")
    assert response.status_code == 200
    body = response.json()
    assert body["snapshot"]["universe_source"] == "latest_screening"
    assert all(item["importance"] == "critical" for item in body["items"])
    assert body["next_cursor"] is None or isinstance(body["next_cursor"], str)


def test_news_detail_exposes_sources_versions_and_ai_without_raw_payload(client) -> None:
    body = client.get("/api/v1/news/events/demo-event-sec-v1").json()
    assert body["sources"][0]["url"].startswith("https://")
    assert body["versions"][0]["version"] == 1
    assert "raw_payload" not in json.dumps(body)


def test_manual_refresh_reuses_run_accepted_contract(client) -> None:
    response = client.post("/api/v1/news/refresh", json={"mode": "demo", "providers": ["demo"]})
    assert response.status_code == 202
    run = client.get(f"/api/v1/runs/{response.json()['run_id']}").json()
    assert run["kind"] == "news_refresh" and run["state"] == "succeeded"


def test_status_distinguishes_empty_news_from_unchecked_symbols(client) -> None:
    status = client.get("/api/v1/news/status?mode=demo").json()
    assert status["coverage"]["symbols_checked"] + status["coverage"]["symbols_pending"] == status["coverage"]["universe_count"]
    assert status["sources"][0]["configured"] is not None


def test_brief_candidates_are_point_in_time_and_do_not_trigger_ai(news_service, analyzer) -> None:
    items = news_service.brief_candidates(
        DataMode.DEMO, as_of=datetime(2026, 8, 7, 16, tzinfo=UTC), limit=20
    )
    assert all(item.first_seen_at <= datetime(2026, 8, 7, 16, tzinfo=UTC) for item in items)
    assert analyzer.calls == []
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_service.py backend/tests/api/test_news_endpoints.py backend/tests/integration/test_news_state_exchange.py -q`

Expected: missing service/router/commands.

- [ ] **Step 3: Implement API schemas and endpoints**

Use Pydantic response models for every news endpoint. `GET /events` accepts `mode`, `symbol`, repeated `importance`, repeated `event_type`, `official_only`, `scope=all|holdings|top30`, `ai_state`, `limit=1..100`, and optional cursor. Its response is:

```python
class NewsEventListResponse(BaseModel):
    items: list[NewsEventSummary]
    next_cursor: str | None
    snapshot: NewsSnapshotSummary


class NewsRefreshRequest(BaseModel):
    mode: DataMode
    providers: list[str] | None = None
```

Reject unknown providers with the existing error envelope and code `invalid_news_provider`. `GET /events/{id}` returns newest/current event data, all source links, symbol associations, event-version summaries, and latest AI analysis. `GET /tickers/{symbol}` applies normalized ticker validation and returns a keyset timeline. `/status` returns current market phase, last successful snapshot, next fixed slot, stale age, coverage, all nine source states, and `upcoming_earnings={state,count,items}` derived only from future non-null `event_at` values. When no reliable source supplied future dates, its state is `unavailable` rather than a fabricated zero. `/runs` returns newest first with `limit<=100`.

`POST /refresh` submits `container.news.refresh(...)` through `RunManager` with `kind="news_refresh"`; the operation returns the news ingestion run ID. The news run may be `partial` while the generic background run is `succeeded`, because the requested orchestration completed and `/news/runs` carries source-level truth.

- [ ] **Step 4: Wire providers, demo data, AI, repository, service, and lifespan**

Add `news`, `news_scheduler`, and `news_repository` to `Container`. Build all nine live adapters, preserving unconfigured objects for health display; use only `DemoNewsProvider` for `mode=demo`. During `auto_seed`, create the demo screening before the deterministic demo news run. Start the news scheduler after monitoring and quote startup, and stop it before disposing the database.

Add `news.router` to `ROUTERS`. Keep CORS methods unchanged (`GET`,`POST`) and never expose credentials via the container or schema.

- [ ] **Step 5: Add CLI commands and public state exchange**

```text
us-stock-quant refresh-news --mode live --phase fixed --slot 06:00 [--providers alpaca,sec]
us-stock-quant refresh-news --mode live --phase incremental [--providers sec,gdelt]
us-stock-quant export-news-state --output runtime/news-state.jsonl.gz --public
us-stock-quant import-news-state --input runtime/news-state.jsonl.gz
```

`refresh-news --phase fixed` validates the requested slot against XNYS. A closed-session fixed slot exits zero with a persisted `skipped` run; `non-trading-12:00` skips on trading days. When a first-run live universe is absent and `--bootstrap-live-universe` is explicitly passed, run `refresh_live(years=2)` and create one live screening before news collection.

The gzip JSONL export starts with a manifest `{schema_version,exported_at,public,sha256}` then whitelisted records from news universe, source, event, association, analysis, run, provider-run, and cursor tables. `--public` sets all `is_holding=false`, removes holding-derived importance contributions, recomputes the public importance score/classification, excludes holding-only AI rows and all reviews, and rejects any key matching `secret|token|authorization|position|shares|cost_basis`. Import validates the schema version, record allowlist, line hashes, final archive hash, referential order, and idempotency before one transaction commits.

- [ ] **Step 6: Run API, CLI exchange, and async-run tests**

Run: `backend/.venv/bin/pytest backend/tests/application/test_news_service.py backend/tests/api/test_news_endpoints.py backend/tests/api/test_async_runs.py backend/tests/integration/test_news_state_exchange.py -q`

Expected: all tests pass; repeated import produces no duplicate visible events.

- [ ] **Step 7: Commit**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/news_service.py us-stock-quant/backend/src/us_stock_quant/api/routes/news.py us-stock-quant/backend/src/us_stock_quant/api/schemas.py us-stock-quant/backend/src/us_stock_quant/api/routes/__init__.py us-stock-quant/backend/src/us_stock_quant/application/container.py us-stock-quant/backend/src/us_stock_quant/api/app.py us-stock-quant/backend/src/us_stock_quant/cli.py us-stock-quant/backend/tests/application/test_news_service.py us-stock-quant/backend/tests/api/test_news_endpoints.py us-stock-quant/backend/tests/api/test_async_runs.py us-stock-quant/backend/tests/integration/test_news_state_exchange.py
git commit -m "feat: expose news event services"
```

### Task 12: Add validated frontend contracts, desktop News navigation, and mobile More

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Modify: `frontend/src/app/App.tsx`
- Modify: `frontend/src/app/App.test.tsx`
- Create: `frontend/src/features/more/MorePage.tsx`
- Create: `frontend/src/features/more/MorePage.test.tsx`
- Modify: `frontend/src/styles/global.css`

**Interfaces:**
- Adds TypeScript contracts `NewsEventSummary`, `NewsEventDetail`, `NewsSourceSummary`, `NewsStatus`, `NewsRunSummary`, and `NewsEventPage`.
- Adds validated client methods `newsEvents()`, `newsEvent()`, `tickerNews()`, `newsStatus()`, `newsRuns()`, and `refreshNews()`.
- Desktop destinations become Today, Screening, Portfolio, Research, News, AI. Mobile remains exactly five: Today, Screening, Portfolio, Research, More.

- [ ] **Step 1: Write failing runtime-decoder and navigation tests**

```tsx
it("rejects an unknown news importance at the API boundary", async () => {
  const api = new ApiClient("", fakeFetch({ items: [{ ...eventJson, importance: "urgent" }], next_cursor: null, snapshot }));
  await expect(api.newsEvents({})).rejects.toMatchObject({ code: "invalid_response" });
});

it("shows News on desktop and More instead of AI in the five-item mobile nav", () => {
  render(<App />, { wrapper: ApiWrapper });
  const desktop = screen.getByRole("navigation", { name: "主导航" });
  const mobile = screen.getByRole("navigation", { name: "移动主导航" });
  expect(within(desktop).getByRole("link", { name: "新闻事件" })).toBeVisible();
  expect(within(mobile).getAllByRole("link")).toHaveLength(5);
  expect(within(mobile).getByRole("link", { name: "更多" })).toBeVisible();
  expect(within(mobile).queryByRole("link", { name: "AI 投研" })).not.toBeInTheDocument();
});

it("More links to News and AI research", () => {
  render(<MorePage />);
  expect(screen.getByRole("link", { name: /新闻事件/ })).toHaveAttribute("href", "/news");
  expect(screen.getByRole("link", { name: /AI 投研/ })).toHaveAttribute("href", "/ai-research");
});
```

- [ ] **Step 2: Verify RED**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/app/App.test.tsx src/features/more/MorePage.test.tsx`

Expected: missing contracts, routes, and More page.

- [ ] **Step 3: Add strict news decoders and client methods**

Define enum sets for importance, event type, provider state, run status, and scope. Validate every nested source, symbol, contribution, coverage count, timestamp, nullable field, and array. Do not cast unchecked strings to news unions. `newsEvents(filters, signal)` uses `URLSearchParams`; append repeated importance/type values and always append the current data mode. `refreshNews()` uses the existing accepted-run poller.

```typescript
newsEvents(filters: NewsEventFilters, signal?: AbortSignal): Promise<NewsEventPage>;
newsEvent(id: string, signal?: AbortSignal): Promise<NewsEventDetail>;
tickerNews(symbol: string, cursor?: string, signal?: AbortSignal): Promise<NewsEventPage>;
newsStatus(signal?: AbortSignal): Promise<NewsStatus>;
newsRuns(signal?: AbortSignal): Promise<{ items: NewsRunSummary[] }>;
refreshNews(providers?: string[]): Promise<Run>;
```

- [ ] **Step 4: Split desktop/mobile navigation and implement More**

Create separate `desktopDestinations` and `mobileDestinations`; do not hide links solely with CSS. `/news` and `/ai-research` mark `/more` active on mobile. `MorePage` contains two real navigation rows—News Events and AI Research—with short descriptions and 44px minimum targets. Do not render a disabled Automation placeholder; add it only when that module exists.

Add route rendering for `/news` and `/more` without changing the existing stock-detail grouping. Label mobile navigation `aria-label="移动主导航"`.

- [ ] **Step 5: Run frontend unit and type tests**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/app/App.test.tsx src/features/more/MorePage.test.tsx && npm run typecheck`

Expected: all tests and typecheck pass.

- [ ] **Step 6: Commit**

```bash
git add us-stock-quant/frontend/src/api/contracts.ts us-stock-quant/frontend/src/api/client.ts us-stock-quant/frontend/src/api/client.test.ts us-stock-quant/frontend/src/app/App.tsx us-stock-quant/frontend/src/app/App.test.tsx us-stock-quant/frontend/src/features/more/MorePage.tsx us-stock-quant/frontend/src/features/more/MorePage.test.tsx us-stock-quant/frontend/src/styles/global.css
git commit -m "feat: add news and more navigation"
```

### Task 13: Build the Apple-style event-first News page and TradingAgents handoff

**Files:**
- Create: `frontend/src/features/news/NewsPage.tsx`
- Create: `frontend/src/features/news/NewsEventCard.tsx`
- Create: `frontend/src/features/news/NewsEventDetail.tsx`
- Create: `frontend/src/features/news/NewsFilters.tsx`
- Create: `frontend/src/features/news/NewsStatusRail.tsx`
- Create: `frontend/src/features/news/NewsPage.test.tsx`
- Create: `frontend/src/styles/news.css`
- Modify: `frontend/src/app/App.tsx`
- Modify: `frontend/src/features/ai-research/AiResearchPage.tsx`
- Modify: `frontend/src/features/ai-research/AiResearchPage.test.tsx`

**Interfaces:**
- Produces the confirmed desktop event-first two-column layout and mobile single-column order.
- Produces filters `需要关注`, `持仓`, `候选股`, `官方公告`, `财报`, and `全部事件`.
- Produces a real `用 AI 深度分析` link that pre-fills TradingAgents through `/ai-research?symbol=TICKER`.

- [ ] **Step 1: Write failing page behavior and responsive-content tests**

```tsx
it("orders attention events first and renders auditable status", async () => {
  render(<NewsPage />);
  expect(await screen.findByRole("heading", { name: "新闻与事件" })).toBeVisible();
  expect(screen.getByText(/最近成功快照/)).toBeVisible();
  const cards = await screen.findAllByTestId("news-event-card");
  expect(cards[0]).toHaveTextContent("重大");
  expect(cards[0]).toHaveTextContent("官方");
});

it("filters holdings without treating zero news as missing coverage", async () => {
  render(<NewsPage />);
  await userEvent.click(await screen.findByRole("button", { name: "持仓" }));
  expect(screen.getByText(/已检查/)).toBeVisible();
  expect(screen.queryByText("来源失败")).not.toBeInTheDocument();
});

it("opens event detail with sources, versions, reasons, and AI", async () => {
  render(<NewsPage />);
  await userEvent.click((await screen.findAllByRole("button", { name: /查看事件详情/ }))[0]);
  const dialog = await screen.findByRole("dialog", { name: /事件详情/ });
  expect(within(dialog).getByRole("heading", { name: "原始来源" })).toBeVisible();
  expect(within(dialog).getByText(/重要性依据/)).toBeVisible();
  expect(within(dialog).getByRole("link", { name: /AI 深度分析/ })).toHaveAttribute(
    "href", expect.stringMatching(/^\/ai-research\?symbol=/)
  );
});

it("reads the symbol query into TradingAgents without auto-running", () => {
  window.history.replaceState({}, "", "/ai-research?symbol=NVDA");
  render(<AiResearchPage />);
  expect(screen.getByLabelText("股票代码")).toHaveValue("NVDA");
  expect(api.startAiResearch).not.toHaveBeenCalled();
});
```

- [ ] **Step 2: Verify RED**

Run: `cd frontend && npm test -- --run src/features/news/NewsPage.test.tsx src/features/ai-research/AiResearchPage.test.tsx`

Expected: news components are missing and AI page ignores the query.

- [ ] **Step 3: Implement loading, filtering, empty, stale, partial, and detail states**

Fetch status and first event page concurrently with independent abort handling. Keep the last successful list visible during filter reload. Render explicit states for loading, no matching news, partial providers, stale snapshot, no universe, and total failure. “No matching news” must still show coverage counts; only unchecked symbols or provider failures use a coverage warning.

Cards show importance, official/corroborated/conflict/review badges, headline, short excerpt, affected tickers, event type, real published time, first-discovered time, source count, and importance reasons. A detail sheet/dialog fetches only after user activation and renders all links with source attribution, versions, AI version/model/time, and uncertainty. External links use `target="_blank" rel="noreferrer"`.

- [ ] **Step 4: Implement the confirmed information hierarchy**

Desktop order:

1. compact market phase / last snapshot / next slot / aggregate source state strip;
2. six-filter segmented control;
3. left event timeline (roughly 2fr) and right decision rail (roughly 1fr);
4. rail cards for holdings affected, Top 30 affected, upcoming earnings, universe coverage, and source health.

Mobile order below 760px:

1. critical/high events;
2. full timeline;
3. affected holdings/candidates;
4. collapsed source health disclosure.

Use existing tokens, system font, restrained blue accent, semantic positive/warning/negative colors, hairline borders, layered but low-contrast surfaces, 44px targets, and `prefers-reduced-motion`. No horizontal scroll at 390px. Do not add fake charts or decorative market numbers.

- [ ] **Step 5: Implement pagination, manual refresh, and AI handoff**

`加载更多` appends by keyset cursor and preserves filters. Manual refresh is disabled while its generic run is active and, after success, reloads status/events; a partial news run is shown from `/news/status` rather than mislabeled as full success. The first high-confidence affected symbol produces `/ai-research?symbol=<encoded ticker>`; the AI page initializes its input from a validated `[A-Za-z0-9.-]{1,16}` query and never starts automatically.

- [ ] **Step 6: Run frontend tests, typecheck, and build**

Run: `cd frontend && npm test -- --run src/features/news/NewsPage.test.tsx src/features/ai-research/AiResearchPage.test.tsx src/app/App.test.tsx && npm run typecheck && npm run build`

Expected: all tests, typecheck, and production build pass.

- [ ] **Step 7: Commit**

```bash
git add us-stock-quant/frontend/src/features/news/NewsPage.tsx us-stock-quant/frontend/src/features/news/NewsEventCard.tsx us-stock-quant/frontend/src/features/news/NewsEventDetail.tsx us-stock-quant/frontend/src/features/news/NewsFilters.tsx us-stock-quant/frontend/src/features/news/NewsStatusRail.tsx us-stock-quant/frontend/src/features/news/NewsPage.test.tsx us-stock-quant/frontend/src/styles/news.css us-stock-quant/frontend/src/app/App.tsx us-stock-quant/frontend/src/features/ai-research/AiResearchPage.tsx us-stock-quant/frontend/src/features/ai-research/AiResearchPage.test.tsx
git commit -m "feat: build news event center UI"
```

### Task 14: Add fixed GitHub Actions snapshots with sanitized cross-run state

**Files:**
- Create: `.github/workflows/news-refresh.yml`
- Create: `scripts/restore_news_state.py`
- Create: `backend/tests/scripts/test_restore_news_state.py`
- Modify: `scripts/verify-no-secret.mjs`
- Modify: `scripts/verify-no-secret.test.mjs`

**Interfaces:**
- Produces nine timezone-aware schedule triggers: eight weekday market slots and one daily non-trading candidate.
- Restores the newest non-expired `northstar-news-state-*` artifact from an earlier successful run, excluding the current run.
- Uploads `news-state.jsonl.gz` and `news-report.json` only, with 30-day retention.

- [ ] **Step 1: Write failing artifact-selection and archive-safety tests**

```python
def test_selects_newest_completed_artifact_before_current_run() -> None:
    selected = select_artifact(
        artifacts=[
            artifact(3, "northstar-news-state-103", run_id=103, created="2026-08-07T12:00:00Z"),
            artifact(2, "northstar-news-state-102", run_id=102, created="2026-08-07T11:00:00Z"),
        ],
        current_run_id=103,
    )
    assert selected.id == 2


def test_extract_rejects_zip_slip_and_unexpected_files(tmp_path: Path) -> None:
    archive = zip_bytes({"../quant.sqlite3": b"private"})
    with pytest.raises(ValueError, match="unsafe artifact"):
        extract_news_state(archive, tmp_path)


def test_no_previous_artifact_is_a_clean_bootstrap(tmp_path: Path) -> None:
    assert restore_latest_news_state(api=empty_api(), output_dir=tmp_path) is None
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/pytest backend/tests/scripts/test_restore_news_state.py -q`

Expected: restore script is missing.

- [ ] **Step 3: Implement safe artifact restoration**

The script accepts `--repository owner/repo`, `--token-env GITHUB_TOKEN`, `--current-run-id`, and `--output`. Query GitHub's Actions artifacts REST endpoint with `per_page=100`, follow pagination, retain only non-expired names beginning `northstar-news-state-`, exclude the current run, and choose greatest `created_at` then ID. Download through the advertised archive URL with authorization. Extract only `news-state.jsonl.gz` after checking the zip member is a basename, uncompressed size is at most 100 MiB, and CRC succeeds. Print only `restored`, `bootstrap`, or a safe failure category—never URLs, headers, tokens, or artifact content.

- [ ] **Step 4: Implement the exact timezone-aware workflow**

```yaml
name: News refresh

on:
  workflow_dispatch:
    inputs:
      slot:
        description: Fixed slot or incremental
        required: true
        default: incremental
        type: choice
        options:
          - incremental
          - "06:00"
          - "07:30"
          - "08:45"
          - "09:45"
          - "11:30"
          - "14:00"
          - "16:15"
          - "20:00"
          - non-trading-12:00
  schedule:
    - cron: "0 6 * * 1-5"
      timezone: America/New_York
    - cron: "30 7 * * 1-5"
      timezone: America/New_York
    - cron: "45 8 * * 1-5"
      timezone: America/New_York
    - cron: "45 9 * * 1-5"
      timezone: America/New_York
    - cron: "30 11 * * 1-5"
      timezone: America/New_York
    - cron: "0 14 * * 1-5"
      timezone: America/New_York
    - cron: "15 16 * * 1-5"
      timezone: America/New_York
    - cron: "0 20 * * 1-5"
      timezone: America/New_York
    - cron: "0 12 * * *"
      timezone: America/New_York

permissions:
  contents: read
  actions: read

concurrency:
  group: northstar-news-refresh
  cancel-in-progress: false

jobs:
  refresh:
    runs-on: ubuntu-latest
    timeout-minutes: 45
    env:
      ALPACA_API_KEY: ${{ secrets.ALPACA_API_KEY }}
      ALPACA_SECRET_KEY: ${{ secrets.ALPACA_SECRET_KEY }}
      SEC_USER_AGENT: ${{ secrets.SEC_USER_AGENT }}
      FINNHUB_API_KEY: ${{ secrets.FINNHUB_API_KEY }}
      MARKETAUX_API_TOKEN: ${{ secrets.MARKETAUX_API_TOKEN }}
      ALPHA_VANTAGE_API_KEY: ${{ secrets.ALPHA_VANTAGE_API_KEY }}
      NEWS_AI_BASE_URL: ${{ secrets.NEWS_AI_BASE_URL }}
      NEWS_AI_API_KEY: ${{ secrets.NEWS_AI_API_KEY }}
      NEWS_AI_MODEL: ${{ secrets.NEWS_AI_MODEL }}
      GITHUB_TOKEN: ${{ github.token }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip
      - name: Install application
        run: python -m pip install -e backend
      - name: Resolve intended slot
        id: slot
        shell: bash
        run: |
          set -euo pipefail
          if [[ "${{ github.event_name }}" == "workflow_dispatch" ]]; then
            slot="${{ inputs.slot }}"
          else
            case "${{ github.event.schedule }}" in
              "0 6 * * 1-5") slot="06:00" ;;
              "30 7 * * 1-5") slot="07:30" ;;
              "45 8 * * 1-5") slot="08:45" ;;
              "45 9 * * 1-5") slot="09:45" ;;
              "30 11 * * 1-5") slot="11:30" ;;
              "0 14 * * 1-5") slot="14:00" ;;
              "15 16 * * 1-5") slot="16:15" ;;
              "0 20 * * 1-5") slot="20:00" ;;
              "0 12 * * *") slot="non-trading-12:00" ;;
              *) exit 64 ;;
            esac
          fi
          phase="fixed"
          if [[ "$slot" == "incremental" ]]; then phase="incremental"; fi
          echo "slot=$slot" >> "$GITHUB_OUTPUT"
          echo "phase=$phase" >> "$GITHUB_OUTPUT"
      - name: Upgrade local schema
        run: python -m us_stock_quant.cli --runtime runtime db-upgrade
      - name: Restore latest sanitized state
        run: >-
          python scripts/restore_news_state.py
          --repository "${{ github.repository }}"
          --token-env GITHUB_TOKEN
          --current-run-id "${{ github.run_id }}"
          --output runtime
      - name: Import previous state
        shell: bash
        run: |
          set -euo pipefail
          if [[ -f runtime/news-state.jsonl.gz ]]; then
            python -m us_stock_quant.cli --runtime runtime import-news-state --input runtime/news-state.jsonl.gz
          fi
      - name: Refresh news
        shell: bash
        run: |
          set -euo pipefail
          if [[ "${{ steps.slot.outputs.phase }}" == "incremental" ]]; then
            python -m us_stock_quant.cli --runtime runtime refresh-news --mode live --phase incremental --bootstrap-live-universe > runtime/news-report.json
          else
            python -m us_stock_quant.cli --runtime runtime refresh-news --mode live --phase fixed --slot "${{ steps.slot.outputs.slot }}" --bootstrap-live-universe > runtime/news-report.json
          fi
      - name: Export sanitized state
        run: >-
          python -m us_stock_quant.cli --runtime runtime export-news-state
          --output runtime/news-state.jsonl.gz --public
      - name: Verify no secrets
        run: node scripts/verify-no-secret.mjs
      - name: Upload sanitized state
        uses: actions/upload-artifact@v4
        with:
          name: northstar-news-state-${{ github.run_id }}
          path: runtime/news-state.jsonl.gz
          if-no-files-found: error
          retention-days: 30
      - name: Upload safe run report
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: northstar-news-report-${{ github.run_id }}
          path: runtime/news-report.json
          if-no-files-found: ignore
          retention-days: 30
```

Map `github.event.schedule` exactly to its slot string; map the daily noon cron to `non-trading-12:00`. `workflow_dispatch` uses the input. Set up Python 3.12, install `backend`, run `db-upgrade`, restore/import prior state if present, and when no live universe exists run exactly one `refresh-live --years 2` bootstrap. Then run `refresh-news --mode live --phase fixed --slot "$SLOT"`, or phase incremental for that manual input, export with `--public`, run the secret scan, and upload only the two whitelisted artifacts. Use `if: always()` for the safe report but upload state only after successful export.

Pass secrets by environment names only: Alpaca, SEC User-Agent, Finnhub, Marketaux, Alpha Vantage, and optional News AI. Never use `set -x`; write no environment dump. Set artifact retention to 30 days. The workflow file lives under `us-stock-quant/.github/workflows` in the parent checkout and becomes active at repository root when this subproject is pushed to its standalone `us-stock-quant` remote.

- [ ] **Step 5: Extend secret/path scanning to artifacts and workflow logs**

Add tests that reject committed `news-state.jsonl.gz`, `news-report.json`, `quant.sqlite3`, `.env`, Authorization headers, URL credential query parameters, and shell environment dumps. Permit only `.env.example` names and fixture placeholders. The workflow must call `node scripts/verify-no-secret.mjs` before artifact upload.

- [ ] **Step 6: Run workflow unit checks and YAML parse**

Run: `backend/.venv/bin/pytest backend/tests/scripts/test_restore_news_state.py -q && node scripts/verify-no-secret.test.mjs && node scripts/verify-no-secret.mjs && ruby -e 'require "yaml"; YAML.load_file(".github/workflows/news-refresh.yml", aliases: true); puts "workflow yaml ok"'`

Expected: restore tests and scans pass; YAML prints `workflow yaml ok`.

- [ ] **Step 7: Commit**

```bash
git add us-stock-quant/.github/workflows/news-refresh.yml us-stock-quant/scripts/restore_news_state.py us-stock-quant/backend/tests/scripts/test_restore_news_state.py us-stock-quant/scripts/verify-no-secret.mjs us-stock-quant/scripts/verify-no-secret.test.mjs
git commit -m "feat: automate news snapshots"
```

### Task 15: Complete cross-layer acceptance, browser QA, documentation, and final verification

**Files:**
- Modify: `frontend/e2e/demo-workflow.spec.ts`
- Create: `frontend/e2e/news-event-center.spec.ts`
- Create: `backend/tests/integration/test_news_event_center.py`
- Modify: `docs/architecture.md`
- Modify: `docs/operations.md`
- Modify: `docs/data-methodology.md`
- Modify: `README.md`

**Interfaces:**
- Provides executable acceptance coverage for offline demo, partial sources, mobile More navigation, responsive ordering, and quant isolation.
- Documents provider limits/configuration, local versus Actions persistence, licensing, AI boundaries, operations, and troubleshooting.

- [ ] **Step 1: Write failing integration and browser acceptance tests**

```python
def test_news_pipeline_does_not_change_quant_outputs(container) -> None:
    before = container.screenings.latest(DataMode.DEMO)
    news_run = container.news.refresh(DataMode.DEMO, providers=("demo",))
    after = container.screenings.latest(DataMode.DEMO)
    assert news_run.status in {NewsRunStatus.SUCCEEDED, NewsRunStatus.PARTIAL}
    assert before["id"] == after["id"]
    assert before["rows"] == after["rows"]


def test_three_source_failures_preserve_previous_events(container, failing_registry) -> None:
    previous = container.news.events(mode=DataMode.DEMO, limit=100).items
    result = container.news.refresh(DataMode.LIVE, providers=("sec", "gdelt", "yahoo"))
    assert result.status is NewsRunStatus.FAILED
    assert container.news.events(mode=DataMode.DEMO, limit=100).items == previous
```

```typescript
test("desktop News and mobile More expose the same event data", async ({ page }) => {
  await page.goto("/news");
  await expect(page.getByRole("heading", { name: "新闻与事件" })).toBeVisible();
  await expect(page.getByTestId("news-event-card")).toHaveCount(6);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole("navigation", { name: "移动主导航" }).getByRole("link")).toHaveCount(5);
  const hasNoHorizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth <= document.documentElement.clientWidth,
  );
  expect(hasNoHorizontalOverflow).toBe(true);
  await page.getByRole("link", { name: "更多" }).click();
  await page.getByRole("link", { name: /新闻事件/ }).click();
  await expect(page.getByRole("heading", { name: "新闻与事件" })).toBeVisible();
});
```

- [ ] **Step 2: Verify RED before completing fixtures/wiring**

Run: `backend/.venv/bin/pytest backend/tests/integration/test_news_event_center.py -q && cd frontend && npm run e2e -- --grep "News and Event Center"`

Expected: at least one acceptance assertion fails until all prior tasks are integrated.

- [ ] **Step 3: Complete documentation with truthful operating boundaries**

Document:

- exact nine-source purpose, required environment names, and runtime capability states;
- eight trading-day slots plus non-trading noon and the online cadence;
- Marketaux/Alpha/SEC internal limits and manual-refresh behavior;
- what counts as checked coverage versus valid zero-news results;
- event clustering/versioning, low-confidence quarantine, deterministic importance weights, and AI eligibility;
- local SQLite history versus GitHub's sanitized 30-day artifact chain, including the lack of automatic laptop/iPhone synchronization;
- source attribution, excerpt-only storage, personal-research licensing, and the re-review required before client/private-fund redistribution;
- recovery from `partial`, expired artifacts, denied Alpaca entitlement, malformed AI JSON, and first-run live-universe bootstrap;
- explicit statement that News/AI cannot modify quant factors, ranking, portfolio, signals, or orders.

- [ ] **Step 4: Run the entire backend and frontend verification suite**

Run: `make verify`

Expected: backend pytest, frontend Vitest, Ruff, TypeScript, and production build all pass.

- [ ] **Step 5: Run full browser and security verification**

Run: `make e2e && node scripts/verify-no-secret.mjs && git diff --check`

Expected: desktop and 390px browser workflows pass; secret scan and whitespace check pass.

- [ ] **Step 6: Inspect implementation scope and forbidden coupling**

Run: `rg -n "TODO|FIXME|raw_payload|article_body|quant_score|total_score|target_weight|create_order|submit_order" backend/src/us_stock_quant frontend/src .github scripts`

Expected: no placeholder or full-body storage hits. Any existing quant-field definitions are read-only and have no write path from `news_*` modules. Review every match before continuing.

- [ ] **Step 7: Perform manual browser QA**

Start API and frontend, then verify `/news` at 1440×1000 and 390×844: navigation, fixed header, loading, demo event ordering, filters, detail dialog, source links, status rail/collapse, manual refresh, More route, TradingAgents ticker prefill, keyboard focus, reduced motion, no clipped content, and no horizontal scrolling. Inspect Network responses to confirm no raw payload, article body, key, token, or private holding data is exposed.

- [ ] **Step 8: Commit final acceptance and docs**

```bash
git add us-stock-quant/frontend/e2e/demo-workflow.spec.ts us-stock-quant/frontend/e2e/news-event-center.spec.ts us-stock-quant/backend/tests/integration/test_news_event_center.py us-stock-quant/docs/architecture.md us-stock-quant/docs/operations.md us-stock-quant/docs/data-methodology.md us-stock-quant/README.md
git commit -m "docs: complete news center operations"
```

- [ ] **Step 9: Final clean-scope check**

Run: `git status --short && git log --oneline -15`

Expected: only the user's unrelated parent-worktree changes remain unstaged; the News and Event Center is represented by small task commits with no uncommitted project changes.

---

## Completion Gate

Do not declare this plan complete until all of the following are true:

- [ ] All nine live source adapters have fixture-based contract tests and truthful `configured/healthy/degraded/unavailable/unconfigured` behavior.
- [ ] Demo mode shows six deterministic events without network access.
- [ ] The latest full screening universe or an explicitly labeled previous successful universe is persisted with accurate coverage.
- [ ] Duplicate provider IDs, canonical URLs, and fuzzy cross-source reprints do not create duplicate visible events.
- [ ] Deterministic importance contributions are visible and never enter quant scoring records.
- [ ] AI-off, AI-timeout, and invalid-AI-schema paths leave base events fully usable.
- [ ] API filters, pagination, detail, ticker timeline, status, runs, and manual refresh pass contract tests.
- [ ] Desktop News navigation and the five-item mobile More flow pass at 390px without overflow.
- [ ] Fixed ET snapshots preserve wall-clock times across DST and skip correctly using XNYS sessions.
- [ ] Actions artifacts contain sanitized news state/reports only and restore idempotently across runs.
- [ ] `make verify`, `make e2e`, the secret scan, and `git diff --check` pass.
