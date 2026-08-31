# Free Licensed Data Authority Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the remaining Massive/Cboe/FRED/Yahoo formal dependencies with a resumable, user-attested Alpaca + Twelve Data + SEC + Nasdaq + U.S. Treasury + Wikimedia authority that can drive real factors, backtests and manual decisions without Demo fallback.

**Architecture:** Preserve the existing immutable v1 authority manifests for historical decisions, then add v2 source receipts, bootstrap tasks, credit ledgers, reconciliation evidence and readiness state. Provider adapters capture source bytes and normalized hashes; a resumable bootstrap service fills evidence under free API-credit limits; `DailySnapshotCoordinator` promotes only complete v2 manifests while keeping the previous active snapshot readable.

**Tech Stack:** Python 3.12, dataclasses, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, pandas, NumPy, httpx, SQLite, pytest, Ruff, React 19, TypeScript 7, Vitest, Playwright.

## Global Constraints

- Python remains `>=3.12,<3.13`; do not introduce a second Python runtime.
- Formal refresh uses completed U.S. trading sessions and never requires paid real-time SIP.
- Alpaca historical SIP is the primary daily-bar authority; Twelve Data is the independent secondary authority.
- Twelve Data Basic is budgeted in API credits: 8 credits/minute and 800 credits/day by default; endpoint cost and provider response metadata override the default.
- Massive, Cboe and FRED must not appear in a new formal authority manifest.
- SPY RV20 is a 20-session annualized realized volatility with a 252-session rolling percentile; it must never be named or stored as VIX.
- Treasury inputs are official 3M and 10Y Daily Treasury Par Yield Curve values.
- S&P 500 membership is bound to a MediaWiki revision, timestamp, checksum, attribution and CC BY-SA license; unverified continuity fails closed.
- User holdings outside the fixed 60-stock research universe enter the formal data, SEC, news and today-decision queues without changing the fixed-60 definition.
- Raw bytes are stored only when the active grant includes `raw_storage`; derived values are stored only when it includes `derived_storage`.
- No service may create a license attestation on the user's behalf; every required dataset needs an explicit `confirmed: true` request bound to the captured terms checksum.
- `license_missing`, `reauthorization_required`, `rate_limited`, `bootstrap_in_progress`, `provider_unavailable`, `schema_changed`, `evidence_mismatch` and `point_in_time_incomplete` are distinct states.
- Provider failure, bootstrap progress and licensing state must never trigger Demo data, neutral fabricated values or silent provider substitution.
- A failed new bootstrap must not replace or delete the last qualified active manifest.
- A single-symbol mismatch blocks only that symbol; it must not invalidate unrelated qualified symbols.
- The product remains manual-execution only and must not call a broker order endpoint.
- Secrets must not enter logs, exceptions, manifests, API responses, fixtures, screenshots or Git history.
- The seven currently modified news/operations files predate this plan. Re-run their focused tests and commit them separately before Task 1; never mix them into a data-authority commit.

## Execution Preflight

Before Task 1, isolate the existing verified fixes:

```bash
python -m pytest \
  backend/tests/api/test_operations_endpoints.py \
  backend/tests/application/test_today_decision.py \
  backend/tests/infrastructure/test_news_repositories.py -q
git diff --check
git add \
  backend/src/us_stock_quant/api/schemas.py \
  backend/src/us_stock_quant/application/holding_decisions.py \
  backend/src/us_stock_quant/application/services.py \
  backend/src/us_stock_quant/infrastructure/news_repositories.py \
  backend/tests/api/test_operations_endpoints.py \
  backend/tests/application/test_today_decision.py \
  backend/tests/infrastructure/test_news_repositories.py
git commit -m "fix: batch today news evidence and align operation phases"
```

Expected: the three focused files pass, `git diff --check` is silent, and the commit contains exactly the seven listed files. If the Python environment is absent, first run `python3.12 -m venv backend/.venv && backend/.venv/bin/python -m pip install -e 'backend[dev]'`, then replace `python` with `backend/.venv/bin/python` in backend commands.

## File Structure

### New files

- `backend/src/us_stock_quant/domain/data_bootstrap.py` — reason codes, immutable receipts, bootstrap task/progress and v2 readiness contracts.
- `backend/src/us_stock_quant/application/data_authority_onboarding.py` — fixed seven-dataset catalog and explicit confirmation workflow.
- `backend/src/us_stock_quant/application/data_bootstrap.py` — persistent priority queue, credit-aware execution and restart recovery.
- `backend/src/us_stock_quant/infrastructure/data_bootstrap_repositories.py` — receipt, task and credit-ledger persistence.
- `backend/src/us_stock_quant/infrastructure/data_bootstrap_schema_v0023.py` — v0023 parity and trigger audit.
- `backend/src/us_stock_quant/infrastructure/terms_document_store.py` — captures official terms bytes, checksum and retrieval time without logging content.
- `backend/src/us_stock_quant/infrastructure/twelve_data_history_provider.py` — `time_series` daily raw and split-adjusted evidence.
- `backend/src/us_stock_quant/infrastructure/wikimedia_sp500_provider.py` — revision-pinned current components, changes and historical anchors.
- `backend/alembic/versions/20260828_0023_free_data_authority.py` — receipt, task and credit-ledger migration.
- `backend/tests/domain/test_data_bootstrap.py`
- `backend/tests/application/test_data_authority_onboarding.py`
- `backend/tests/application/test_data_bootstrap.py`
- `backend/tests/infrastructure/test_data_bootstrap_migration.py`
- `backend/tests/infrastructure/test_data_bootstrap_repositories.py`
- `backend/tests/infrastructure/test_terms_document_store.py`
- `backend/tests/infrastructure/test_twelve_data_history_provider.py`
- `backend/tests/infrastructure/test_wikimedia_sp500_provider.py`
- `frontend/src/features/more/DataAuthorityPanel.tsx`
- `frontend/src/features/more/DataAuthorityPanel.test.tsx`
- `frontend/src/components/AuthorityStatusBanner.tsx`
- `frontend/src/components/AuthorityStatusBanner.test.tsx`
- `frontend/e2e/data-authority.spec.ts`

### Existing files to modify

- `backend/src/us_stock_quant/domain/data_authority.py` — add v2 manifest creation while preserving v1 verification.
- `backend/src/us_stock_quant/domain/market_evidence.py` — admit Twelve Data receipts and Alpaca-primary company-action support states.
- `backend/src/us_stock_quant/domain/market_regime.py` — replace VIX inputs with RV20 and its rolling percentile.
- `backend/src/us_stock_quant/application/authoritative_market_data.py` — use Twelve Data instead of Massive and remove Cboe index capture.
- `backend/src/us_stock_quant/application/corporate_action_evidence.py` — Alpaca primary, Twelve split check, SEC/Nasdaq support.
- `backend/src/us_stock_quant/application/data_coordinator.py` — compose the seven allowed sources and v2 manifest.
- `backend/src/us_stock_quant/application/operations.py` — add bootstrap phase and reason-specific partial outcomes.
- `backend/src/us_stock_quant/application/provider_health.py` — expose allowed formal roles and credit progress.
- `backend/src/us_stock_quant/application/services.py` — market RV20 output and authority status without requiring an active snapshot.
- `backend/src/us_stock_quant/infrastructure/data_authority_repositories.py` — read/write v1 and v2 manifests.
- `backend/src/us_stock_quant/infrastructure/holding_data_provider.py` — replace Yahoo/Massive history with formal Alpaca/Twelve data.
- `backend/src/us_stock_quant/infrastructure/orm.py` — add v0023 ORM rows.
- `backend/src/us_stock_quant/infrastructure/database.py` — initialize and audit v0023.
- `backend/src/us_stock_quant/infrastructure/schema_revision.py` — advance to `20260828_0023`.
- `backend/src/us_stock_quant/infrastructure/settings.py` — remove Massive from formal configuration status while retaining its optional legacy key.
- `backend/src/us_stock_quant/application/container.py` — wire the new providers, stores and services.
- `backend/src/us_stock_quant/api/schemas.py` — strict requirement, confirmation, progress and status schemas.
- `backend/src/us_stock_quant/api/routes/providers.py` — requirements refresh/confirm/status endpoints.
- `backend/src/us_stock_quant/api/routes/operations.py` — source-neutral corporate-action and bootstrap status.
- `backend/src/us_stock_quant/api/routes/system.py` — return bootstrap status even before the first active snapshot.
- `backend/tests/authority_fixtures.py` — seven-source v2 fixtures.
- `backend/tests/application/test_authoritative_market_data.py`
- `backend/tests/application/test_corporate_action_evidence.py`
- `backend/tests/application/test_data_coordinator.py`
- `backend/tests/application/test_historical_universe_wiring.py`
- `backend/tests/application/test_provider_health.py`
- `backend/tests/application/test_services.py`
- `backend/tests/domain/test_market_regime.py`
- `backend/tests/infrastructure/test_holding_data_provider.py`
- `backend/tests/integration/test_live_data_authority.py`
- `backend/tests/integration/test_official_provider_smoke.py`
- `backend/tests/scripts/test_verify_live_data_authority.py`
- `scripts/verify-live-data-authority.py`
- `frontend/src/api/contracts.ts`
- `frontend/src/api/client.ts`
- `frontend/src/api/client.test.ts`
- `frontend/src/app/App.tsx`
- `frontend/src/app/App.test.tsx`
- `frontend/src/components/DataStatusBanner.tsx`
- `frontend/src/components/ProviderHealthPanel.tsx`
- `frontend/src/features/more/MorePage.tsx`
- `frontend/src/features/more/OperationsStatusPanel.tsx`
- `frontend/src/features/today/TodayPage.tsx`
- `frontend/src/features/today/TodayPage.test.tsx`
- `docs/operations.md`
- `.github/workflows/ci.yml`

---

### Task 1: Define v2 receipt, bootstrap and readiness contracts

**Files:**
- Create: `backend/src/us_stock_quant/domain/data_bootstrap.py`
- Modify: `backend/src/us_stock_quant/domain/data_authority.py`
- Test: `backend/tests/domain/test_data_bootstrap.py`
- Test: `backend/tests/domain/test_data_authority.py`

**Interfaces:**
- Produces: `AuthorityReasonCode`, `SourceReceipt.create`, `BootstrapTask.create`, `BootstrapProgress.create`, `AuthorityReadiness.create`, `DataAuthorityManifest.create_v2`.
- Consumers: Tasks 2, 3, 4, 8 and 9.

- [ ] **Step 1: Write failing canonicalization and fail-closed tests**

```python
from datetime import UTC, date, datetime

import pytest

from us_stock_quant.domain.data_bootstrap import (
    AuthorityReadiness,
    BootstrapTask,
    SourceReceipt,
)

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)


def test_receipt_and_task_are_content_addressed_and_do_not_expose_secrets() -> None:
    task = BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol="INTC",
        start=date(2016, 8, 28),
        end=date(2026, 8, 27),
        parameters={"adjust": "none", "interval": "1day"},
        priority=0,
        credit_cost=1,
        created_at=NOW,
    )
    receipt = SourceReceipt.create(
        task=task,
        received_at=NOW,
        available_at=NOW,
        raw_sha256="a" * 64,
        normalized_sha256="b" * 64,
        parser_version="twelve-daily-v1",
        license_ref="c" * 64,
        row_count=2518,
    )

    assert len(task.request_checksum) == 64
    assert receipt.request_checksum == task.request_checksum
    assert "apikey" not in repr(task).lower()
    assert receipt.coverage_start == date(2016, 8, 28)


def test_readiness_rejects_ready_with_blocking_reasons() -> None:
    with pytest.raises(ValueError, match="readiness"):
        AuthorityReadiness.create(
            state="ready",
            eligible_symbols=("INTC",),
            blocked_symbols=(("AAPL", "evidence_mismatch"),),
            completed=1,
            total=2,
            next_retry_at=None,
        )
```

- [ ] **Step 2: Run the tests and verify RED**

Run: `python -m pytest backend/tests/domain/test_data_bootstrap.py -q`

Expected: FAIL during collection with `ModuleNotFoundError: us_stock_quant.domain.data_bootstrap`.

- [ ] **Step 3: Implement the strict domain contracts**

```python
AuthorityReasonCode = Literal[
    "license_missing", "reauthorization_required", "rate_limited",
    "bootstrap_in_progress", "provider_unavailable", "schema_changed",
    "evidence_mismatch", "point_in_time_incomplete",
]
BootstrapState = Literal[
    "queued", "fetching_primary", "fetching_secondary", "reconciling",
    "ready", "rate_limited", "retryable_failed", "blocked",
]

@dataclass(frozen=True, slots=True)
class BootstrapTask:
    id: str
    provider: str
    dataset: str
    symbol: str
    start: date
    end: date
    parameters: Mapping[str, str]
    priority: int
    credit_cost: int
    request_checksum: str
    created_at: datetime

    @classmethod
    def create(cls, *, provider: str, dataset: str, symbol: str, start: date,
               end: date, parameters: Mapping[str, str], priority: int,
               credit_cost: int, created_at: datetime) -> "BootstrapTask":
        payload = {
            "provider": _identifier(provider), "dataset": _identifier(dataset),
            "symbol": _symbol(symbol), "start": start, "end": end,
            "parameters": dict(sorted(parameters.items())),
            "parser_contract": "free-authority-v1",
        }
        checksum = canonical_checksum(payload)
        return cls(checksum, provider, dataset, payload["symbol"], start, end,
                   MappingProxyType(payload["parameters"]), priority, credit_cost,
                   checksum, _aware(created_at))
```

Add these exact companion fields and factories in `data_bootstrap.py`:

```python
@dataclass(frozen=True, slots=True)
class SourceReceipt:
    id: str
    provider: str
    dataset: str
    symbol: str
    request_checksum: str
    received_at: datetime
    available_at: datetime
    coverage_start: date
    coverage_end: date
    raw_sha256: str
    normalized_sha256: str
    parser_version: str
    license_ref: str
    row_count: int
    checksum: str

@dataclass(frozen=True, slots=True)
class ReconciliationEvidence:
    primary_receipt_id: str
    secondary_receipt_id: str
    fields: tuple[str, ...]
    tolerance: Mapping[str, float]
    maxima: Mapping[str, float]
    outcome: Literal["passed", "evidence_mismatch"]
    checksum: str

@dataclass(frozen=True, slots=True)
class UniverseSnapshotEvidence:
    as_of: date
    source_revision: str
    revision_timestamp: datetime
    members_sha256: str
    attribution: str
    license_url: str
    reconstruction_version: str
    checksum: str

@dataclass(frozen=True, slots=True)
class AuthorityReadiness:
    state: Literal["ready", "partial", "blocked", "bootstrap_in_progress"]
    eligible_symbols: tuple[str, ...]
    blocked_symbols: tuple[tuple[str, AuthorityReasonCode], ...]
    completed: int
    total: int
    next_retry_at: datetime | None
    checksum: str

@dataclass(frozen=True, slots=True)
class BootstrapProgress:
    completed: int
    total: int
    next_retry_at: datetime | None
    blocking_reasons: tuple[AuthorityReasonCode, ...]
    checksum: str
```

Every factory validates timezone awareness, closed Literal sets, SHA-256 fields and positive row counts, then includes every field in a canonical checksum. Extend `DataAuthorityManifest` with optional `receipts`, `reconciliations`, `universe`, `readiness` and `parent_manifest_id` fields. `create(...)` continues to emit byte-for-byte compatible schema v1 checksums; `create_v2(...)` requires nonempty sources and receipts, checks each receipt's `license_ref` against a source grant, emits schema version 2 and binds all companion checksums.

- [ ] **Step 4: Run focused tests and Ruff**

Run: `python -m pytest backend/tests/domain/test_data_bootstrap.py backend/tests/domain/test_data_authority.py -q && python -m ruff check backend/src/us_stock_quant/domain/data_bootstrap.py backend/src/us_stock_quant/domain/data_authority.py backend/tests/domain/test_data_bootstrap.py`

Expected: PASS and Ruff exits 0.

- [ ] **Step 5: Commit**

```bash
git add backend/src/us_stock_quant/domain/data_bootstrap.py \
  backend/src/us_stock_quant/domain/data_authority.py \
  backend/tests/domain/test_data_bootstrap.py \
  backend/tests/domain/test_data_authority.py
git commit -m "feat: define resumable data authority contracts"
```

### Task 2: Persist receipts, bootstrap tasks and API-credit usage

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/data_bootstrap_repositories.py`
- Create: `backend/src/us_stock_quant/infrastructure/data_bootstrap_schema_v0023.py`
- Create: `backend/alembic/versions/20260828_0023_free_data_authority.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Modify: `backend/src/us_stock_quant/infrastructure/schema_revision.py`
- Modify: `backend/src/us_stock_quant/infrastructure/data_authority_repositories.py`
- Test: `backend/tests/infrastructure/test_data_bootstrap_migration.py`
- Test: `backend/tests/infrastructure/test_data_bootstrap_repositories.py`

**Interfaces:**
- Consumes: Task 1 domain objects.
- Produces: `DataBootstrapRepository.enqueue`, `claim_next`, `mark_rate_limited`, `mark_failed`, `complete`, `progress`, `credits_used`, `reserve_credits`; v1/v2 `DataAuthorityRepository` loading.

- [ ] **Step 1: Write failing migration and restart tests**

```python
from datetime import UTC, date, datetime


def make_task(symbol: str) -> BootstrapTask:
    return BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol=symbol,
        start=date(2016, 8, 28),
        end=date(2026, 8, 27),
        parameters={"adjust": "none", "interval": "1day"},
        priority=0,
        credit_cost=1,
        created_at=datetime(2026, 8, 28, 12, tzinfo=UTC),
    )


def make_receipt(task: BootstrapTask) -> SourceReceipt:
    return SourceReceipt.create(
        task=task,
        received_at=datetime(2026, 8, 28, 12, tzinfo=UTC),
        available_at=datetime(2026, 8, 28, 12, tzinfo=UTC),
        raw_sha256="a" * 64,
        normalized_sha256="b" * 64,
        parser_version="twelve-daily-v1",
        license_ref="c" * 64,
        row_count=2518,
    )


def test_bootstrap_queue_resumes_by_request_checksum_after_restart(database) -> None:
    first = DataBootstrapRepository(database)
    task = make_task("INTC")
    assert first.enqueue(task).request_checksum == task.request_checksum
    first.mark_rate_limited(task.id, next_retry_at=NEXT_DAY, observed_at=NOW)

    reopened = DataBootstrapRepository(database)
    assert reopened.claim_next(NOW) is None
    assert reopened.claim_next(NEXT_DAY) == task


def test_receipts_and_credit_entries_are_immutable(database) -> None:
    repository = DataBootstrapRepository(database)
    receipt = make_receipt(make_task("INTC"))
    repository.complete(receipt, observed_at=NOW)
    repository.reserve_credits("twelve_data_bars", 1, NOW, receipt.request_checksum)

    with pytest.raises(IntegrityError, match="immutable"):
        with database.session_factory.begin() as session:
            session.execute(text("UPDATE data_source_receipts SET row_count=0"))
```

- [ ] **Step 2: Run the focused tests and verify RED**

Run: `python -m pytest backend/tests/infrastructure/test_data_bootstrap_migration.py backend/tests/infrastructure/test_data_bootstrap_repositories.py -q`

Expected: FAIL because revision `20260828_0023` and the repository do not exist.

- [ ] **Step 3: Add the v0023 tables and repository**

Create these exact tables:

```text
data_source_receipts
  id PK, provider, dataset, symbol, request_checksum, received_at, available_at,
  coverage_start, coverage_end, raw_sha256, normalized_sha256, parser_version,
  license_ref, row_count, receipt_json, created_at
data_bootstrap_tasks
  id PK, provider, dataset, symbol, start_date, end_date, parameters_json,
  priority, credit_cost, request_checksum UNIQUE, state, attempts,
  next_retry_at, last_reason_code, receipt_id, created_at, updated_at
data_credit_usage
  id PK, provider, credits, request_checksum, observed_at, created_at
```

Install UPDATE/DELETE denial triggers on `data_source_receipts` and `data_credit_usage`; bootstrap tasks remain mutable only through repository transitions. `claim_next` orders by `priority ASC, created_at ASC, id ASC`, treats `rate_limited` as claimable only at `next_retry_at`, and changes the state in the same transaction. `reserve_credits` sums UTC minute/day buckets before inserting and returns `False` without inserting when the budget would exceed 8 or 800.

- [ ] **Step 4: Make authority repository version-aware**

```python
schema_version = int(row.manifest_json.get("schema_version", 1))
manifest = (
    self._load_v1(row, source_rows, session)
    if schema_version == 1
    else self._load_v2(row, source_rows, session)
)
if manifest.checksum != row.checksum:
    raise ValueError("immutable data authority conflict")
```

Advance `CURRENT_SCHEMA_REVISION` to `20260828_0023`; make both fresh initialization and Alembic upgrade idempotent.

- [ ] **Step 5: Run migration, repository and old-manifest regression tests**

Run: `python -m pytest backend/tests/infrastructure/test_data_bootstrap_migration.py backend/tests/infrastructure/test_data_bootstrap_repositories.py backend/tests/infrastructure/test_data_authority_migration.py backend/tests/infrastructure/test_data_authority_repositories.py -q`

Expected: PASS, including v1 manifest reload.

- [ ] **Step 6: Commit**

```bash
git add backend/alembic/versions/20260828_0023_free_data_authority.py \
  backend/src/us_stock_quant/infrastructure/data_bootstrap_repositories.py \
  backend/src/us_stock_quant/infrastructure/data_bootstrap_schema_v0023.py \
  backend/src/us_stock_quant/infrastructure/data_authority_repositories.py \
  backend/src/us_stock_quant/infrastructure/orm.py \
  backend/src/us_stock_quant/infrastructure/database.py \
  backend/src/us_stock_quant/infrastructure/schema_revision.py \
  backend/tests/infrastructure/test_data_bootstrap_migration.py \
  backend/tests/infrastructure/test_data_bootstrap_repositories.py \
  backend/tests/infrastructure/test_data_authority_migration.py \
  backend/tests/infrastructure/test_data_authority_repositories.py
git commit -m "feat: persist data bootstrap evidence and credits"
```

### Task 3: Add the seven-source terms catalog and explicit onboarding

**Files:**
- Create: `backend/src/us_stock_quant/application/data_authority_onboarding.py`
- Create: `backend/src/us_stock_quant/infrastructure/terms_document_store.py`
- Modify: `backend/src/us_stock_quant/application/data_usage_authority.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/providers.py`
- Test: `backend/tests/application/test_data_authority_onboarding.py`
- Test: `backend/tests/infrastructure/test_terms_document_store.py`
- Test: `backend/tests/api/test_provider_endpoints.py`

**Interfaces:**
- Produces: `AuthorityRequirement`, `DataAuthorityOnboardingService.requirements`, `refresh_terms`, `confirm` and three provider routes.
- Consumers: Tasks 8, 9 and 11.

- [ ] **Step 1: Write failing tests for catalog identity and user-only confirmation**

```python
def test_catalog_contains_exactly_the_seven_formal_datasets(service) -> None:
    assert {(item.provider, item.dataset) for item in service.requirements()} == {
        ("alpaca_sip", "us_equity_daily_bars"),
        ("twelve_data_bars", "us_equity_daily_bars"),
        ("alpaca_corporate_actions", "us_equity_corporate_actions"),
        ("nasdaq_trader", "us_equity_listings"),
        ("sec_edgar", "company_facts"),
        ("wikimedia_sp500", "historical_membership"),
        ("us_treasury", "daily_rates"),
    }


def test_confirmation_rejects_a_hash_not_captured_by_the_server(service) -> None:
    with pytest.raises(ValueError, match="captured terms"):
        service.confirm(
            requirement_id="twelve_data_bars/us_equity_daily_bars",
            document_checksum="f" * 64,
            expires_at=EXPIRY,
            confirmed=True,
        )
```

- [ ] **Step 2: Run the tests and verify RED**

Run: `python -m pytest backend/tests/application/test_data_authority_onboarding.py backend/tests/infrastructure/test_terms_document_store.py backend/tests/api/test_provider_endpoints.py -q`

Expected: FAIL because the onboarding service and requirement routes do not exist.

- [ ] **Step 3: Implement the immutable requirement catalog**

```python
REQUIREMENTS = (
    AuthorityRequirement("alpaca_sip/us_equity_daily_bars", "alpaca_sip",
        "us_equity_daily_bars",
        "https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf",
        ("live_decision", "historical_backtest", "raw_storage", "derived_storage")),
    AuthorityRequirement("twelve_data_bars/us_equity_daily_bars", "twelve_data_bars",
        "us_equity_daily_bars", "https://twelvedata.com/terms",
        ("live_decision", "historical_backtest", "raw_storage", "derived_storage")),
    AuthorityRequirement("alpaca_corporate_actions/us_equity_corporate_actions",
        "alpaca_corporate_actions", "us_equity_corporate_actions",
        "https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf",
        ("live_decision", "historical_backtest", "raw_storage")),
    AuthorityRequirement("nasdaq_trader/us_equity_listings", "nasdaq_trader",
        "us_equity_listings", "https://nasdaqtrader.com/Trader.aspx?id=symbollookup",
        ("live_decision", "historical_backtest", "raw_storage")),
    AuthorityRequirement("sec_edgar/company_facts", "sec_edgar", "company_facts",
        "https://www.sec.gov/about/webmaster-frequently-asked-questions",
        ("live_decision", "historical_backtest", "raw_storage")),
    AuthorityRequirement("wikimedia_sp500/historical_membership", "wikimedia_sp500",
        "historical_membership",
        "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use",
        ("live_decision", "historical_backtest", "raw_storage")),
    AuthorityRequirement("us_treasury/daily_rates", "us_treasury", "daily_rates",
        "https://home.treasury.gov/treasury-daily-interest-rate-xml-feed",
        ("live_decision", "historical_backtest", "raw_storage")),
)
```

`TermsDocumentStore.capture(requirement, transport=...)` writes bytes to `runtime/terms/<sha256>.bin` using a temporary file plus atomic rename, stores no query string or secret, and returns only checksum, URL and retrieval time.

- [ ] **Step 4: Add strict API operations**

```text
GET  /api/v1/providers/data-authority/requirements
POST /api/v1/providers/data-authority/requirements/refresh
POST /api/v1/providers/data-authority/confirmations
```

The confirmation body is `{requirement_id, document_checksum, expires_at, confirmed: true}`. It records the existing immutable license attestation and the matching usage grant in one service call. A missing capture returns `409 terms_capture_required`; a hash mismatch returns `409 terms_document_changed`; `confirmed: false` is rejected by Pydantic before service execution.

- [ ] **Step 5: Run focused tests and secret assertions**

Run: `python -m pytest backend/tests/application/test_data_authority_onboarding.py backend/tests/infrastructure/test_terms_document_store.py backend/tests/api/test_provider_endpoints.py -q && python -m ruff check backend/src/us_stock_quant/application/data_authority_onboarding.py backend/src/us_stock_quant/infrastructure/terms_document_store.py backend/src/us_stock_quant/api/routes/providers.py`

Expected: PASS; API response text contains no `api_key`, `secret`, token value or terms document body.

- [ ] **Step 6: Commit**

```bash
git add backend/src/us_stock_quant/application/data_authority_onboarding.py \
  backend/src/us_stock_quant/application/data_usage_authority.py \
  backend/src/us_stock_quant/infrastructure/terms_document_store.py \
  backend/src/us_stock_quant/api/schemas.py \
  backend/src/us_stock_quant/api/routes/providers.py \
  backend/tests/application/test_data_authority_onboarding.py \
  backend/tests/infrastructure/test_terms_document_store.py \
  backend/tests/api/test_provider_endpoints.py
git commit -m "feat: require explicit data source attestations"
```

### Task 4: Implement Twelve Data daily evidence and resumable free-credit bootstrap

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/twelve_data_history_provider.py`
- Create: `backend/src/us_stock_quant/application/data_bootstrap.py`
- Modify: `backend/src/us_stock_quant/infrastructure/twelve_data_provider.py`
- Modify: `backend/src/us_stock_quant/infrastructure/provider_errors.py`
- Test: `backend/tests/infrastructure/test_twelve_data_history_provider.py`
- Test: `backend/tests/infrastructure/test_twelve_data_provider.py`
- Test: `backend/tests/application/test_data_bootstrap.py`

**Interfaces:**
- Consumes: Task 2 repository and Task 3 usage grants.
- Produces: `TwelveDataHistoryProvider.daily_bars`, `DataBootstrapService.enqueue_scope`, `run_once`, `progress`.
- Consumers: Tasks 6, 8 and 9.

- [ ] **Step 1: Write failing provider and recovery tests**

```python
def test_daily_bars_requests_unadjusted_point_in_time_series() -> None:
    capture = provider.daily_bars("INTC", START, END, adjust="none")
    assert capture.frame.columns.tolist() == [
        "session", "ticker", "open", "high", "low", "close", "volume", "available_at"
    ]
    assert capture.credit_cost == 1
    assert capture.raw_sha256 == sha256(RAW_RESPONSE).hexdigest()


def test_bootstrap_rate_limit_is_persisted_and_resumes_next_day(service, repository) -> None:
    service.enqueue_scope(("INTC", "AAPL"), START, END, holding_symbols=("INTC",))
    provider.fail_with_429(retry_after_seconds=3600)
    result = service.run_once(limit=1)
    assert result.blocking_reasons == ("rate_limited",)
    assert repository.progress(NOW).completed == 0
    assert repository.claim_next(NOW) is None
    assert repository.claim_next(NOW + timedelta(hours=1)) is not None
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest backend/tests/infrastructure/test_twelve_data_history_provider.py backend/tests/application/test_data_bootstrap.py -q`

Expected: FAIL because the history provider and bootstrap service are absent.

- [ ] **Step 3: Implement the history request contract**

```python
response = client.get(
    "https://api.twelvedata.com/time_series",
    params={
        "symbol": symbol,
        "interval": "1day",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "adjust": adjust,
        "order": "ASC",
        "outputsize": 5000,
        "format": "JSON",
    },
    headers={"Authorization": f"apikey {self._api_key.get_secret_value()}"},
)
```

Parse only exact `datetime/open/high/low/close/volume` values, reject duplicate sessions and nonfinite prices, set `available_at` to the next completed-session availability boundary, and preserve raw bytes only through the receipt store. HTTP 429 and provider error code 429 raise `ProviderError(category="rate_limited", retryable=True, retry_after_seconds=...)`; local budget rejection raises the same error without making a request. Do not return `{}` or an empty success.

- [ ] **Step 4: Implement priority, checksum and restart behavior**

```python
priorities = {
    symbol: 0 if symbol in holding_symbols else 10 if symbol in decision_symbols else 20
    for symbol in symbols
}
for symbol in sorted(symbols):
    repository.enqueue(BootstrapTask.create(
        provider="twelve_data_bars", dataset="us_equity_daily_bars",
        symbol=symbol, start=start, end=end,
        parameters={"adjust": "none", "interval": "1day"},
        priority=priorities[symbol], credit_cost=1, created_at=clock(),
    ))
```

`run_once(limit)` claims a task transactionally, resolves all requested permissions, reserves credits, captures evidence, atomically persists the receipt and completes the task. Existing successful request checksums are skipped. A split candidate enqueues a second `adjust=splits` task for the same symbol and range.

- [ ] **Step 5: Run focused tests**

Run: `python -m pytest backend/tests/infrastructure/test_twelve_data_provider.py backend/tests/infrastructure/test_twelve_data_history_provider.py backend/tests/application/test_data_bootstrap.py -q`

Expected: PASS, including midnight reset, endpoint credit cost, restart and no-network budget rejection.

- [ ] **Step 6: Commit**

```bash
git add backend/src/us_stock_quant/infrastructure/twelve_data_history_provider.py \
  backend/src/us_stock_quant/infrastructure/twelve_data_provider.py \
  backend/src/us_stock_quant/infrastructure/provider_errors.py \
  backend/src/us_stock_quant/application/data_bootstrap.py \
  backend/tests/infrastructure/test_twelve_data_history_provider.py \
  backend/tests/infrastructure/test_twelve_data_provider.py \
  backend/tests/application/test_data_bootstrap.py
git commit -m "feat: bootstrap Twelve Data evidence within free credits"
```

### Task 5: Replace the historical-universe CSV with revision-pinned Wikimedia evidence

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/wikimedia_sp500_provider.py`
- Modify: `backend/src/us_stock_quant/infrastructure/sp500_provider.py`
- Modify: `backend/src/us_stock_quant/domain/universe_history.py`
- Test: `backend/tests/infrastructure/test_wikimedia_sp500_provider.py`
- Test: `backend/tests/domain/test_universe_history.py`
- Test: `backend/tests/application/test_historical_universe_wiring.py`

**Interfaces:**
- Produces: `WikimediaRevision`, `WikimediaMembershipEvidence`, `WikimediaSp500Provider.historical(start, end, as_of)`.
- Consumers: Task 8 coordinator.

- [ ] **Step 1: Write failing revision and continuity tests**

```python
class StubRevisionClient:
    def __init__(self, *, current_members, changes, anchor_members,
                 revision_id=123456789, revision_timestamp=AS_OF) -> None:
        self.current_members = current_members
        self.changes = changes
        self.anchor_members = anchor_members
        self.revision_id = revision_id
        self.revision_timestamp = revision_timestamp

    def revision_before(self, observed_at):  # type: ignore[no-untyped-def]
        return self.revision_id, self.revision_timestamp

    def parsed_revision(self, revision_id):  # type: ignore[no-untyped-def]
        return self.current_members, self.changes, b"revision-html"

    def anchor_revision_members(self, observed_at):  # type: ignore[no-untyped-def]
        return self.anchor_members[observed_at.date()]


def test_historical_membership_is_bound_to_revision_and_anchor_checksums(provider) -> None:
    evidence = provider.historical(START, END, AS_OF)
    assert evidence.revision_id == 123456789
    assert evidence.revision_timestamp <= AS_OF
    assert len(evidence.content_sha256) == 64
    assert evidence.license == "CC-BY-SA-4.0"
    assert evidence.membership[date(2024, 3, 18)] == {"AAPL", "MSFT", "SMCI"}


def test_selected_change_gap_fails_closed() -> None:
    provider_with_anchor_mismatch = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=((date(2024, 3, 18), "SMCI", "WHR"),),
            anchor_members={date(2024, 2, 29): {"AAPL", "MSFT", "WHR", "MISSING"}},
        )
    )
    with pytest.raises(ProviderError) as captured:
        provider_with_anchor_mismatch.historical(START, END, AS_OF)
    assert captured.value.category == "point_in_time_incomplete"
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest backend/tests/infrastructure/test_wikimedia_sp500_provider.py backend/tests/domain/test_universe_history.py -q`

Expected: FAIL because the Wikimedia provider does not exist.

- [ ] **Step 3: Implement revision-pinned retrieval**

Define a small injected `WikimediaRevisionClient` protocol for deterministic tests and an
`HttpWikimediaRevisionClient` for production. The HTTP client uses
`https://en.wikipedia.org/w/api.php` with:

```python
revision_params = {
    "action": "query", "format": "json", "prop": "revisions",
    "titles": "List of S&P 500 companies", "rvprop": "ids|timestamp",
    "rvstart": as_of.isoformat(), "rvdir": "older", "rvlimit": 1,
}
parse_params = {"action": "parse", "format": "json", "oldid": revision_id, "prop": "text"}
```

Parse the component and changes tables from the returned revision HTML. Reconstruct backward from the pinned current set, then request month-end revisions before each anchor time and compare reconstructed sets to the revision component tables. Store revision ID/timestamp, page title, raw checksum, normalized-members checksum, attribution text, license URL and parser version. Any duplicate event, missing added/removed ticker, anchor mismatch or revision later than `as_of` raises `point_in_time_incomplete`.

- [ ] **Step 4: Keep the old provider read-only for old manifests**

Leave `Sp500Provider` load support for `sp500_reference` v1 manifests, but remove it from new container wiring. Mark its class docstring `Legacy v1 manifest reader; not a v2 formal source` and add a regression test proving no new coordinator instantiates it.

- [ ] **Step 5: Run focused tests and commit**

Run: `python -m pytest backend/tests/infrastructure/test_wikimedia_sp500_provider.py backend/tests/domain/test_universe_history.py backend/tests/application/test_historical_universe_wiring.py -q`

```bash
git add backend/src/us_stock_quant/infrastructure/wikimedia_sp500_provider.py \
  backend/src/us_stock_quant/infrastructure/sp500_provider.py \
  backend/src/us_stock_quant/domain/universe_history.py \
  backend/tests/infrastructure/test_wikimedia_sp500_provider.py \
  backend/tests/domain/test_universe_history.py \
  backend/tests/application/test_historical_universe_wiring.py
git commit -m "feat: pin point in time Wikimedia membership"
```

### Task 6: Replace Massive reconciliation and company-action dependency

**Files:**
- Modify: `backend/src/us_stock_quant/domain/market_evidence.py`
- Modify: `backend/src/us_stock_quant/application/market_reconciliation.py`
- Modify: `backend/src/us_stock_quant/application/corporate_action_evidence.py`
- Modify: `backend/src/us_stock_quant/application/authoritative_market_data.py`
- Test: `backend/tests/domain/test_market_evidence.py`
- Test: `backend/tests/application/test_market_reconciliation.py`
- Test: `backend/tests/application/test_corporate_action_evidence.py`
- Test: `backend/tests/application/test_authoritative_market_data.py`

**Interfaces:**
- Consumes: Twelve raw/split-adjusted receipts from Task 4.
- Produces: `MarketDatasetResult.secondary_provider == "twelve_data_bars"`; source-neutral `CorporateActionCoverage`.
- Consumers: Task 8 coordinator and Task 10 operations status.

- [ ] **Step 1: Write failing reconciliation and company-action policy tests**

```python
def test_reconciliation_checks_ohlc_and_volume_with_explicit_tolerances() -> None:
    primary = pd.DataFrame([{
        "ticker": "INTC", "session": date(2026, 8, 27), "open": 35.0,
        "high": 36.0, "low": 34.5, "close": 35.5, "volume": 10_000_000,
        "receipt_id": "a" * 64,
    }])
    secondary = pd.DataFrame([{
        "ticker": "INTC", "session": date(2026, 8, 27), "open": 35.01,
        "high": 36.0, "low": 34.5, "close": 35.51, "volume": 10_100_000,
        "receipt_id": "b" * 64,
    }])
    result = MarketEvidenceReconciler().reconcile(primary, secondary)
    assert result.status_by_symbol == {"INTC": "passed"}
    assert result.field_maxima_by_symbol["INTC"]["close_bps"] <= 10
    assert result.field_maxima_by_symbol["INTC"]["volume_ratio"] <= 0.05


def test_split_requires_alpaca_primary_and_twelve_split_confirmation(service) -> None:
    primary = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions", provider_event_id="alpaca-intc-split",
        ticker="INTC", action_type="split", declaration_date=date(2026, 7, 1),
        effective_date=date(2026, 8, 1), record_date=date(2026, 8, 1),
        payable_date=date(2026, 8, 1), ratio=Decimal("2"), cash=None,
        currency=None, received_at=NOW,
    )
    secondary = SplitAdjustmentCheck.create(
        ticker="INTC", effective_date=date(2026, 8, 1), ratio=Decimal("2"),
        raw_receipt_id="b" * 64, adjusted_receipt_id="c" * 64, observed_at=NOW,
    )
    coverage = service.persist(
        alpaca=(primary,),
        twelve_split_checks=(secondary,),
        support_records=(), as_of=NOW,
    )
    assert coverage.formal_available
    assert coverage.matches[0].status == "confirmed"


def test_support_record_without_exact_dividend_date_never_creates_an_action(service) -> None:
    support = CorporateActionSupport.create(
        provider="sec_edgar", ticker="INTC", action_type="dividend",
        effective_date=None, evidence_id="d" * 64, available_at=NOW,
    )
    coverage = service.persist(
        alpaca=(), twelve_split_checks=(), support_records=(support,), as_of=NOW
    )
    assert coverage.matches == ()
    assert not coverage.formal_available
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest backend/tests/application/test_market_reconciliation.py backend/tests/application/test_corporate_action_evidence.py backend/tests/application/test_authoritative_market_data.py -q`

Expected: FAIL because the service still requires Massive and compares only close.

- [ ] **Step 3: Implement source-neutral reconciliation**

Normalize OHLCV by session, ticker, currency and adjustment semantics. A price field passes when `abs(primary-secondary) <= max(0.01, max(primary, secondary) * 0.001)`; volume passes at relative difference `<= 0.05` unless a versioned field contract explicitly records another threshold. Persist field maxima and both receipt IDs in the reconciliation checksum. A persistent mismatch returns `evidence_mismatch`; the secondary never overwrites the primary.

- [ ] **Step 4: Implement Alpaca-primary company-action evidence**

Add `SplitAdjustmentCheck.create(...)` and `CorporateActionSupport.create(...)` to
`domain/market_evidence.py`. Extend the provider set with `twelve_data_bars`,
`nasdaq_trader` and `sec_edgar` support evidence. Split status is `confirmed` only when
Alpaca ratio and the Twelve raw-versus-split adjustment agree. Dividend status is
`confirmed_primary` only when Alpaca supplies complete immutable economics and all dates are
available by `as_of`; SEC/Nasdaq accessions are attached as support but cannot synthesize a
missing date. Remove the fixed `len(receipts) >= 2` rule and remove Massive from new receipt
expectations.

- [ ] **Step 5: Refactor authoritative market data**

`AuthoritativeMarketDataService.build(...)` resolves Alpaca and Twelve grants, loads the matching Twelve receipt from the bootstrap repository, reconciles it with Alpaca, and applies only confirmed Alpaca actions. Delete `build_index` from the formal service and remove `IndexDatasetResult`; retain legacy provider modules only for v1 artifact readers and isolated adapter tests.

- [ ] **Step 6: Run focused tests and commit**

Run: `python -m pytest backend/tests/domain/test_market_evidence.py backend/tests/application/test_market_reconciliation.py backend/tests/application/test_corporate_action_evidence.py backend/tests/application/test_authoritative_market_data.py -q`

```bash
git add backend/src/us_stock_quant/domain/market_evidence.py \
  backend/src/us_stock_quant/application/market_reconciliation.py \
  backend/src/us_stock_quant/application/corporate_action_evidence.py \
  backend/src/us_stock_quant/application/authoritative_market_data.py \
  backend/tests/domain/test_market_evidence.py \
  backend/tests/application/test_market_reconciliation.py \
  backend/tests/application/test_corporate_action_evidence.py \
  backend/tests/application/test_authoritative_market_data.py
git commit -m "feat: reconcile Alpaca with Twelve Data evidence"
```

### Task 7: Replace FRED and VIX with Treasury evidence and SPY RV20

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/treasury_provider.py`
- Modify: `backend/src/us_stock_quant/domain/market_regime.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Test: `backend/tests/infrastructure/test_treasury_provider.py`
- Test: `backend/tests/domain/test_market_regime.py`
- Test: `backend/tests/application/test_services.py`

**Interfaces:**
- Produces: `TreasuryRateCapture`, `realized_volatility_20`, `realized_volatility_percentile`, RV20-based `MarketRegimeInputs`.
- Consumers: Tasks 8 and 9.

- [ ] **Step 1: Write failing point-in-time math and provider-receipt tests**

```python
def test_rv20_uses_log_returns_and_no_future_rows() -> None:
    values = pd.Series([100 * (1.01 ** index) for index in range(273)])
    rv = realized_volatility_20(values.iloc[:272])
    percentile = realized_volatility_percentile(values.iloc[:272], lookback=252)
    expected = float(
        np.log(values.iloc[:272]).diff().dropna().iloc[-20:].std(ddof=1) * np.sqrt(252)
    )
    assert rv == pytest.approx(expected, rel=1e-12)
    assert percentile == realized_volatility_percentile(values, lookback=252, as_of_index=271)


def test_treasury_capture_binds_raw_hash_and_source_urls(provider) -> None:
    capture = provider.capture(2026)
    assert set(capture.frame["term"]) == {"3M", "10Y"}
    assert capture.provider == "us_treasury"
    assert len(capture.raw_sha256) == 64
    assert capture.frame["fetched_at"].max() <= capture.received_at
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest backend/tests/infrastructure/test_treasury_provider.py backend/tests/domain/test_market_regime.py backend/tests/application/test_services.py -q`

Expected: FAIL because market regime still requires VIX and Treasury does not return receipt metadata.

- [ ] **Step 3: Implement deterministic RV20**

```python
def realized_volatility_20(adjusted_close: pd.Series) -> float:
    values = pd.to_numeric(adjusted_close, errors="raise").astype(float)
    if len(values) < 21 or (values <= 0).any():
        raise ValueError("SPY RV20 history is incomplete")
    returns = np.log(values).diff().dropna().iloc[-20:]
    return float(returns.std(ddof=1) * np.sqrt(252))


def realized_volatility_percentile(
    adjusted_close: pd.Series,
    *,
    lookback: int = 252,
    as_of_index: int | None = None,
) -> float:
    values = pd.to_numeric(adjusted_close, errors="raise").astype(float)
    if as_of_index is not None:
        values = values.iloc[: as_of_index + 1]
    rolling = np.log(values).diff().rolling(20).std(ddof=1) * np.sqrt(252)
    history = rolling.dropna().iloc[-lookback:]
    if len(history) < lookback:
        raise ValueError("SPY RV20 percentile history is incomplete")
    return float(history.rank(method="average", pct=True).iloc[-1])
```

Build the rolling RV20 series without future rows and calculate the latest value's rank among the last 252 RV20 observations. Replace `MarketRegimeInputs.vix` with `spy_rv20` and `spy_rv20_percentile`; its component is exactly `25 * (1 - spy_rv20_percentile)`, clipped to `[0, 25]`. Update explanations and API values to `SPY_RV20` and `SPY_RV20_PERCENTILE`.

- [ ] **Step 4: Make Treasury capture receipt-ready**

Return one `TreasuryRateCapture` containing the normalized frame, concatenated raw-response checksum, source URLs, received time and parser version. Reject missing 3M/10Y fields as `point_in_time_incomplete`; never forward-fill silently.

- [ ] **Step 5: Run focused tests and commit**

Run: `python -m pytest backend/tests/infrastructure/test_treasury_provider.py backend/tests/domain/test_market_regime.py backend/tests/application/test_services.py -q`

```bash
git add backend/src/us_stock_quant/infrastructure/treasury_provider.py \
  backend/src/us_stock_quant/domain/market_regime.py \
  backend/src/us_stock_quant/application/services.py \
  backend/tests/infrastructure/test_treasury_provider.py \
  backend/tests/domain/test_market_regime.py \
  backend/tests/application/test_services.py
git commit -m "feat: derive market risk from Treasury and SPY RV20"
```

### Task 8: Compose the seven-source v2 manifest and formal holding path

**Files:**
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Modify: `backend/src/us_stock_quant/infrastructure/holding_data_provider.py`
- Modify: `backend/src/us_stock_quant/application/holding_sync.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/infrastructure/settings.py`
- Modify: `backend/tests/authority_fixtures.py`
- Test: `backend/tests/application/test_data_coordinator.py`
- Test: `backend/tests/infrastructure/test_holding_data_provider.py`
- Test: `backend/tests/application/test_holding_sync.py`
- Test: `backend/tests/integration/test_live_data_authority.py`

**Interfaces:**
- Consumes: Tasks 2–7.
- Produces: active v2 manifest with exactly seven grants; holding sync that shares the same Alpaca/Twelve/SEC authority.
- Consumers: Tasks 9–11.

- [ ] **Step 1: Write failing exact-source and previous-snapshot tests**

```python
def test_v2_coordinator_uses_exactly_the_allowed_formal_sources(coordinator) -> None:
    candidate = coordinator.stage(years=10)
    providers = {receipt.provider for receipt in candidate.authorities[0].receipts}
    assert providers == {
        "alpaca_sip", "twelve_data_bars", "alpaca_corporate_actions",
        "nasdaq_trader", "sec_edgar", "wikimedia_sp500", "us_treasury",
    }
    assert not {"massive_bars", "massive_corporate_actions", "cboe_indices",
                "federal_reserve_fred", "yahoo"} & providers


def test_failed_candidate_does_not_replace_last_qualified_snapshot(publication, data) -> None:
    previous = publication.run()
    publication.coordinator.fail_with("evidence_mismatch")
    with pytest.raises(ProviderError):
        publication.run()
    assert data.active_snapshot(DataMode.LIVE).id == previous.id
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest backend/tests/application/test_data_coordinator.py backend/tests/infrastructure/test_holding_data_provider.py backend/tests/integration/test_live_data_authority.py -q`

Expected: FAIL because current wiring still requires Massive/Cboe/FRED and holding history uses Yahoo.

- [ ] **Step 3: Refactor coordinator source composition**

Remove `build_index("I:VIX")`. Build `market` from SPY, QQQ, SPY RV20, RV20 percentile, Treasury 3M and Treasury 10Y. Build v2 source receipts and readiness, including per-symbol exclusions and reconciliation checksums. The new metadata provider map is exactly:

```python
{
    "bars_primary": "alpaca_sip",
    "bars_secondary": "twelve_data_bars",
    "corporate_actions": "alpaca_corporate_actions",
    "fundamentals": "sec_edgar",
    "listings": "nasdaq_trader",
    "historical_universe": "wikimedia_sp500",
    "macro": "us_treasury",
    "market_risk": "spy_rv20",
}
```

Promote only when all required grants and receipts exist and the qualified symbol set is nonempty. Persist `bootstrap_in_progress` outside the active snapshot; never overwrite the active pointer with a partial staging directory.

- [ ] **Step 4: Replace the pool-out holding source path**

Change `HoldingDataProvider` constructor to `listing_provider, authoritative_history, *, secondary_history, fundamental_provider`. Primary history reads Alpaca receipt-backed adjusted bars; secondary history reads matching Twelve receipts and is used for reconciliation, not fallback substitution. A missing receipt raises its exact bootstrap reason. `HoldingSyncService.submit` calls `bootstrap.enqueue_scope` before its run and triggers news refresh only after the ticker reaches formal `ready`.

- [ ] **Step 5: Wire only the new formal dependencies**

Instantiate `TreasuryRateProvider`, `WikimediaSp500Provider`, `TwelveDataHistoryProvider`, `DataBootstrapRepository`, `DataBootstrapService`, onboarding and v2 coordinator in `Container.for_runtime`. Keep Massive settings only for legacy diagnostics; `configuration_status()` must not describe it as formal. Preserve E2E fake providers behind existing explicit E2E environment switches.

- [ ] **Step 6: Run focused and integration tests**

Run: `python -m pytest backend/tests/application/test_data_coordinator.py backend/tests/application/test_holding_sync.py backend/tests/infrastructure/test_holding_data_provider.py backend/tests/integration/test_live_data_authority.py -q`

Expected: PASS; formal fixtures contain seven sources and pool-out INTC reaches holding analysis without Yahoo/Massive.

- [ ] **Step 7: Commit**

```bash
git add backend/src/us_stock_quant/application/data_coordinator.py \
  backend/src/us_stock_quant/infrastructure/holding_data_provider.py \
  backend/src/us_stock_quant/application/holding_sync.py \
  backend/src/us_stock_quant/application/container.py \
  backend/src/us_stock_quant/infrastructure/settings.py \
  backend/tests/authority_fixtures.py \
  backend/tests/application/test_data_coordinator.py \
  backend/tests/application/test_holding_sync.py \
  backend/tests/infrastructure/test_holding_data_provider.py \
  backend/tests/integration/test_live_data_authority.py
git commit -m "feat: publish seven source formal authority"
```

### Task 9: Expose exact authority status and onboarding in the product

**Files:**
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/provider_health.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/providers.py`
- Modify: `backend/src/us_stock_quant/api/routes/system.py`
- Create: `frontend/src/features/more/DataAuthorityPanel.tsx`
- Create: `frontend/src/features/more/DataAuthorityPanel.test.tsx`
- Create: `frontend/src/components/AuthorityStatusBanner.tsx`
- Create: `frontend/src/components/AuthorityStatusBanner.test.tsx`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Modify: `frontend/src/app/App.tsx`
- Modify: `frontend/src/app/App.test.tsx`
- Modify: `frontend/src/components/DataStatusBanner.tsx`
- Modify: `frontend/src/components/ProviderHealthPanel.tsx`
- Modify: `frontend/src/features/more/MorePage.tsx`
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`

**Interfaces:**
- Produces: `GET /api/v1/providers/data-authority/status`, frontend `DataAuthorityStatus`, `AuthorityStatusBanner`, `DataAuthorityPanel`.
- Consumers: Task 11 browser acceptance.

- [ ] **Step 1: Write failing backend and frontend status tests**

```python
def test_authority_status_works_before_first_snapshot(client, bootstrap_repository) -> None:
    bootstrap_repository.enqueue(BootstrapTask.create(
        provider="twelve_data_bars", dataset="us_equity_daily_bars", symbol="INTC",
        start=date(2016, 8, 28), end=date(2026, 8, 27),
        parameters={"adjust": "none", "interval": "1day"}, priority=0,
        credit_cost=1, created_at=datetime(2026, 8, 28, 12, tzinfo=UTC),
    ))
    response = client.get("/api/v1/providers/data-authority/status")
    assert response.status_code == 200
    assert response.json()["state"] == "bootstrap_in_progress"
    assert response.json()["active_snapshot_id"] is None
    assert response.json()["progress"] == {"completed": 0, "total": 1, "next_retry_at": None}
```

```tsx
it("renders rate limit as scheduled continuation instead of unavailable", () => {
  const rateLimitedStatus: DataAuthorityStatus = {
    state: "rate_limited",
    active_snapshot_id: "snapshot-1",
    as_of: "2026-08-27T22:00:00Z",
    latest_session: "2026-08-27",
    snapshot_age_seconds: 86400,
    progress: { completed: 20, total: 60, next_retry_at: "2026-08-29T00:00:00Z" },
    blockers: [{ code: "rate_limited", provider: "twelve_data_bars",
      dataset: "us_equity_daily_bars", ticker: null }],
    sources: [],
  };
  render(<AuthorityStatusBanner status={rateLimitedStatus} />);
  expect(screen.getByText("今日免费额度已用完，将自动继续")).toBeInTheDocument();
  expect(screen.queryByText("不可用")).not.toBeInTheDocument();
});
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest backend/tests/api/test_provider_endpoints.py -q && cd frontend && npm test -- --run src/components/AuthorityStatusBanner.test.tsx src/features/more/DataAuthorityPanel.test.tsx`

Expected: backend fails with 404; frontend fails because the components do not exist.

- [ ] **Step 3: Add the strict status response**

```typescript
export type AuthorityReasonCode =
  | "license_missing" | "reauthorization_required" | "rate_limited"
  | "bootstrap_in_progress" | "provider_unavailable" | "schema_changed"
  | "evidence_mismatch" | "point_in_time_incomplete";

export interface DataAuthorityStatus {
  state: "ready" | "partial" | "using_last_qualified" | "license_missing" |
    "reauthorization_required" | "rate_limited" | "bootstrap_in_progress" |
    "provider_unavailable" | "schema_changed" | "evidence_mismatch" |
    "point_in_time_incomplete";
  active_snapshot_id: string | null;
  as_of: string | null;
  latest_session: string | null;
  snapshot_age_seconds: number | null;
  progress: { completed: number; total: number; next_retry_at: string | null };
  blockers: Array<{ code: AuthorityReasonCode; provider: string; dataset: string; ticker: string | null }>;
  sources: Array<{ provider: string; dataset: string; role: string; state: string; latest_available_at: string | null }>;
}
```

Backend status catches absence of an active LIVE snapshot, reads bootstrap/licensing state and still returns 200. If an old active snapshot exists during a new failure, state is `using_last_qualified`, with snapshot age and the new blocker both present.

- [ ] **Step 4: Implement user-facing copy and confirmation panel**

`AuthorityStatusBanner` maps every reason code to one exact Chinese title, explanation and next action. `DataAuthorityPanel` lists seven requirements, terms URL, captured checksum prefix, confirmed scopes and expiry; it exposes refresh and confirm buttons but never pre-checks confirmation. `App` uses authority status rather than `dataStatus()` to decide header health. `TodayPage` renders the authority banner and progress when no decision exists; it must not show Demo, a generic empty state or a fabricated recommendation.

- [ ] **Step 5: Replace VIX and legacy provider labels**

Update market contracts, strict client parsing and Today metrics to `SPY_RV20` and `SPY_RV20_PERCENTILE`. Provider health lists `twelve-data` as formal secondary, `us-treasury` as macro and `wikimedia-sp500` as membership. Massive, Cboe and FRED may appear only in an explicitly labeled “legacy diagnostic” section when an old manifest references them.

- [ ] **Step 6: Run backend and frontend focused tests**

Run: `python -m pytest backend/tests/api/test_provider_endpoints.py backend/tests/application/test_provider_health.py backend/tests/application/test_services.py -q && cd frontend && npm test -- --run src/api/client.test.ts src/app/App.test.tsx src/components/AuthorityStatusBanner.test.tsx src/features/more/DataAuthorityPanel.test.tsx src/features/today/TodayPage.test.tsx`

Expected: PASS with strict parsing and all reason-code copy covered.

- [ ] **Step 7: Commit**

```bash
git add backend/src/us_stock_quant/application/services.py \
  backend/src/us_stock_quant/application/provider_health.py \
  backend/src/us_stock_quant/api/schemas.py \
  backend/src/us_stock_quant/api/routes/providers.py \
  backend/src/us_stock_quant/api/routes/system.py \
  backend/tests/api/test_provider_endpoints.py \
  backend/tests/application/test_provider_health.py \
  backend/tests/application/test_services.py \
  frontend/src/api/contracts.ts frontend/src/api/client.ts frontend/src/api/client.test.ts \
  frontend/src/app/App.tsx frontend/src/app/App.test.tsx \
  frontend/src/components/AuthorityStatusBanner.tsx \
  frontend/src/components/AuthorityStatusBanner.test.tsx \
  frontend/src/components/DataStatusBanner.tsx \
  frontend/src/components/ProviderHealthPanel.tsx \
  frontend/src/features/more/DataAuthorityPanel.tsx \
  frontend/src/features/more/DataAuthorityPanel.test.tsx \
  frontend/src/features/more/MorePage.tsx \
  frontend/src/features/today/TodayPage.tsx \
  frontend/src/features/today/TodayPage.test.tsx
git commit -m "feat: show truthful formal data readiness"
```

### Task 10: Update scheduled operations, verifier, CI and runbook

**Files:**
- Modify: `backend/src/us_stock_quant/application/operations.py`
- Modify: `backend/src/us_stock_quant/api/routes/operations.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/tests/api/test_operations_endpoints.py`
- Modify: `backend/tests/application/test_operations.py`
- Modify: `backend/tests/integration/test_official_provider_smoke.py`
- Modify: `backend/tests/scripts/test_verify_live_data_authority.py`
- Modify: `scripts/verify-live-data-authority.py`
- Modify: `docs/operations.md`
- Modify: `.github/workflows/ci.yml`
- Create: `frontend/e2e/data-authority.spec.ts`

**Interfaces:**
- Produces: scheduled `data_bootstrap` phase, seven-source verifier, CI regression gate and operational instructions.
- Consumers: Task 11 acceptance.

- [ ] **Step 1: Write failing operations and verifier tests**

```python
def test_operations_run_bootstrap_before_live_publication(orchestrator) -> None:
    result = orchestrator.run_due(NOW)
    assert result.phases.index("data_bootstrap") < result.phases.index("live_refresh")


def test_verifier_requires_exact_free_formal_sources(report) -> None:
    assert set(report["provider_receipts"]) == {
        "alpaca_sip/us_equity_daily_bars",
        "twelve_data_bars/us_equity_daily_bars",
        "alpaca_corporate_actions/us_equity_corporate_actions",
        "nasdaq_trader/us_equity_listings",
        "sec_edgar/company_facts",
        "wikimedia_sp500/historical_membership",
        "us_treasury/daily_rates",
    }
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest backend/tests/application/test_operations.py backend/tests/api/test_operations_endpoints.py backend/tests/scripts/test_verify_live_data_authority.py -q`

Expected: FAIL because the bootstrap phase and new verifier source set are missing.

- [ ] **Step 3: Implement scheduled continuation and safe outcomes**

Insert `data_bootstrap` before `live_refresh`. A rate limit produces a partial operation with `rate_limited`, persisted retry time and no failure notification. License/schema/mismatch failures produce their exact non-secret reason. `live_refresh` runs only when required bootstrap scope is ready or a valid last snapshot already exists and no new promotion is attempted.

- [ ] **Step 4: Rewrite the real verifier**

The verifier must check seven grants, seven receipt roles, terms hashes, v2 manifest checksum, no future availability, universe revision continuity, Alpaca/Twelve field tolerances, company actions, Treasury terms, RV20 math, active pointer and symbol exclusions. It prints only provider IDs, row counts, dates, checksums, reason codes and artifact paths; it never prints headers, environment values or raw response bodies.

- [ ] **Step 5: Update CI and operations documentation**

Add the new migration/repository/provider tests to fresh-runtime CI, and add `frontend/e2e/data-authority.spec.ts` to the existing Playwright run. Replace all formal Massive/Cboe/FRED instructions in `docs/operations.md` with the seven-source onboarding, free-credit continuation, terms reauthorization and exact real-smoke commands. Keep a clearly labeled v1 legacy-artifact note.

- [ ] **Step 6: Run focused tests and commit**

Run: `python -m pytest backend/tests/application/test_operations.py backend/tests/api/test_operations_endpoints.py backend/tests/integration/test_official_provider_smoke.py backend/tests/scripts/test_verify_live_data_authority.py -q`

```bash
git add backend/src/us_stock_quant/application/operations.py \
  backend/src/us_stock_quant/api/routes/operations.py backend/src/us_stock_quant/api/schemas.py \
  backend/tests/application/test_operations.py backend/tests/api/test_operations_endpoints.py \
  backend/tests/integration/test_official_provider_smoke.py \
  backend/tests/scripts/test_verify_live_data_authority.py \
  scripts/verify-live-data-authority.py docs/operations.md .github/workflows/ci.yml \
  frontend/e2e/data-authority.spec.ts
git commit -m "test: gate the free formal data pipeline"
```

### Task 11: Perform complete local, fresh-runtime and real-provider acceptance

**Files:**
- Verify all modified files from Tasks 1–10.
- Do not create committed fixtures from real provider payloads.

**Interfaces:**
- Consumes: complete implementation.
- Produces: reproducible verification evidence and an exact remaining-blocker report.

- [ ] **Step 1: Run backend quality and all tests**

```bash
python -m ruff check backend/src backend/tests scripts
python -m ruff format --check backend/src backend/tests scripts
python -m compileall -q backend/src
python -m pytest backend/tests -q
```

Expected: all commands exit 0; only explicitly marked external-provider tests may skip when `NORTHSTAR_LIVE_SMOKE` is absent.

- [ ] **Step 2: Run frontend unit, type and production checks**

```bash
cd frontend
npm test -- --run
npm run typecheck
npm run build
cd ..
```

Expected: all commands exit 0.

- [ ] **Step 3: Verify a fresh runtime twice**

```bash
fresh_runtime="$(mktemp -d /tmp/northstar-authority.XXXXXX)"
python -m us_stock_quant.cli --runtime "$fresh_runtime" db-upgrade
python -m us_stock_quant.cli --runtime "$fresh_runtime" db-upgrade
python -m us_stock_quant.cli --runtime "$fresh_runtime" schema-audit
```

Expected: both upgrades and audit exit 0 at the repository head revision `20260828_0025`.

- [ ] **Step 4: Pause for the seven explicit user confirmations**

Open the Data Authority panel, refresh official documents, and present provider, dataset, uses, official URL, captured checksum and expiry. Do not call a confirm endpoint until the user explicitly confirms those exact seven displayed entries. After confirmation, verify seven active grants without echoing values.

- [ ] **Step 5: Run real provider smoke and resumable bootstrap**

```bash
NORTHSTAR_LIVE_SMOKE=1 python -m pytest \
  backend/tests/integration/test_official_provider_smoke.py -q
python scripts/verify-live-data-authority.py --runtime runtime
```

Expected: Alpaca completed-session SIP, Twelve Data, Alpaca corporate actions, Nasdaq, SEC, Wikimedia and Treasury succeed without secret output. If Twelve returns `rate_limited`, verify persisted progress and retry time, wait for the next credit window, resume the same checksums and rerun until the required scope is ready; do not report full readiness before that succeeds.

- [ ] **Step 6: Run the real 10-year publication and trace INTC**

```bash
python -m us_stock_quant.cli --runtime runtime refresh-live --years 10
python scripts/verify-live-data-authority.py --runtime runtime --symbol INTC
```

Expected: INTC traces from provider receipts through v2 manifest, factor inputs, backtest evidence and the current decision; no source is Demo, Yahoo, Massive, Cboe or FRED.

- [ ] **Step 7: Run browser E2E and real manual acceptance**

```bash
cd frontend
npm run e2e
cd ..
```

Start the real API/web services and inspect `/today`, `/screening`, `/portfolio`, `/research`, `/news`, `/ai-research`, `/more`, and `/stocks/INTC`. Confirm: no Demo label; no generic unavailable copy for rate limits; RV20 is not called VIX; authority progress is truthful; adding a pool-out holding schedules its data/news/SEC analysis; all pages reference one decision/manifest; no page offers automatic execution.

- [ ] **Step 8: Run repository and secret hygiene checks**

```bash
git diff --check
git status --short
git grep -n -I -E '(FINNHUB_API_KEY|MARKETAUX_API_TOKEN|ALPACA_SECRET_KEY|TWELVE_DATA_API_KEY)=.' -- . ':!docs/superpowers'
git log --oneline --decorate -n 20
```

Expected: `git diff --check` is silent, the secret grep returns no matches, and only intentional files remain modified.

- [ ] **Step 9: Commit any acceptance-only deterministic fixes**

If acceptance exposed a deterministic defect, add a regression test first, implement the smallest fix, rerun the affected gate and commit only those files with `fix: <specific invariant>`. If no defect remains, do not create an empty commit.

## Completion Gate

Do not say the product is complete merely because unit tests pass. Completion requires: all local CI-equivalent checks green; fresh runtime migration green; seven explicit user attestations active; real-provider smoke green; Twelve bootstrap complete for required scope; real 10-year publication green; INTC evidence trace green; browser E2E and manual pages green; no secret leakage; and no unresolved authority reason for the qualified symbols. A provider limit or missing user attestation must be reported as the exact remaining gate, not hidden behind Demo or a generic success statement.
