# Northstar Personal Research Operations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Northstar run continuously on the user's Mac with repository-owned Alpaca SIP VWAP evidence, Alpaca/Massive corporate-action corroboration, SEC point-in-time four-factor candidates, durable operations/backup status, and truthful end-to-end acceptance without broker execution.

**Architecture:** Extend the existing Python 3.12/FastAPI/SQLite runtime instead of adding a second service or research engine. Immutable provider receipts and operations records are frozen in SQLite plus content-addressed local artifacts; existing `LivePublicationService`, `ResearchContextBacktestEvidenceRepository`, point-in-time research, fixed Judge, and manual activation remain the only formal publication path. A launchd-triggered `run-due` command orchestrates idempotent XNYS work, while the API serves the built React application and a strict local operations status.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, SQLite, httpx, pandas, exchange_calendars, Pydantic v2, React 19, TypeScript 7, Vitest, Playwright, launchd.

## Global Constraints

- LIVE only; never fall back to DEMO or synthesize formal evidence.
- Provider calls may send only public symbols and date ranges, never shares, cost basis, cash, portfolio identity, target weights, or decisions.
- Alpaca formal bars must use `feed=sip`, `timeframe=1Day`, and `adjustment=raw`; IEX remains observational only.
- Missing entitlement, point-in-time availability, receipt coverage, or corporate-action agreement produces a typed unavailable result and never weakens a formal gate.
- SEC facts must satisfy `filed_at <= exact XNYS close`; amendments become visible only after their own filing time; missing stays null.
- Agent research cannot change hard risk, Judge policy, hidden 252-session holdout, or activation authority.
- No broker client, order model, order submission, or automatic trading side effect.
- SQLite authority schemas use frozen metadata and fail closed on drift, foreign-key violations, extra triggers, unsafe links, and content-address mismatch.
- Every production behavior follows RED → GREEN → REFACTOR; every task ends in an independently reviewable commit.
- Natural capital-reference maturity remains 20 independent month-end batches with matured 20-session outcomes; no historical fabrication.

---

### Task 1: Freeze market-evidence and operations authority

**Files:**
- Create: `backend/src/us_stock_quant/domain/market_evidence.py`
- Create: `backend/src/us_stock_quant/domain/operations.py`
- Create: `backend/src/us_stock_quant/infrastructure/personal_runtime_schema_v0017.py`
- Create: `backend/alembic/versions/20260824_0017_personal_research_operations.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Create: `backend/tests/domain/test_market_evidence.py`
- Create: `backend/tests/domain/test_operations.py`
- Create: `backend/tests/infrastructure/test_personal_runtime_schema.py`
- Modify: `backend/tests/infrastructure/test_database.py`
- Modify: `backend/tests/infrastructure/test_holding_overlay_migration.py`
- Modify: `backend/tests/infrastructure/test_portfolio_cash_migration.py`
- Modify: `backend/tests/infrastructure/test_unified_company_decision_migration.py`
- Modify: `backend/tests/infrastructure/test_news_universe_migration.py`
- Modify: `backend/tests/infrastructure/test_signal_outcome_migration.py`
- Modify: `backend/tests/infrastructure/test_strategy_evidence_migration.py`
- Modify: `backend/tests/infrastructure/test_capital_readiness_schema.py`
- Modify: `backend/tests/infrastructure/test_strategy_backtest_trial_schema.py`
- Modify: `backend/tests/infrastructure/test_factor_research_promotion_migration.py`

**Interfaces:**
- Produces: `EvidenceRequest`, `EvidenceReceipt`, `CorporateActionRecord`, `CorporateActionMatch`, `OperationRunRecord`, `OperationStepRecord`, `BackupManifest`, and fixed safe code/status registries.
- Produces ORM tables `market_evidence_receipts`, `market_evidence_rows`, `corporate_action_events`, `corporate_action_matches`, `operations_runs`, `operations_steps`, and `runtime_backups`.
- Produces frozen `V0017_METADATA`, `upgrade_personal_runtime_schema_v0017()`, and `assert_personal_runtime_schema_v0017()` used by startup and Alembic.

- [ ] **Step 1: Write strict domain RED tests**

```python
def test_sip_request_requires_exact_formal_policy() -> None:
    request = EvidenceRequest.sip_daily_bars(
        symbols=("SPY", "AAPL"), start=date(2024, 1, 2), end=date(2024, 1, 5)
    )
    assert request.feed == "sip"
    assert request.adjustment == "raw"
    assert request.timeframe == "1Day"
    assert request.symbols == ("AAPL", "SPY")


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, "1.0"])
def test_evidence_rows_reject_non_exact_numbers(value: object) -> None:
    with pytest.raises(ValueError, match="market evidence is invalid"):
        MarketEvidenceRow.daily_bar(
            session=date(2024, 1, 2), ticker="AAPL", open=value, high=2.0,
            low=1.0, close=1.5, volume=100.0, trade_count=5, vwap=1.4,
            available_at=datetime(2024, 1, 3, tzinfo=UTC),
        )


def test_operation_safe_error_rejects_raw_or_secret_text() -> None:
    with pytest.raises(ValueError, match="safe operation error is invalid"):
        OperationFailure(code="raw-provider-error", retryable=True)
```

- [ ] **Step 2: Run RED and confirm missing modules**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_market_evidence.py backend/tests/domain/test_operations.py -q`

Expected: collection fails with `ModuleNotFoundError` for the two new domain modules.

- [ ] **Step 3: Implement immutable domain contracts**

```python
EVIDENCE_FAILURES = MappingProxyType({
    "evidence_entitlement_unavailable": False,
    "evidence_rate_limited": True,
    "evidence_provider_unavailable": True,
    "evidence_invalid_response": False,
    "evidence_conflict": False,
})


@dataclass(frozen=True, slots=True)
class EvidenceRequest:
    provider: Literal["alpaca_sip", "alpaca_corporate_actions", "massive_corporate_actions"]
    kind: Literal["daily_bars", "splits", "dividends"]
    symbols: tuple[str, ...]
    start: date
    end: date
    feed: str | None
    timeframe: str | None
    adjustment: str | None
    checksum: str


@dataclass(frozen=True, slots=True)
class OperationFailure:
    code: str
    retryable: bool

    def __post_init__(self) -> None:
        if (self.code, self.retryable) not in OPERATION_FAILURES.items():
            raise ValueError("safe operation error is invalid") from None
```

All public collections are tuples or mapping proxies; IDs/checksums are canonical SHA-256 identities; aware UTC times require `utcoffset() is not None`; exact numeric fields reject booleans, strings, NaN, and Infinity.

- [ ] **Step 4: Write schema and immutability RED tests**

```python
def test_0017_installs_exact_append_only_authority(tmp_path: Path) -> None:
    database = migrated_database(tmp_path, revision="head")
    assert exact_tables(database) >= {
        "market_evidence_receipts", "market_evidence_rows",
        "corporate_action_events", "corporate_action_matches",
        "operations_runs", "operations_steps", "runtime_backups",
    }
    assert_update_delete_rejected(database, "market_evidence_receipts")
    assert_update_delete_rejected(database, "market_evidence_rows")
    assert_update_delete_rejected(database, "corporate_action_events")


def test_startup_rejects_same_name_schema_with_extra_trigger(tmp_path: Path) -> None:
    database = migrated_database(tmp_path, revision="head")
    add_trigger(database, "market_evidence_receipts", "hostile_extra")
    with pytest.raises(RuntimeError, match="personal runtime schema mismatch"):
        database.initialize()
```

- [ ] **Step 5: Run schema RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_personal_runtime_schema.py backend/tests/infrastructure/test_database.py -q`

Expected: failures because revision `20260824_0017`, ORM tables, frozen metadata, and startup audit do not exist.

- [ ] **Step 6: Implement ORM, frozen schema, migration, and startup audit**

The frozen module declares all seven tables independently from live `Base.metadata`, exact columns/checks/FKs/indexes, append-only triggers for receipts/rows/actions/matches/backups, and explicit operations state-machine triggers. `Database.initialize()` upgrades known 0016 databases, calls `Base.metadata.create_all()`, installs deterministic triggers, runs `PRAGMA foreign_key_check`, and executes `assert_personal_runtime_schema_v0017(require_triggers=True)`.

- [ ] **Step 7: Verify Task 1 GREEN**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_market_evidence.py backend/tests/domain/test_operations.py backend/tests/infrastructure/test_personal_runtime_schema.py backend/tests/infrastructure/test_database.py backend/tests/infrastructure/test_immutability.py -q`

Expected: all selected tests pass; malformed/legacy/upgrade/downgrade and immutable cases remain covered.

- [ ] **Step 8: Commit Task 1**

```bash
git add backend/src/us_stock_quant/domain/market_evidence.py backend/src/us_stock_quant/domain/operations.py backend/src/us_stock_quant/infrastructure/orm.py backend/src/us_stock_quant/infrastructure/database.py backend/src/us_stock_quant/infrastructure/personal_runtime_schema_v0017.py backend/alembic/versions/20260824_0017_personal_research_operations.py backend/tests
git commit -m "feat: add personal research runtime authority"
```

---

### Task 2: Capture repository-owned Alpaca SIP receipts

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/alpaca_sip_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/market_evidence_store.py`
- Create: `backend/src/us_stock_quant/infrastructure/market_evidence_repositories.py`
- Modify: `backend/src/us_stock_quant/infrastructure/settings.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Create: `backend/tests/infrastructure/test_alpaca_sip_provider.py`
- Create: `backend/tests/infrastructure/test_market_evidence_store.py`
- Create: `backend/tests/infrastructure/test_market_evidence_repositories.py`
- Modify: `backend/tests/application/test_container.py`
- Create: `backend/tests/fixtures/evidence/alpaca_sip_bars_page_1.json`
- Create: `backend/tests/fixtures/evidence/alpaca_sip_bars_page_2.json`

**Interfaces:**
- Consumes: `EvidenceRequest`, `EvidenceReceipt`, and V0017 tables from Task 1.
- Produces: `AlpacaSipEvidenceProvider.probe() -> EvidenceAvailability` and `.fetch(request) -> CapturedEvidence`.
- Produces: `MarketEvidenceRepository.capture(request, provider) -> EvidenceReceipt` and `.daily_bars(receipt_id) -> tuple[MarketEvidenceRow, ...]`.

- [ ] **Step 1: Write provider RED tests**

```python
def test_fetch_uses_exact_sip_raw_daily_contract() -> None:
    transport = RecordingTransport(pages=[fixture("alpaca_sip_bars_page_1.json")])
    provider = AlpacaSipEvidenceProvider(KEY, SECRET, transport=transport, clock=fixed_clock)
    captured = provider.fetch(EvidenceRequest.sip_daily_bars(("AAPL",), START, END))
    assert transport.requests[0].url.params["feed"] == "sip"
    assert transport.requests[0].url.params["adjustment"] == "raw"
    assert captured.rows[0].vwap == 192.125
    assert captured.pages[0].sha256 == sha256(transport.responses[0].content).hexdigest()


@pytest.mark.parametrize("status,code,retryable", [
    (403, "evidence_entitlement_unavailable", False),
    (429, "evidence_rate_limited", True),
    (503, "evidence_provider_unavailable", True),
])
def test_probe_maps_only_fixed_safe_errors(status: int, code: str, retryable: bool) -> None:
    result = provider_for_status(status).probe()
    assert (result.code, result.retryable) == (code, retryable)
```

Add RED cases for duplicate pages, cycles, wrong origin, redirects, credential query, response over 16 MiB, over 100 pages, wrong symbol/session, unexpected fields, bool/string/nonfinite numbers, missing VWAP, malformed timestamp, and raw exception/credential suppression.

- [ ] **Step 2: Run provider RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_alpaca_sip_provider.py -q`

Expected: collection failure because `alpaca_sip_provider` is missing.

- [ ] **Step 3: Implement strict provider and entitlement probe**

Use `https://data.alpaca.markets/v2/stocks/bars`, `follow_redirects=False`, fixed host/origin checks, header credentials, exact page-token validation, request/response byte limits, and chain-suppressed fixed safe `EvidenceProviderError`. The provider returns captured page bytes and typed rows but performs no persistence.

- [ ] **Step 4: Write receipt-store and repository RED tests**

```python
def test_capture_publishes_bytes_before_database_identity(tmp_path: Path) -> None:
    repository = repository_at(tmp_path)
    receipt = repository.capture(REQUEST, FixedProvider(CAPTURED))
    assert receipt.request_checksum == REQUEST.checksum
    assert repository.daily_bars(receipt.id) == CAPTURED.rows
    assert repository.receipt_path(receipt.id).is_file()


def test_late_database_failure_removes_orphan_publication(tmp_path: Path) -> None:
    repository = repository_at(tmp_path, fail_after_publish=True)
    with pytest.raises(RuntimeError):
        repository.capture(REQUEST, FixedProvider(CAPTURED))
    assert list((tmp_path / "market-evidence").glob("**/manifest.json")) == []
```

Add crash/replay, symlink/hardlink/special file, path traversal, corrupt manifest, wrong bytes/checksum, concurrent same request, and same identity/different content cases.

- [ ] **Step 5: Run receipt RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_market_evidence_store.py backend/tests/infrastructure/test_market_evidence_repositories.py -q`

Expected: collection failures for missing store/repository modules.

- [ ] **Step 6: Implement crash-safe content-addressed capture**

`MarketEvidenceStore` uses owned staging, exact regular files (`st_nlink == 1`), canonical compact JSON manifests, file and parent-directory fsync, atomic rename, and orphan cleanup. `MarketEvidenceRepository` writes receipt/pages/rows in one database transaction after publication, revalidates published bytes on every read, and reconciles unique-key races by exact comparison.

- [ ] **Step 7: Wire configured provider without reading or exposing credentials**

Add `alpaca_sip_configured` to safe configuration status. `Container` creates the provider/repository only when both Alpaca keys exist and exposes `market_evidence`; repr/status never includes key material.

- [ ] **Step 8: Verify Task 2 GREEN and commit**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_alpaca_sip_provider.py backend/tests/infrastructure/test_market_evidence_store.py backend/tests/infrastructure/test_market_evidence_repositories.py backend/tests/application/test_container.py backend/tests/infrastructure/test_settings.py -q`

```bash
git add backend/src/us_stock_quant/infrastructure backend/src/us_stock_quant/application/container.py backend/tests
git commit -m "feat: capture Alpaca SIP evidence"
```

---

### Task 3: Corroborate corporate actions with Alpaca and Massive

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/alpaca_corporate_actions_provider.py`
- Create: `backend/src/us_stock_quant/infrastructure/massive_corporate_actions_provider.py`
- Create: `backend/src/us_stock_quant/application/corporate_action_evidence.py`
- Modify: `backend/src/us_stock_quant/infrastructure/market_evidence_repositories.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Create: `backend/tests/infrastructure/test_alpaca_corporate_actions_provider.py`
- Create: `backend/tests/infrastructure/test_massive_corporate_actions_provider.py`
- Create: `backend/tests/application/test_corporate_action_evidence.py`
- Create: `backend/tests/fixtures/evidence/alpaca_corporate_actions.json`
- Create: `backend/tests/fixtures/evidence/massive_splits.json`
- Create: `backend/tests/fixtures/evidence/massive_dividends.json`

**Interfaces:**
- Consumes: Task 1 corporate-action contracts and Task 2 receipt repository/store.
- Produces: `CorporateActionEvidenceService.refresh(symbols, start, end) -> CorporateActionCoverage`.
- Produces persisted deterministic matches consumed by Task 4.

- [ ] **Step 1: Write provider and matcher RED tests**

```python
def test_exact_split_is_confirmed_by_two_receipts() -> None:
    coverage = service(alpaca=SPLIT_ALPACA, massive=SPLIT_MASSIVE).refresh(
        ("NVDA",), date(2024, 1, 1), date(2024, 7, 1)
    )
    assert coverage.matches[0].status == "confirmed"
    assert coverage.matches[0].ratio == Decimal("10")


def test_same_ticker_and_date_with_different_cash_is_conflict() -> None:
    coverage = service(alpaca=DIVIDEND_025, massive=DIVIDEND_026).refresh(
        ("AAPL",), START, END
    )
    assert coverage.matches[0].status == "conflict"
    assert coverage.formal_available is False
```

Add RED cases for declaration/ex/record/payable fields, duplicate/ambiguous candidates, single-source, missing declaration time, future receipt, late amendment, pagination failure, partial symbol coverage, currency mismatch, secret-safe provider failures, and holding privacy (only ticker/date parameters reach providers).

- [ ] **Step 2: Run RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_alpaca_corporate_actions_provider.py backend/tests/infrastructure/test_massive_corporate_actions_provider.py backend/tests/application/test_corporate_action_evidence.py -q`

Expected: collection failures for the new modules.

- [ ] **Step 3: Implement strict clients and deterministic matcher**

Both clients share Task 2 safe HTTP/receipt rules. The matcher sorts normalized events, groups only by exact ticker/type/economic effective date, compares split ratios with exact `Decimal` and cash/currency exactly, emits only `confirmed | single_source | conflict | ambiguous | late | incomplete`, and persists source event IDs/checksums plus canonical match checksum.

- [ ] **Step 4: Verify atomicity and GREEN**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_market_evidence_repositories.py backend/tests/infrastructure/test_alpaca_corporate_actions_provider.py backend/tests/infrastructure/test_massive_corporate_actions_provider.py backend/tests/application/test_corporate_action_evidence.py -q`

Expected: all selected tests pass; a match persistence failure rolls back events/match identities while preserving already verified immutable raw receipts for safe retry.

- [ ] **Step 5: Commit Task 3**

```bash
git add backend/src/us_stock_quant/infrastructure backend/src/us_stock_quant/application/corporate_action_evidence.py backend/src/us_stock_quant/application/container.py backend/tests
git commit -m "feat: corroborate corporate action evidence"
```

---

### Task 4: Bind receipts into research contexts and formal backtests

**Files:**
- Modify: `backend/src/us_stock_quant/application/quant_research_adapters.py`
- Modify: `backend/src/us_stock_quant/infrastructure/backtest_evidence.py`
- Modify: `backend/src/us_stock_quant/application/portfolio_backtests.py`
- Modify: `backend/src/us_stock_quant/application/strategy_backtests.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/tests/application/test_quant_research_adapters.py`
- Modify: `backend/tests/infrastructure/test_backtest_evidence.py`
- Modify: `backend/tests/application/test_portfolio_backtests.py`
- Modify: `backend/tests/application/test_strategy_backtests.py`

**Interfaces:**
- Consumes: repository-owned SIP rows and corporate-action matches from Tasks 2–3.
- Produces context artifacts `market-evidence/vwap.csv`, `market-evidence/vwap-receipt.json`, `market-evidence/corporate-actions.json`, and exact manifest identities.
- Produces formal `PortfolioBacktestEvidenceBundle` only after DB/artifact/provider/as-of revalidation.

- [ ] **Step 1: Write RED tests for real authority**

```python
def test_exporter_binds_repository_receipt_without_private_portfolio_data() -> None:
    provider = recording_provider(SIP_RECEIPT, CONFIRMED_ACTIONS)
    context = exporter_with_evidence(provider).freeze(RUN)
    manifest = strict_manifest(context)
    assert manifest["market_data"]["vwap_receipt_id"] == SIP_RECEIPT.id
    assert manifest["market_data"]["corporate_action_match_checksum"] == CONFIRMED.checksum
    assert provider.requests == (
        PublicEvidenceRequest(symbols=("AAPL", "SPY"), start=START, end=END),
    )


def test_formal_repository_rejects_artifact_not_bound_to_db_receipt() -> None:
    context = published_context()
    replace_vwap_csv_and_resign_context_only(context)
    with pytest.raises(ValueError, match="VWAP evidence authority is invalid"):
        repository.load(context.id)
```

Add RED cases for IEX receipt, adjusted rather than raw bars, late `available_at`, missing ticker/session, mismatched receipt/checksum/parser version, conflict/ambiguous/late corporate action, context newer/older than receipt, and DB receipt deletion/corruption.

- [ ] **Step 2: Run RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_quant_research_adapters.py backend/tests/infrastructure/test_backtest_evidence.py -q`

Expected: failures because exporter still writes unavailable evidence and repository does not load receipt authority.

- [ ] **Step 3: Export exact evidence references**

`NorthstarResearchContextExporter` requests evidence for the frozen historical membership/public symbols only, writes no holdings or account data, and binds receipt/match IDs and checksums into `market_data` plus exact artifact members. If authority is absent, it writes a fixed typed unavailable manifest rather than placeholder rows.

- [ ] **Step 4: Revalidate and construct formal evidence**

`ResearchContextBacktestEvidenceRepository` loads referenced DB rows, recomputes request/receipt/page/row/match checksums, verifies provider/feed/raw basis and every session/ticker/as-of constraint, then constructs `BarEvidence` with provider VWAP and `CorporateActionEvidence.complete`. Exploration contexts remain development-only; formal contexts preserve hidden holdout authority.

- [ ] **Step 5: Verify formal and unavailable paths**

Run: `backend/.venv/bin/pytest backend/tests/domain/test_strategy_backtest.py backend/tests/domain/test_strategy_backtest_evidence.py backend/tests/infrastructure/test_backtest_evidence.py backend/tests/application/test_portfolio_backtests.py backend/tests/application/test_strategy_backtests.py backend/tests/application/test_quant_research_adapters.py -q`

Expected: authoritative path runs all scenarios; missing entitlement remains typed unavailable; forged label/CSV/receipt never unlocks VWAP.

- [ ] **Step 6: Commit Task 4**

```bash
git add backend/src/us_stock_quant/application/quant_research_adapters.py backend/src/us_stock_quant/infrastructure/backtest_evidence.py backend/src/us_stock_quant/application/portfolio_backtests.py backend/src/us_stock_quant/application/strategy_backtests.py backend/src/us_stock_quant/application/container.py backend/tests
git commit -m "feat: bind formal market evidence"
```

---

### Task 5: Generate SEC point-in-time four-factor candidates

**Files:**
- Create: `backend/src/us_stock_quant/application/sec_factor_research.py`
- Modify: `backend/src/us_stock_quant/application/point_in_time.py`
- Modify: `backend/src/us_stock_quant/application/factor_research.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Create: `backend/tests/application/test_sec_factor_research.py`
- Modify: `backend/tests/application/test_point_in_time.py`
- Modify: `backend/tests/application/test_factor_research.py`
- Modify: `backend/tests/domain/test_factors.py`

**Interfaces:**
- Consumes: frozen `sec_facts` rows and exact XNYS close from the existing point-in-time builder.
- Produces: `SecFourFactorCandidateService.prepare(context_snapshot_id) -> tuple[FactorRecipe, ...]` for quality, balance-sheet quality, earnings yield, and FCF yield.
- Produces no activation; candidates enter the existing trial ledger/Judge/manual promotion path.

- [ ] **Step 1: Write point-in-time RED tests**

```python
def test_amendment_replaces_original_only_after_accepted_time() -> None:
    before = builder_at("2024-05-01T19:59:59Z").sec_value("AAPL", "NetIncomeLoss")
    after = builder_at("2024-05-01T20:00:00Z").sec_value("AAPL", "NetIncomeLoss")
    assert before.accession == "original"
    assert after.accession == "amendment"


def test_ttm_uses_four_non_overlapping_quarters_and_never_ytd_overlap() -> None:
    result = service_from_facts(FOUR_QUARTERS_PLUS_YTD).quality_features(SESSION)
    assert result.net_margin == Decimal("0.125")
    assert result.evidence_accessions == ("q1", "q2", "q3", "q4")
```

Add RED cases for exact close vs after-close filing, date-only conservative availability, unit/currency mismatch, fiscal-period overlap, same-priority accession ambiguity, missing capex/null FCF, zero/negative denominator, no future fill, and sparse coverage.

- [ ] **Step 2: Run RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_sec_factor_research.py backend/tests/application/test_point_in_time.py -q`

Expected: collection failure for `sec_factor_research` and behavioral failures for missing exact factor reconstruction.

- [ ] **Step 3: Implement canonical reconstruction and recipes**

```python
FOUR_FACTOR_RECIPES = (
    FactorRecipe.create(name="sec-quality-v1", family="quality", source_dependencies=(FactorSource.SEC,), expression=QUALITY_EXPRESSION, observation_policy=SEC_PIT_POLICY, expected_direction=1, primary_horizon=20, parent_factor_version_id=None),
    FactorRecipe.create(name="sec-balance-quality-v1", family="quality", source_dependencies=(FactorSource.SEC,), expression=BALANCE_EXPRESSION, observation_policy=SEC_PIT_POLICY, expected_direction=1, primary_horizon=20, parent_factor_version_id=None),
    FactorRecipe.create(name="sec-earnings-yield-v1", family="value", source_dependencies=(FactorSource.SEC, FactorSource.PRICE_VOLUME), expression=EARNINGS_YIELD_EXPRESSION, observation_policy=SEC_PRICE_PIT_POLICY, expected_direction=1, primary_horizon=20, parent_factor_version_id=None),
    FactorRecipe.create(name="sec-fcf-yield-v1", family="value", source_dependencies=(FactorSource.SEC, FactorSource.PRICE_VOLUME), expression=FCF_YIELD_EXPRESSION, observation_policy=SEC_PRICE_PIT_POLICY, expected_direction=1, primary_horizon=20, parent_factor_version_id=None),
)
```

Reuse existing factor formulas/weights without changing current screening output. Every observation stores exact component facts/accessions/filed_at and remains null when a required component is unavailable.

- [ ] **Step 4: Prove fixed Judge/manual activation boundary**

Tests assert preparing candidates creates immutable factor versions/trial attempts only; it does not change `active_strategy`, Today decisions, or screening. Evaluation uses existing hidden holdout and all attempts count, including failed/limited candidates.

- [ ] **Step 5: Verify Task 5 GREEN and commit**

Run: `backend/.venv/bin/pytest backend/tests/application/test_sec_factor_research.py backend/tests/application/test_point_in_time.py backend/tests/application/test_factor_research.py backend/tests/domain/test_factor_judge.py backend/tests/domain/test_factors.py -q`

```bash
git add backend/src/us_stock_quant/application/sec_factor_research.py backend/src/us_stock_quant/application/point_in_time.py backend/src/us_stock_quant/application/factor_research.py backend/src/us_stock_quant/application/container.py backend/tests
git commit -m "feat: add point in time SEC factors"
```

---

### Task 6: Orchestrate exact-once local operations

**Files:**
- Create: `backend/src/us_stock_quant/application/operations.py`
- Create: `backend/src/us_stock_quant/infrastructure/operations_repository.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/live_publication.py`
- Modify: `backend/src/us_stock_quant/cli.py`
- Create: `backend/tests/application/test_operations.py`
- Create: `backend/tests/infrastructure/test_operations_repository.py`
- Modify: `backend/tests/application/test_live_publication.py`
- Modify: `backend/tests/application/test_container.py`
- Create: `backend/tests/scripts/test_operations_cli.py`

**Interfaces:**
- Produces: `OperationsSchedule.due(now) -> tuple[DueOperation, ...]`.
- Produces: `OperationsOrchestrator.run_due(now=None) -> OperationsRunRecord` and `.status(now=None) -> OperationsStatus`.
- Consumes existing live publication, holding sync, news service, signal/capital services, and Task 3 evidence refresh.
- Produces a `BackupPort` protocol; Task 6 tests inject a deterministic fake and Task 7 supplies the production implementation.

- [ ] **Step 1: Write schedule and recovery RED tests**

```python
def test_dst_and_weekend_due_work_uses_new_york_xnys() -> None:
    assert policy.due(datetime(2026, 3, 9, 13, 0, tzinfo=UTC)).target_session == date(2026, 3, 6)
    assert policy.due(datetime(2026, 11, 2, 14, 0, tzinfo=UTC)).target_session == date(2026, 10, 30)


def test_sleep_catchup_runs_each_phase_once_in_order() -> None:
    result = orchestrator_after_sleep.run_due(NOW)
    assert result.steps == (
        "schema_audit", "pre_backup", "live_publication", "holding_overlay",
        "news", "evidence", "capital_readiness", "health", "post_backup",
    )
    assert orchestrator_after_sleep.run_due(NOW).id == result.id
```

Add RED cases for holidays/early close, concurrent runners, lease takeover, stale callback, phase crash/retry, partial optional news, fatal live publication, unchanged last-good snapshot, exact input checksum, late provider result, and fixed safe errors.

- [ ] **Step 2: Run RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_operations.py backend/tests/infrastructure/test_operations_repository.py -q`

Expected: collection failures for new modules.

- [ ] **Step 3: Implement repository CAS and orchestrator**

The repository reserves runs/steps under `BEGIN IMMEDIATE`, assigns owner/fence/lease, and accepts terminal writes only from the current fence. The orchestrator invokes existing service boundaries in the fixed sequence, never nests independent commits around `LivePublicationService`, records actual identities/checksums, stops downstream formal publication after fatal steps, and preserves partial optional-source visibility.

- [ ] **Step 4: Add safe CLI commands**

```text
us-stock-quant operations run-due
us-stock-quant operations status
us-stock-quant operations evidence-refresh --symbols AAPL,SPY --start YYYY-MM-DD --end YYYY-MM-DD
```

CLI output is strict JSON, never includes raw exceptions or credentials, and returns exit 0 only for `succeeded | partial | skipped` according to fixed policy.

- [ ] **Step 5: Verify Task 6 GREEN and commit**

Run: `backend/.venv/bin/pytest backend/tests/application/test_operations.py backend/tests/infrastructure/test_operations_repository.py backend/tests/application/test_live_publication.py backend/tests/application/test_container.py backend/tests/scripts/test_operations_cli.py -q`

```bash
git add backend/src/us_stock_quant/application/operations.py backend/src/us_stock_quant/infrastructure/operations_repository.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/application/live_publication.py backend/src/us_stock_quant/cli.py backend/tests
git commit -m "feat: orchestrate local research operations"
```

---

### Task 7: Add online backup, restore drill, and launchd services

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/runtime_backup.py`
- Create: `backend/src/us_stock_quant/infrastructure/macos_notifications.py`
- Modify: `backend/src/us_stock_quant/application/operations.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/cli.py`
- Create: `ops/launchd/com.northstar.api.plist.template`
- Create: `ops/launchd/com.northstar.operations.plist.template`
- Create: `scripts/install-local-services.py`
- Create: `scripts/uninstall-local-services.py`
- Create: `backend/tests/infrastructure/test_runtime_backup.py`
- Create: `backend/tests/infrastructure/test_macos_notifications.py`
- Create: `backend/tests/scripts/test_launchd_services.py`
- Modify: `backend/tests/scripts/test_operations_cli.py`

**Interfaces:**
- Produces: `RuntimeBackupService.create(kind)`, `.verify(backup_id)`, `.restore(backup_id, target)`, and `.prune()`.
- Produces: `MacOSNotificationService.notify(OperationNotification)`, accepting only fixed title/body/status codes and invoking no shell interpolation.
- Produces CLI `backup create|verify|restore|list` and `local-services render|status`.
- Produces launchd jobs that call the same Python 3.12 environment and explicit runtime/project paths.

- [ ] **Step 1: Write backup RED tests**

```python
def test_online_backup_restores_to_new_runtime_and_passes_integrity(tmp_path: Path) -> None:
    backup = service.create("daily")
    restored = service.restore(backup.id, tmp_path / "restored-runtime")
    assert restored.database_integrity == "ok"
    assert restored.foreign_keys == "ok"
    assert restored.schema_revision == "20260824_0017"


def test_restore_never_overwrites_existing_runtime(tmp_path: Path) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    with pytest.raises(ValueError, match="restore target must be new"):
        service.restore(BACKUP_ID, target)
```

Add RED cases for SQLite writes during backup, WAL consistency, checksum corruption, missing member, extra member, symlink/hardlink/special file, traversal, interrupted rename, parent-fsync replay, retention 14/8/12, and restore schema/content-address mismatch.

- [ ] **Step 2: Run backup RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_runtime_backup.py -q`

Expected: collection failure for `runtime_backup`.

- [ ] **Step 3: Implement online backup and restore**

Use SQLite `Connection.backup()` into staging, copy only allowlisted runtime roots using lstat/no-follow checks, create canonical path/size/SHA-256 manifest, fsync files/directories, and atomically publish. Restore verifies everything before copying, initializes a new database instance, runs integrity/FK/frozen-schema/content-address audits, and never mutates the active runtime.

- [ ] **Step 4: Write launchd RED tests**

```python
def test_rendered_jobs_use_explicit_python_runtime_and_no_secrets(tmp_path: Path) -> None:
    rendered = render_jobs(PROJECT, RUNTIME, VENV_PYTHON)
    assert rendered.api.program_arguments[-1] == "serve"
    assert rendered.operations.start_interval == 900
    assert ".env" not in rendered.bytes.decode()
    assert "API_KEY" not in rendered.bytes.decode()
```

Add exact label, KeepAlive/RunAtLoad, explicit cwd/log path, atomic install, idempotent uninstall, malformed path, and `launchctl` failure-safe tests. Tests render to temp roots and never modify the user's real `~/Library/LaunchAgents`.

Write `test_macos_notifications.py` before implementation and prove that only the fixed summaries “Northstar 今日刷新成功”, “SIP 权限不可用”, and “备份校验失败” can reach the injected notifier runner; arbitrary exception/key/ticker/portfolio text is rejected before invocation. The production adapter uses argument-vector `osascript` invocation without shell expansion, bounds every string, and maps notifier failure to `notification_failed` without changing the business transaction.

- [ ] **Step 5: Verify Task 7 GREEN and commit**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_runtime_backup.py backend/tests/infrastructure/test_macos_notifications.py backend/tests/scripts/test_launchd_services.py backend/tests/scripts/test_operations_cli.py backend/tests/application/test_operations.py -q`

```bash
git add backend/src/us_stock_quant/infrastructure/runtime_backup.py backend/src/us_stock_quant/infrastructure/macos_notifications.py backend/src/us_stock_quant/application/operations.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/cli.py ops/launchd scripts/install-local-services.py scripts/uninstall-local-services.py backend/tests
git commit -m "feat: back up and supervise local runtime"
```

---

### Task 8: Expose operations status and serve the production frontend

**Files:**
- Create: `backend/src/us_stock_quant/api/routes/operations.py`
- Create: `backend/src/us_stock_quant/api/static_frontend.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/app.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Create: `frontend/src/features/more/OperationsStatusPanel.tsx`
- Create: `frontend/src/features/more/OperationsStatusPanel.test.tsx`
- Modify: `frontend/src/features/more/MorePage.tsx`
- Modify: `frontend/src/features/more/MorePage.test.tsx`
- Create: `backend/tests/api/test_operations_endpoints.py`
- Modify: `backend/tests/api/test_health.py`

**Interfaces:**
- Produces: strict `GET /api/v1/operations/status`.
- Produces: `client.operationsStatus(signal?) -> Promise<OperationsStatus>`.
- Serves `frontend/dist` from FastAPI with SPA fallback for non-API routes; API/unknown asset failures remain JSON/404 and never return `index.html`.

- [ ] **Step 1: Write API RED tests**

```python
def test_operations_status_is_strict_safe_and_live_only(client: TestClient) -> None:
    response = client.get("/api/v1/operations/status")
    assert response.status_code == 200
    assert response.json() == {
        "service": "running", "runner": "idle", "last_completed_session": None,
        "current_run": None, "next_due_at": ANY_AWARE_UTC,
        "evidence": EXPECTED_EVIDENCE_STATUS, "backup": EXPECTED_BACKUP_STATUS,
        "maturity": EXPECTED_MATURITY, "limitations": [], "generated_at": ANY_AWARE_UTC,
    }
    assert "error_raw" not in response.text
```

- [ ] **Step 2: Run API RED, then implement route/schema**

Run: `backend/.venv/bin/pytest backend/tests/api/test_operations_endpoints.py -q`

Expected: 404 for the missing route.

The Pydantic response uses `extra="forbid"`, exact enums, aware timestamps, bounded lists/counts, fixed safe limitations, and no arbitrary details mapping.

- [ ] **Step 3: Write frontend decoder/component RED tests**

```tsx
it("shows stale evidence and natural maturity without simulated success", async () => {
  render(<OperationsStatusPanel client={clientReturning(PARTIAL_STATUS)} />);
  expect(await screen.findByText("正式 VWAP 尚不可用")).toBeInTheDocument();
  expect(screen.getByText("月末观察 3 / 20")).toBeInTheDocument();
  expect(screen.queryByText(/100%/)).not.toBeInTheDocument();
});
```

Run: `cd frontend && npm test -- --run src/features/more/OperationsStatusPanel.test.tsx src/features/more/MorePage.test.tsx src/api/client.test.ts`

Expected: module/method failures.

- [ ] **Step 4: Implement strict decoder and compact status panel**

The panel shows last completed session, current step, next due time, backup/restore state, SIP/company-action/SEC coverage, and natural maturity counters. It distinguishes `unavailable`, `partial`, `stale`, and `healthy`; it never invents progress or exposes provider payloads.

- [ ] **Step 5: Write production static-serving RED tests and implement**

Tests build a temp `frontend/dist`, assert `/today` and `/stocks/AAPL` return `index.html`, hashed assets return exact files, missing assets return 404, `/api/v1/health` remains JSON, and symlinked/oversized roots are rejected. `create_app(frontend_dist=...)` mounts only an explicitly validated build directory; CLI `serve` passes the repository `frontend/dist` path.

- [ ] **Step 6: Verify Task 8 GREEN and commit**

Run: `backend/.venv/bin/pytest backend/tests/api/test_operations_endpoints.py backend/tests/api/test_health.py -q`

Run: `cd frontend && npm test -- --run src/features/more/OperationsStatusPanel.test.tsx src/features/more/MorePage.test.tsx src/api/client.test.ts && npm run typecheck && npm run build`

```bash
git add backend/src/us_stock_quant/api frontend/src
git commit -m "feat: expose local operations status"
```

---

### Task 9: Complete local acceptance, CI, and operations documentation

**Files:**
- Create: `docs/operations/local-runtime.md`
- Create: `docs/operations/market-evidence.md`
- Create: `docs/operations/backup-restore.md`
- Modify: `README.md`
- Modify: `.github/workflows/ci.yml`
- Modify: `scripts/verify-no-secret.mjs`
- Create: `backend/tests/integration/test_personal_research_operations.py`
- Modify: `backend/tests/integration/test_official_provider_smoke.py`
- Create: `frontend/e2e/operations-status.spec.ts`

**Interfaces:**
- Produces documented install/status/uninstall/backup/restore/provider-entitlement procedures.
- Produces one offline end-to-end integration proving operations → receipt/context → formal unavailable/available → backup/restore.
- Produces opt-in live smoke that sends only public symbols and never logs credentials.

- [ ] **Step 1: Write end-to-end RED test**

```python
def test_due_run_publishes_real_products_and_restores_exact_state(tmp_path: Path) -> None:
    app = personal_runtime(tmp_path, providers=OFFLINE_AUTHORITATIVE_FIXTURES)
    run = app.operations.run_due(FIXED_NOW)
    assert run.status == "succeeded"
    assert app.operations.status().last_completed_session == FIXED_SESSION
    assert app.market_evidence.formal_vwap_status() == "available"
    backup = app.backups.create("daily")
    restored = app.backups.restore(backup.id, tmp_path / "restored")
    active = app.data.active_snapshot(DataMode.LIVE)
    manifest = app.data.manifest_for_snapshot(active.id, DataMode.LIVE)
    assert restored.snapshot_checksum == manifest["metadata"]["dataset_checksum"]
```

- [ ] **Step 2: Run RED and close integration gaps**

Run: `backend/.venv/bin/pytest backend/tests/integration/test_personal_research_operations.py -q`

Expected: fail because `Container` does not yet expose one or more of `operations`, `market_evidence`, or `backups`; connect those exact production constructor arguments and rerun without test-only branches.

- [ ] **Step 3: Add CI gates and documentation**

CI runs migration/frozen-schema tests, provider fixture tests, operations/backup integration, full backend, frontend tests/typecheck/build, Playwright, Ruff, secret scanner, and `git diff --check`. Live provider smoke remains opt-in and is not falsely reported as executed in ordinary CI.

Documentation states exact environment variable names without values, launchd commands, safe status interpretation, how to distinguish entitlement from rate limit, backup retention, restore drill, and the no-broker/no-private-provider-payload boundary.

- [ ] **Step 4: Run complete offline verification**

Run: `make verify-all`

Expected: all backend/frontend/E2E tests pass; only explicitly marked official-provider live smoke may skip.

Run: `backend/.venv/bin/ruff check backend/src backend/tests`

Run: `node scripts/verify-no-secret.mjs`

Run: `git diff --check`

Expected: all commands exit 0 and no credential patterns are reported.

- [ ] **Step 5: Perform user-authorized live acceptance without credential output**

After explicit approval to call providers with public symbols:

```text
us-stock-quant operations evidence-refresh --symbols AAPL,SPY --start 2026-08-17 --end 2026-08-21
us-stock-quant operations run-due
us-stock-quant backup create --kind daily
us-stock-quant backup restore <id> --target /private/tmp/northstar-restore-drill
```

Record only fixed safe status, receipt IDs/checksums, coverage counts, sessions, and restore integrity. If SIP entitlement is absent, acceptance records `authoritative_vwap_unavailable`; no IEX/synthetic fallback is allowed.

- [ ] **Step 6: Browser acceptance**

Start the production FastAPI/static frontend service and verify at desktop and mobile widths:

- operations card matches the API and shows no simulated progress;
- `/today` and `/stocks/INTC` still read the same immutable decision identity;
- unavailable formal evidence is explicit without hiding last-good real data;
- no horizontal overflow, duplicate accessible content, raw errors, keys, or DEMO labels.

- [ ] **Step 7: Commit Task 9**

```bash
git add README.md docs/operations .github/workflows/ci.yml scripts/verify-no-secret.mjs backend/tests/integration frontend/e2e
git commit -m "docs: complete personal research operations"
```

- [ ] **Step 8: Final branch verification and PR preparation**

Run fresh `make verify-all`, secret scan, `git diff --check us-stock/main...HEAD`, and confirm `git status --porcelain` is empty. Push `codex/personal-research-operations`, open a PR against `main`, and monitor Required CI until every required check succeeds. Do not call the PR ready while any check is pending or failed.
