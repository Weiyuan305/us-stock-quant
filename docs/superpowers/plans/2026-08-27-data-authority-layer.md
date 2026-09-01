# Data Authority Layer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the current Yahoo/demo-seeded LIVE snapshot path with an immutable, licensed, point-in-time data authority built from Alpaca SIP, Massive, SEC, historical membership, and corroborated corporate actions.

**Architecture:** Keep the existing snapshot store and market-evidence receipt machinery, but add one content-addressed `DataAuthorityManifest` that binds provider usage grants, raw evidence receipts, historical universe identity, SEC availability, exclusions, and reconciliation results. `DailySnapshotCoordinator` will consume focused authority services and `LivePublicationService` will persist the manifest atomically with the snapshot; downstream research will trust only the manifest checksum rather than ad-hoc provider metadata.

**Tech Stack:** Python 3.12, dataclasses, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, pandas, httpx, SQLite, pytest, Ruff, existing `SnapshotStore` and market-evidence receipt store.

## Global Constraints

- Python remains `>=3.12,<3.13`; do not introduce a second Python runtime.
- LIVE decisions use Alpaca SIP as primary price evidence and Massive as independent corroboration.
- SEC facts are usable only at their recorded `available_at`; future facts must fail closed.
- Historical membership includes exits and delisted symbols; current membership must never be backfilled into history.
- No Demo data, `DemoProvider`, generated neutral values, or silent fallback may enter a LIVE authority manifest.
- No broker order submission or broker credentials are added.
- Raw bytes are stored only when the active usage grant explicitly permits `raw_storage`.
- Every persisted authority object is immutable and content-addressed with canonical SHA-256.
- Provider secrets must never enter manifests, logs, exceptions, API responses, test snapshots, or committed fixtures.
- A single-symbol data failure is recorded as a symbol exclusion; it must not invalidate unrelated symbols.
- Preserve the existing dirty worktree. Before implementation, use a clean isolated worktree containing commits `04b7dfb` and `1a88e44`, or first commit the already-reviewed pending changes. Never reset, clean, or stash them implicitly.

## File Structure

### New files

- `backend/src/us_stock_quant/domain/data_authority.py` — immutable provider grants, source evidence and manifest contracts.
- `backend/src/us_stock_quant/application/data_usage_authority.py` — resolves user-attested license grants for a requested purpose.
- `backend/src/us_stock_quant/application/authoritative_market_data.py` — builds adjusted Alpaca SIP bars from receipts and confirmed actions.
- `backend/src/us_stock_quant/application/market_reconciliation.py` — compares Alpaca and Massive by session and symbol.
- `backend/src/us_stock_quant/infrastructure/data_authority_repositories.py` — persists and reloads immutable manifests.
- `backend/src/us_stock_quant/infrastructure/massive_evidence_provider.py` — captures Massive raw daily bars using the common evidence receipt contract.
- `backend/src/us_stock_quant/infrastructure/research_universe_provider.py` — validates the production research-universe configuration.
- `backend/src/us_stock_quant/infrastructure/sec_evidence_store.py` — immutable SEC raw-page store gated by usage authority.
- `backend/src/us_stock_quant/infrastructure/data_authority_schema_v0022.py` — runtime schema parity and immutable-trigger audit.
- `backend/alembic/versions/20260827_0022_data_authority.py` — schema migration.
- `backend/tests/domain/test_data_authority.py`
- `backend/tests/application/test_data_usage_authority.py`
- `backend/tests/application/test_authoritative_market_data.py`
- `backend/tests/application/test_market_reconciliation.py`
- `backend/tests/infrastructure/test_data_authority_migration.py`
- `backend/tests/infrastructure/test_data_authority_repositories.py`
- `backend/tests/infrastructure/test_massive_evidence_provider.py`
- `backend/tests/infrastructure/test_research_universe_provider.py`
- `backend/tests/infrastructure/test_sec_evidence_store.py`
- `backend/tests/api/test_provider_endpoints.py`
- `backend/tests/integration/test_live_data_authority.py`
- `backend/tests/scripts/test_verify_live_data_authority.py`
- `scripts/verify-live-data-authority.py` — local real-provider acceptance report.
- `data/reference/research-universe.json` — production research-universe configuration, separated from Demo fixtures.

### Existing files to modify

- `backend/src/us_stock_quant/domain/market_evidence.py` — admit Massive raw-bar requests.
- `backend/src/us_stock_quant/domain/fundamentals.py` — distinguish filing date, accepted time and usable time.
- `backend/src/us_stock_quant/domain/universe_history.py` — expand effective membership and measure daily/delisted price coverage.
- `backend/src/us_stock_quant/infrastructure/orm.py` — add usage-grant and authority-manifest ORM models.
- `backend/src/us_stock_quant/infrastructure/database.py` — install and audit v0022 authority triggers.
- `backend/src/us_stock_quant/infrastructure/schema_revision.py` — advance head to `20260827_0022`.
- `backend/src/us_stock_quant/infrastructure/sec_provider.py` — return facts plus captured evidence identities.
- `backend/src/us_stock_quant/application/data_coordinator.py` — compose only qualified authority services.
- `backend/src/us_stock_quant/application/live_publication.py` — publish authority manifest in the snapshot transaction.
- `backend/src/us_stock_quant/application/container.py` — wire Alpaca SIP primary, Massive verifier, SEC evidence and production universe.
- `backend/src/us_stock_quant/application/services.py` — expose authority status without recalculating it.
- `backend/src/us_stock_quant/api/schemas.py` — strict usage-grant and manifest response schemas.
- `backend/src/us_stock_quant/api/routes/providers.py` — create/list usage grants and read active authority.
- `backend/tests/domain/test_universe_history.py`
- `backend/tests/domain/test_fundamentals.py`
- `backend/tests/application/test_data_coordinator.py`
- `backend/tests/application/test_live_publication.py`
- `backend/tests/infrastructure/test_sec_provider.py`
- `backend/tests/integration/test_official_provider_smoke.py`
- `docs/operations.md` — license-grant and real acceptance instructions.

---

### Task 1: Define the immutable data-authority contract

**Files:**
- Create: `backend/src/us_stock_quant/domain/data_authority.py`
- Test: `backend/tests/domain/test_data_authority.py`

**Interfaces:**
- Produces: `DataPurpose`, `DataUsageGrant.create`, `SourceEvidence.create`, `DataAuthorityManifest.create`.
- Consumers: Tasks 2, 4, 6 and 7.

- [ ] **Step 1: Write failing canonicalization and permission tests**

```python
from datetime import UTC, datetime

import pytest

from us_stock_quant.domain.data_authority import (
    DataAuthorityManifest,
    DataUsageGrant,
    SourceEvidence,
)

NOW = datetime(2026, 8, 27, 12, tzinfo=UTC)


def _grant(provider: str, dataset: str) -> DataUsageGrant:
    return DataUsageGrant.create(
        provider=provider,
        dataset=dataset,
        license_attestation_id="a" * 64,
        permissions=("derived_storage", "historical_backtest", "live_decision", "raw_storage"),
        expires_at=datetime(2027, 8, 27, 12, tzinfo=UTC),
    )


def test_manifest_is_canonical_and_binds_every_source() -> None:
    source = SourceEvidence.create(
        grant=_grant("alpaca_sip", "us_equity_daily_bars"),
        purpose="live_decision",
        evidence_ids=("b" * 64,),
        row_count=2,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )
    manifest = DataAuthorityManifest.create(
        purpose="live_decision",
        as_of=NOW,
        universe_checksum="d" * 64,
        sources=(source,),
        exclusions=(),
    )

    assert manifest.schema_version == 1
    assert manifest.sources == (source,)
    assert len(manifest.checksum) == 64
    assert manifest == DataAuthorityManifest.create(
        purpose="live_decision",
        as_of=NOW,
        universe_checksum="d" * 64,
        sources=(source,),
        exclusions=(),
    )


def test_source_rejects_a_purpose_not_present_in_the_grant() -> None:
    grant = DataUsageGrant.create(
        provider="sec_edgar",
        dataset="company_facts",
        license_attestation_id="a" * 64,
        permissions=("derived_storage", "live_decision"),
        expires_at=datetime(2027, 8, 27, 12, tzinfo=UTC),
    )

    with pytest.raises(ValueError, match="purpose is not permitted"):
        SourceEvidence.create(
            grant=grant,
            purpose="historical_backtest",
            evidence_ids=("b" * 64,),
            row_count=1,
            latest_available_at=NOW,
            content_checksum="c" * 64,
        )


def test_manifest_rejects_a_grant_expired_at_its_as_of_time() -> None:
    source = SourceEvidence.create(
        grant=DataUsageGrant.create(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            license_attestation_id="a" * 64,
            permissions=("live_decision",),
            expires_at=NOW,
        ),
        purpose="live_decision",
        evidence_ids=("b" * 64,),
        row_count=1,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )

    with pytest.raises(ValueError, match="grant is expired"):
        DataAuthorityManifest.create(
            purpose="live_decision",
            as_of=NOW,
            universe_checksum="d" * 64,
            sources=(source,),
            exclusions=(),
        )
```

- [ ] **Step 2: Run the tests and verify the missing module failure**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_data_authority.py -q`

Expected: FAIL during collection with `ModuleNotFoundError: us_stock_quant.domain.data_authority`.

- [ ] **Step 3: Implement strict content-addressed domain types**

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from us_stock_quant.domain.signals import canonical_checksum

DataPurpose = Literal["live_decision", "historical_backtest"]
DataPermission = Literal[
    "live_decision", "historical_backtest", "raw_storage", "derived_storage"
]
_PERMISSIONS = frozenset(
    {"live_decision", "historical_backtest", "raw_storage", "derived_storage"}
)


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} is invalid")
    return value.astimezone(UTC)


def _sha(value: str, field: str) -> str:
    if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"{field} is invalid")
    return value


@dataclass(frozen=True, slots=True)
class DataUsageGrant:
    provider: str
    dataset: str
    license_attestation_id: str
    permissions: tuple[DataPermission, ...]
    expires_at: datetime
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        provider: str,
        dataset: str,
        license_attestation_id: str,
        permissions: tuple[DataPermission, ...],
        expires_at: datetime,
    ) -> DataUsageGrant:
        normalized = tuple(sorted(set(permissions)))
        if not provider or not dataset or not normalized or not set(normalized) <= _PERMISSIONS:
            raise ValueError("data usage grant is invalid")
        expiry = _aware(expires_at, "grant expiry")
        payload = {
            "provider": provider,
            "dataset": dataset,
            "license_attestation_id": _sha(license_attestation_id, "attestation"),
            "permissions": list(normalized),
            "expires_at": expiry,
        }
        return cls(provider, dataset, payload["license_attestation_id"], normalized, expiry, canonical_checksum(payload))


@dataclass(frozen=True, slots=True)
class SourceEvidence:
    grant: DataUsageGrant
    purpose: DataPurpose
    evidence_ids: tuple[str, ...]
    row_count: int
    latest_available_at: datetime
    content_checksum: str
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        grant: DataUsageGrant,
        purpose: DataPurpose,
        evidence_ids: tuple[str, ...],
        row_count: int,
        latest_available_at: datetime,
        content_checksum: str,
    ) -> SourceEvidence:
        if purpose not in grant.permissions:
            raise ValueError("data purpose is not permitted")
        identities = tuple(sorted({_sha(value, "evidence identity") for value in evidence_ids}))
        if not identities or type(row_count) is not int or row_count <= 0:
            raise ValueError("source evidence is invalid")
        available = _aware(latest_available_at, "latest available time")
        content = _sha(content_checksum, "source content")
        payload = {
            "grant_checksum": grant.checksum,
            "purpose": purpose,
            "evidence_ids": list(identities),
            "row_count": row_count,
            "latest_available_at": available,
            "content_checksum": content,
        }
        return cls(grant, purpose, identities, row_count, available, content, canonical_checksum(payload))


@dataclass(frozen=True, slots=True)
class DataAuthorityManifest:
    schema_version: int
    purpose: DataPurpose
    as_of: datetime
    universe_checksum: str
    sources: tuple[SourceEvidence, ...]
    exclusions: tuple[tuple[str, str], ...]
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        purpose: DataPurpose,
        as_of: datetime,
        universe_checksum: str,
        sources: tuple[SourceEvidence, ...],
        exclusions: tuple[tuple[str, str], ...],
    ) -> DataAuthorityManifest:
        observed = _aware(as_of, "manifest as-of")
        ordered_sources = tuple(sorted(sources, key=lambda item: (item.grant.provider, item.grant.dataset)))
        identities = [(item.grant.provider, item.grant.dataset) for item in ordered_sources]
        if not ordered_sources or len(identities) != len(set(identities)):
            raise ValueError("manifest sources are invalid")
        if any(item.grant.expires_at <= observed for item in ordered_sources):
            raise ValueError("data usage grant is expired")
        ordered_exclusions = tuple(sorted(set(exclusions)))
        payload = {
            "schema_version": 1,
            "purpose": purpose,
            "as_of": observed,
            "universe_checksum": _sha(universe_checksum, "universe checksum"),
            "source_checksums": [item.checksum for item in ordered_sources],
            "exclusions": [list(item) for item in ordered_exclusions],
        }
        return cls(1, purpose, observed, payload["universe_checksum"], ordered_sources, ordered_exclusions, canonical_checksum(payload))
```

- [ ] **Step 4: Run focused tests and Ruff**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_data_authority.py -q`

Expected: PASS.

Run: `backend/.venv/bin/ruff check backend/src/us_stock_quant/domain/data_authority.py backend/tests/domain/test_data_authority.py`

Expected: `All checks passed!`.

- [ ] **Step 5: Commit the domain contract**

```bash
git add backend/src/us_stock_quant/domain/data_authority.py backend/tests/domain/test_data_authority.py
git commit -m "feat: define immutable data authority contract"
```

### Task 2: Persist usage grants and authority manifests immutably

**Files:**
- Create: `backend/src/us_stock_quant/application/data_usage_authority.py`
- Create: `backend/src/us_stock_quant/infrastructure/data_authority_repositories.py`
- Create: `backend/src/us_stock_quant/infrastructure/data_authority_schema_v0022.py`
- Create: `backend/alembic/versions/20260827_0022_data_authority.py`
- Create: `backend/tests/application/test_data_usage_authority.py`
- Create: `backend/tests/infrastructure/test_data_authority_migration.py`
- Create: `backend/tests/infrastructure/test_data_authority_repositories.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Modify: `backend/src/us_stock_quant/infrastructure/schema_revision.py`

**Interfaces:**
- Consumes: Task 1 domain types.
- Produces: `DataUsageAuthorityService.register`, `DataUsageAuthorityService.resolve`, `DataAuthorityRepository.add`, `DataAuthorityRepository.for_snapshot`.
- Consumers: Tasks 4, 6 and 7.

- [ ] **Step 1: Write failing migration, immutability and grant-resolution tests**

```python
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.infrastructure.database import Database


def test_usage_grant_requires_an_active_matching_attestation(tmp_path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    service = DataUsageAuthorityService(database, clock=lambda: datetime(2026, 8, 27, tzinfo=UTC))

    with pytest.raises(LookupError, match="active license attestation"):
        service.register(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            license_attestation_id="a" * 64,
            permissions=("live_decision", "raw_storage"),
        )


def test_usage_authority_rows_are_immutable(initialized_database, active_license_id) -> None:
    service = DataUsageAuthorityService(
        initialized_database,
        clock=lambda: datetime(2026, 8, 27, tzinfo=UTC),
    )
    created = service.register(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id=active_license_id,
        permissions=("live_decision", "raw_storage"),
    )

    with initialized_database.engine.begin() as connection:
        with pytest.raises(Exception, match="data_usage_authorities is immutable"):
            connection.execute(
                text("UPDATE data_usage_authorities SET dataset='forged' WHERE id=:id"),
                {"id": created.checksum},
            )
```

Add migration assertions that Alembic head is `20260827_0022`, the three new tables exist, foreign keys are enabled, and both `UPDATE` and `DELETE` triggers reject mutation.

- [ ] **Step 2: Run focused tests and verify table/module failures**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_data_usage_authority.py backend/tests/infrastructure/test_data_authority_migration.py backend/tests/infrastructure/test_data_authority_repositories.py -q`

Expected: FAIL because the service, repository and v0022 tables do not exist.

- [ ] **Step 3: Add ORM entities and migration**

Add these ORM contracts to `orm.py` and create matching Alembic tables:

```python
class DataUsageAuthorityORM(Base):
    __tablename__ = "data_usage_authorities"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_data_usage_authority_checksum"),
        UniqueConstraint(
            "provider", "dataset", "license_attestation_id", "checksum",
            name="uq_data_usage_authority_identity",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(128), index=True)
    dataset: Mapped[str] = mapped_column(String(128), index=True)
    license_attestation_id: Mapped[str] = mapped_column(
        ForeignKey("data_license_attestations.id", ondelete="RESTRICT")
    )
    permissions_json: Mapped[list[str]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DataAuthorityManifestORM(Base):
    __tablename__ = "data_authority_manifests"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "purpose", name="uq_data_authority_snapshot_purpose"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(32))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    universe_checksum: Mapped[str] = mapped_column(String(64))
    manifest_json: Mapped[dict[str, object]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DataAuthoritySourceORM(Base):
    __tablename__ = "data_authority_sources"
    __table_args__ = (
        UniqueConstraint("manifest_id", "provider", "dataset", name="uq_data_authority_source"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    manifest_id: Mapped[str] = mapped_column(
        ForeignKey("data_authority_manifests.id", ondelete="RESTRICT"), index=True
    )
    usage_authority_id: Mapped[str] = mapped_column(
        ForeignKey("data_usage_authorities.id", ondelete="RESTRICT")
    )
    provider: Mapped[str] = mapped_column(String(128), index=True)
    dataset: Mapped[str] = mapped_column(String(128))
    source_json: Mapped[dict[str, object]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
```

The migration must create immutable `BEFORE UPDATE` and `BEFORE DELETE` triggers for all three tables. Set `CURRENT_SCHEMA_REVISION = "20260827_0022"`, register the tables in `IMMUTABLE_TABLES`, and have `Database.initialize()` call `assert_data_authority_schema_v0022(connection, require_triggers=True)` after trigger installation.

- [ ] **Step 4: Implement resolution and repository serialization**

`DataUsageAuthorityService.resolve(provider, dataset, purpose, now)` must select the newest active matching `DataLicenseAttestationORM`, then the newest `DataUsageAuthorityORM` whose permission contains `purpose`. It returns `DataUsageGrant.create`; missing, expired or mismatched records raise `LookupError("active data usage authority was not found")`.

`DataAuthorityRepository.add(session, snapshot_id, manifest, created_at)` must insert one manifest and one row per source in the caller's transaction. A snapshot may have one `live_decision` and one `historical_backtest` manifest; `(snapshot_id, purpose)` is unique. If the same checksum already exists, every serialized field must match byte-for-byte or it raises `ValueError("immutable data authority conflict")`.

- [ ] **Step 5: Run migration, repository and full schema tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_data_usage_authority.py backend/tests/infrastructure/test_data_authority_migration.py backend/tests/infrastructure/test_data_authority_repositories.py backend/tests/infrastructure/test_runtime_backup.py -q`

Expected: PASS.

Run: `backend/.venv/bin/ruff check backend/src/us_stock_quant/application/data_usage_authority.py backend/src/us_stock_quant/infrastructure/data_authority_repositories.py backend/src/us_stock_quant/infrastructure/data_authority_schema_v0022.py backend/alembic/versions/20260827_0022_data_authority.py`

Expected: `All checks passed!`.

- [ ] **Step 6: Commit the persistence boundary**

```bash
git add backend/src/us_stock_quant/application/data_usage_authority.py backend/src/us_stock_quant/infrastructure/data_authority_repositories.py backend/src/us_stock_quant/infrastructure/data_authority_schema_v0022.py backend/src/us_stock_quant/infrastructure/orm.py backend/src/us_stock_quant/infrastructure/database.py backend/src/us_stock_quant/infrastructure/schema_revision.py backend/alembic/versions/20260827_0022_data_authority.py backend/tests/application/test_data_usage_authority.py backend/tests/infrastructure/test_data_authority_migration.py backend/tests/infrastructure/test_data_authority_repositories.py
git commit -m "feat: persist licensed data authority manifests"
```

### Task 3: Make the research universe production-only and survivorship-audited

**Files:**
- Create: `data/reference/research-universe.json`
- Create: `backend/src/us_stock_quant/infrastructure/research_universe_provider.py`
- Create: `backend/tests/infrastructure/test_research_universe_provider.py`
- Modify: `backend/src/us_stock_quant/domain/universe_history.py`
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/tests/domain/test_universe_history.py`
- Modify: `backend/tests/application/test_data_coordinator.py`

**Interfaces:**
- Produces: `expand_membership_by_session`, `assess_point_in_time_price_coverage`, `PointInTimeUniverseCoverage`.
- Consumers: Tasks 4 and 7.

- [ ] **Step 1: Add failing exit/delisted and Demo-boundary tests**

```python
def test_point_in_time_coverage_counts_exited_tickers() -> None:
    history = {
        date(2020, 1, 2): {"AAPL", "OLD"},
        date(2020, 1, 6): {"AAPL", "MSFT"},
    }
    sessions = (date(2020, 1, 2), date(2020, 1, 3), date(2020, 1, 6))
    available = {
        (date(2020, 1, 2), "AAPL"),
        (date(2020, 1, 2), "OLD"),
        (date(2020, 1, 3), "AAPL"),
        (date(2020, 1, 6), "AAPL"),
        (date(2020, 1, 6), "MSFT"),
    }

    coverage = assess_point_in_time_price_coverage(history, sessions, available)

    assert coverage.expected_pairs == 6
    assert coverage.available_pairs == 5
    assert coverage.missing_pairs == ((date(2020, 1, 3), "OLD"),)
    assert coverage.exited_tickers == ("OLD",)
```

Add a container test asserting the LIVE coordinator's universe source is not `DemoProvider` and its configuration path is `data/reference/research-universe.json`.

- [ ] **Step 2: Run focused tests and verify failures**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_universe_history.py backend/tests/application/test_data_coordinator.py -q`

Expected: FAIL because the point-in-time coverage API and production universe file do not exist.

- [ ] **Step 3: Implement exact membership expansion**

```python
@dataclass(frozen=True, slots=True)
class PointInTimeUniverseCoverage:
    expected_pairs: int
    available_pairs: int
    ratio: float
    missing_pairs: tuple[tuple[date, str], ...]
    exited_tickers: tuple[str, ...]


def expand_membership_by_session(
    history: Mapping[date, AbstractSet[str]], sessions: tuple[date, ...]
) -> dict[date, frozenset[str]]:
    changes = sorted((effective, frozenset(_ticker(t) for t in tickers)) for effective, tickers in history.items())
    result: dict[date, frozenset[str]] = {}
    for session in tuple(sorted(set(sessions))):
        eligible = [members for effective, members in changes if effective <= session]
        if eligible:
            result[session] = eligible[-1]
    return result


def assess_point_in_time_price_coverage(
    history: Mapping[date, AbstractSet[str]],
    sessions: tuple[date, ...],
    available_pairs: AbstractSet[tuple[date, str]],
) -> PointInTimeUniverseCoverage:
    expanded = expand_membership_by_session(history, sessions)
    expected = {(session, ticker) for session, members in expanded.items() for ticker in members}
    normalized_available = {(session, _ticker(ticker)) for session, ticker in available_pairs}
    missing = tuple(sorted(expected - normalized_available))
    latest = expanded[max(expanded)] if expanded else frozenset()
    historical = set().union(*expanded.values()) if expanded else set()
    exited = tuple(sorted(historical - set(latest)))
    return PointInTimeUniverseCoverage(
        expected_pairs=len(expected),
        available_pairs=len(expected & normalized_available),
        ratio=((len(expected & normalized_available) / len(expected)) if expected else 0.0),
        missing_pairs=missing,
        exited_tickers=exited,
    )
```

Copy the symbol/name/sector records from `data/demo/universe.json` into a new schema-versioned `data/reference/research-universe.json`; do not import `DemoProvider` in `DailySnapshotCoordinator`. Add a focused `ResearchUniverseProvider` in `infrastructure/research_universe_provider.py` that validates exact keys, unique normalized tickers and a file checksum.

- [ ] **Step 4: Run tests and verify the LIVE import boundary**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_universe_history.py backend/tests/infrastructure/test_research_universe_provider.py backend/tests/application/test_data_coordinator.py -q`

Expected: PASS.

Run: `rg -n "DemoProvider|data/demo" backend/src/us_stock_quant/application/data_coordinator.py backend/src/us_stock_quant/application/container.py`

Expected: no matches in the LIVE coordinator/wiring path.

- [ ] **Step 5: Commit the universe boundary**

```bash
git add data/reference/research-universe.json backend/src/us_stock_quant/domain/universe_history.py backend/src/us_stock_quant/infrastructure/research_universe_provider.py backend/src/us_stock_quant/application/data_coordinator.py backend/src/us_stock_quant/application/container.py backend/tests/domain/test_universe_history.py backend/tests/infrastructure/test_research_universe_provider.py backend/tests/application/test_data_coordinator.py
git commit -m "feat: audit point in time universe coverage"
```

### Task 4: Build authoritative adjusted bars from Alpaca SIP and confirmed actions

**Files:**
- Create: `backend/src/us_stock_quant/application/authoritative_market_data.py`
- Create: `backend/tests/application/test_authoritative_market_data.py`
- Modify: `backend/src/us_stock_quant/domain/market_evidence.py`

**Interfaces:**
- Consumes: `MarketEvidenceRepository`, `CorporateActionEvidenceService`, Task 2 grants, Task 3 coverage.
- Produces: `AuthoritativeMarketDataService.build -> MarketDatasetResult` with `bars`, receipt IDs, exclusions and checksum.
- Consumers: Tasks 5 and 7.

- [ ] **Step 1: Add failing split, dividend and single-source blocking tests**

```python
def test_confirmed_split_and_dividend_create_total_return_adjusted_bars() -> None:
    result = service.build(
        symbols=("ABC",),
        start=date(2026, 1, 2),
        end=date(2026, 1, 6),
        as_of=datetime(2026, 1, 7, tzinfo=UTC),
    )

    first = result.bars.sort_values("session").iloc[0]
    assert first["open"] == 100.0
    assert first["adjusted_open"] == pytest.approx(49.5)
    assert first["adjustment_factor"] == pytest.approx(0.495)
    assert result.primary_provider == "alpaca_sip"
    assert result.exclusions == ()


def test_unconfirmed_corporate_action_blocks_only_affected_symbol() -> None:
    result = service_with_single_source_action.build(
        symbols=("ABC", "MSFT"),
        start=date(2026, 1, 2),
        end=date(2026, 1, 6),
        as_of=datetime(2026, 1, 7, tzinfo=UTC),
    )

    assert result.bars["ticker"].unique().tolist() == ["MSFT"]
    assert result.exclusions == (("ABC", "corporate_action_unconfirmed"),)
```

Use a 2-for-1 split and a USD 1 dividend in the fixture. For dates before the split, the split factor is `1 / 2`; for dates before the dividend ex-date, the dividend factor is `(previous_close - 1) / previous_close`; cumulative adjustment is their product.

- [ ] **Step 2: Run focused tests and verify the missing service**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_authoritative_market_data.py -q`

Expected: FAIL during import.

- [ ] **Step 3: Implement capture, adjustment and symbol isolation**

Define:

```python
@dataclass(frozen=True, slots=True)
class MarketDatasetResult:
    bars: pd.DataFrame
    primary_provider: Literal["alpaca_sip"]
    primary_receipt_id: str
    corporate_action_receipt_ids: tuple[str, ...]
    exclusions: tuple[tuple[str, str], ...]
    checksum: str
```

`AuthoritativeMarketDataService.build(symbols, start, end, as_of, purpose)` must:

1. resolve `alpaca_sip/us_equity_daily_bars` for both the requested purpose and storage mode;
2. call `EvidenceRequest.sip_daily_bars(symbols, start, end)` and pass it to `MarketEvidenceRepository.capture`;
3. refresh Alpaca + Massive actions for the same symbols/range;
4. exclude only symbols with `conflict`, `ambiguous`, `late`, `incomplete` or `single_source` actions inside the requested period;
5. derive split/dividend adjustment factors in reverse chronological order using `Decimal` for action economics;
6. output raw and adjusted OHLC, raw volume, trade count, VWAP, `available_at`, receipt ID and action checksum;
7. reject duplicate `(session, ticker)`, non-finite values, out-of-range sessions and `available_at > as_of`;
8. compute the checksum from the explicit payload below.

```python
checksum = canonical_checksum(
    {
        "row_checksums": bars["row_checksum"].tolist(),
        "primary_receipt_id": receipt.id,
        "corporate_action_receipt_ids": list(coverage.receipt_ids),
        "corporate_action_match_checksums": [item.checksum for item in coverage.matches],
        "exclusions": [list(item) for item in exclusions],
    }
)
```

- [ ] **Step 4: Run focused and existing evidence tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_authoritative_market_data.py backend/tests/domain/test_market_evidence.py backend/tests/infrastructure/test_market_evidence_repositories.py backend/tests/application/test_corporate_action_evidence.py -q`

Expected: PASS.

- [ ] **Step 5: Commit the primary market authority**

```bash
git add backend/src/us_stock_quant/application/authoritative_market_data.py backend/src/us_stock_quant/domain/market_evidence.py backend/tests/application/test_authoritative_market_data.py
git commit -m "feat: build authoritative sip market dataset"
```

### Task 5: Capture Massive evidence and reconcile the second source

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/massive_evidence_provider.py`
- Create: `backend/src/us_stock_quant/application/market_reconciliation.py`
- Create: `backend/tests/infrastructure/test_massive_evidence_provider.py`
- Create: `backend/tests/application/test_market_reconciliation.py`
- Modify: `backend/src/us_stock_quant/domain/market_evidence.py`
- Modify: `backend/src/us_stock_quant/application/authoritative_market_data.py`

**Interfaces:**
- Produces: `EvidenceRequest.massive_daily_bars`, `MassiveBarsEvidenceProvider.fetch`, `MarketEvidenceReconciler.reconcile`.
- Extends: `MarketDatasetResult` with reconciliation evidence.

- [ ] **Step 1: Write failing request-scope and reconciliation tests**

```python
def test_reconciliation_is_per_symbol_and_session() -> None:
    result = MarketEvidenceReconciler(max_close_difference=0.005).reconcile(primary, secondary)

    assert result.coverage_ratio == pytest.approx(1.0)
    assert result.status_by_symbol == {"AAPL": "passed", "MSFT": "conflict"}
    assert result.exclusions == (("MSFT", "secondary_close_conflict"),)
    assert len(result.checksum) == 64


def test_massive_request_is_raw_and_content_addressed() -> None:
    request = EvidenceRequest.massive_daily_bars(
        symbols=("AAPL", "MSFT"),
        start=date(2026, 8, 20),
        end=date(2026, 8, 21),
    )

    assert request.provider == "massive_bars"
    assert request.adjustment == "raw"
    assert request.symbols == ("AAPL", "MSFT")
```

- [ ] **Step 2: Run tests and verify failures**

Run: `backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_massive_evidence_provider.py backend/tests/application/test_market_reconciliation.py -q`

Expected: FAIL because the Massive evidence provider and reconciler do not exist.

- [ ] **Step 3: Implement captured Massive pages**

Use the existing Massive aggregate endpoint with `adjusted=false`, `sort=asc`, `limit=50000`, HTTPS origin pinning, no credential query parameters, 16 MiB page limit, 100-page limit and cycle detection. Return the existing `CapturedEvidence` with `parser_version="massive-raw-bars-v1"`; therefore widen that field from a single `Literal` to `str` and validate it at repository boundaries.

Extend `EvidenceRequest.provider` and `_PROVIDERS` with `massive_bars`; update repository round-trip tests so both providers use the same immutable receipt store.

- [ ] **Step 4: Implement deterministic reconciliation**

```python
@dataclass(frozen=True, slots=True)
class MarketReconciliation:
    coverage_ratio: float
    status_by_symbol: dict[str, Literal["passed", "missing", "conflict"]]
    maximum_difference_by_symbol: dict[str, float | None]
    exclusions: tuple[tuple[str, str], ...]
    primary_receipt_id: str
    secondary_receipt_id: str
    checksum: str
```

Compare raw close values only on identical `(ticker, session)` keys. The difference is `abs(primary-secondary) / max(primary, secondary)`. A symbol passes only when every overlapping row is within 0.5% and the secondary covers at least 95% of the primary sessions. A missing or conflicting symbol is excluded individually. Store both receipt IDs and exact per-symbol maxima in the authority manifest.

- [ ] **Step 5: Run provider, repository and reconciliation tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_massive_evidence_provider.py backend/tests/application/test_market_reconciliation.py backend/tests/infrastructure/test_market_evidence_repositories.py -q`

Expected: PASS.

- [ ] **Step 6: Commit the independent market check**

```bash
git add backend/src/us_stock_quant/infrastructure/massive_evidence_provider.py backend/src/us_stock_quant/application/market_reconciliation.py backend/src/us_stock_quant/domain/market_evidence.py backend/src/us_stock_quant/application/authoritative_market_data.py backend/tests/infrastructure/test_massive_evidence_provider.py backend/tests/application/test_market_reconciliation.py backend/tests/infrastructure/test_market_evidence_repositories.py
git commit -m "feat: reconcile sip bars with massive evidence"
```

### Task 6: Persist exact SEC filing availability and evidence

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/sec_evidence_store.py`
- Create: `backend/tests/infrastructure/test_sec_evidence_store.py`
- Modify: `backend/src/us_stock_quant/domain/fundamentals.py`
- Modify: `backend/src/us_stock_quant/infrastructure/sec_provider.py`
- Modify: `backend/tests/domain/test_fundamentals.py`
- Modify: `backend/tests/infrastructure/test_sec_provider.py`

**Interfaces:**
- Produces: `FinancialFact.filing_date`, `accepted_at`, `available_at`; `SecEvidenceBundle`; `SecEvidenceStore.publish`.
- Consumers: Task 7 coordinator and manifest composer.

- [ ] **Step 1: Write failing accepted-time and future-leak tests**

```python
def test_sec_fact_preserves_filing_acceptance_and_availability() -> None:
    facts = SecFundamentalProvider.map_company_facts("AAPL", payload)
    fact = next(item for item in facts if item.accession == "0001")

    assert fact.filing_date == date(2026, 4, 30)
    assert fact.accepted_at == datetime(2026, 4, 30, 20, 15, tzinfo=UTC)
    assert fact.available_at == fact.accepted_at


def test_fact_is_not_usable_before_available_at() -> None:
    result = compute_company_fundamentals(
        [fact_available_at_2015],
        decision_time=datetime(2026, 4, 30, 20, 14, tzinfo=UTC),
        price=100.0,
    )

    assert result.factor_coverage == 0.0
```

Also test the conservative fallback: when SEC omits `accepted`, `available_at` is midnight America/New_York on the calendar day after `filing_date`, converted to UTC.

- [ ] **Step 2: Run tests and verify field failures**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_fundamentals.py backend/tests/infrastructure/test_sec_provider.py backend/tests/infrastructure/test_sec_evidence_store.py -q`

Expected: FAIL because the separate time fields and SEC evidence store are absent.

- [ ] **Step 3: Split the domain timestamps without compatibility ambiguity**

Replace `FinancialFact.filed_at: datetime` with:

```python
@dataclass(frozen=True, slots=True)
class FinancialFact:
    ticker: str
    cik: int
    taxonomy: str
    tag: str
    value: float
    unit: str
    start: date | None
    end: date
    fiscal_year: int
    fiscal_period: str
    form: str
    filing_date: date
    accepted_at: datetime | None
    available_at: datetime
    accession: str
    frame: str | None
```

Update all ordering and availability filters to use `available_at`. Update the stored `sec_facts` frame to include `filing_date`, `accepted_at`, and `available_at`; reject any row whose `available_at` is after the snapshot decision time.

- [ ] **Step 4: Capture and store SEC response evidence conditionally**

`SecFundamentalProvider.fundamentals_with_evidence(tickers, decision_time, latest_prices)` returns `SecEvidenceBundle(fundamentals, facts, pages, received_at, content_checksum)`. Each page records `kind` (`ticker_map` or `company_facts`), CIK when applicable, byte checksum and retrieval time.

`SecEvidenceStore.publish(bundle, allow_raw_storage)` stores raw pages under `runtime/sec-evidence/<content_checksum>/` only when `allow_raw_storage is True`. Otherwise it stores only a canonical manifest containing page checksums, URLs reduced to endpoint kind/CIK, row checksum and timestamps. It must reject symlinks, hardlinks, oversized pages and post-publication tampering using the same safe-file rules as `MarketEvidenceStore`.

- [ ] **Step 5: Run SEC domain, provider and storage tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_fundamentals.py backend/tests/infrastructure/test_sec_provider.py backend/tests/infrastructure/test_sec_evidence_store.py backend/tests/application/test_point_in_time.py -q`

Expected: PASS.

- [ ] **Step 6: Commit SEC point-in-time evidence**

```bash
git add backend/src/us_stock_quant/domain/fundamentals.py backend/src/us_stock_quant/infrastructure/sec_provider.py backend/src/us_stock_quant/infrastructure/sec_evidence_store.py backend/tests/domain/test_fundamentals.py backend/tests/infrastructure/test_sec_provider.py backend/tests/infrastructure/test_sec_evidence_store.py backend/tests/application/test_point_in_time.py
git commit -m "feat: bind sec facts to point in time evidence"
```

### Task 7: Publish one authority manifest with every LIVE snapshot

**Files:**
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Modify: `backend/src/us_stock_quant/application/live_publication.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/providers.py`
- Modify: `backend/tests/application/test_data_coordinator.py`
- Modify: `backend/tests/application/test_live_publication.py`
- Create: `backend/tests/api/test_provider_endpoints.py`
- Create: `backend/tests/integration/test_live_data_authority.py`

**Interfaces:**
- Consumes: Tasks 1–6.
- Produces: active snapshot with `authority_manifest_checksums`; `GET /api/providers/data-authority/active`.

- [ ] **Step 1: Write failing atomicity and no-fallback integration tests**

```python
import pytest
from sqlalchemy import func, select

from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.orm import DataAuthorityManifestORM, DataSnapshotORM


def test_live_publication_binds_authority_in_the_same_transaction(container) -> None:
    snapshot = container.live_publication.run(years=2)
    authorities = {
        item.purpose: item for item in container.data_authorities.for_snapshot(snapshot.id)
    }
    manifest = container.data.manifest_for_snapshot(snapshot.id, DataMode.LIVE)

    assert manifest["metadata"]["authority_manifest_checksums"] == {
        purpose: authority.checksum for purpose, authority in authorities.items()
    }
    assert set(authorities) == {"historical_backtest", "live_decision"}
    assert {source.grant.provider for source in authorities["live_decision"].sources} == {
        "alpaca_corporate_actions",
        "alpaca_sip",
        "massive_bars",
        "massive_corporate_actions",
        "nasdaq_trader",
        "sec_edgar",
        "sp500_reference",
        "us_treasury",
    }
    assert "yahoo-finance-free" not in str(authorities)
    assert "demo" not in str(authorities).lower()


def test_late_failure_publishes_neither_snapshot_nor_authority(container) -> None:
    container.live_publication.fail_at = "authority_manifest"

    with pytest.raises(RuntimeError, match="injected publication failure"):
        container.live_publication.run(years=2)

    with container.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(DataAuthorityManifestORM)) == 0
        assert session.scalar(select(func.count()).select_from(DataSnapshotORM)) == 0
```

Add API assertions that `formal_data_available` is derived from the persisted manifest and that per-symbol exclusions include exact safe reason codes without provider payloads or secrets.

- [ ] **Step 2: Run coordinator/publication/API tests and verify failures**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_data_coordinator.py backend/tests/application/test_live_publication.py backend/tests/integration/test_live_data_authority.py backend/tests/api/test_provider_endpoints.py -q`

Expected: FAIL because the coordinator still builds Yahoo bars and does not persist authority.

- [ ] **Step 3: Replace coordinator dependencies and compose the manifest**

Change `SnapshotCandidate` to carry `authorities: tuple[DataAuthorityManifest, ...]`. `DailySnapshotCoordinator.stage()` must:

1. load the production research universe;
2. build Alpaca/Massive reconciled bars;
3. obtain SEC facts plus evidence;
4. load historical membership and calculate daily/delisted price coverage;
5. build market/macro frames from qualified sources;
6. collect source evidence objects and symbol exclusions;
7. create separate `live_decision` and `historical_backtest` manifests from grants that explicitly permit each purpose;
8. include `{"live_decision": checksum, "historical_backtest": checksum}` in snapshot stable metadata before calculating the snapshot checksum.

The coordinator constructor must not accept `DemoProvider`, `YahooProvider`, a loose `close_validator`, or nullable SEC for the formal path. Missing required grants/providers returns a safe typed failure before staging a snapshot.

- [ ] **Step 4: Persist authority atomically and expose read-only status**

Inside the existing `LivePublicationService._publish()` transaction, insert the `DataSnapshotORM` first, then call `DataAuthorityRepository.add(session, snapshot.id, authority, created_at)` for both candidate manifests, then publish screening/decision records. Add `authority_manifest` to the failure injection points and verify rollback removes every row.

Expose:

```json
{
  "snapshot_id": "live-2026-08-26-0123456789",
  "authority_manifest_checksums": {
    "live_decision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "historical_backtest": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  },
  "formal_data_available": {
    "live_decision": true,
    "historical_backtest": true
  },
  "as_of": "2026-08-27T00:00:00Z",
  "sources": [
    "alpaca_sip/us_equity_daily_bars",
    "massive_bars/us_equity_daily_bars",
    "sec_edgar/company_facts",
    "sp500_reference/historical_membership"
  ],
  "exclusions": []
}
```

The API reads the persisted manifest and never reconstructs status from provider configuration.

- [ ] **Step 5: Run the complete backend suite and static checks**

Run: `backend/.venv/bin/python -m pytest backend/tests -q`

Expected: PASS with integration tests that require external credentials skipped unless explicitly enabled.

Run: `backend/.venv/bin/ruff check backend/src backend/tests scripts`

Expected: `All checks passed!`.

Run: `backend/.venv/bin/ruff format --check backend/src backend/tests scripts`

Expected: no files require formatting.

- [ ] **Step 6: Commit the atomic LIVE authority path**

```bash
git add backend/src/us_stock_quant/application/data_coordinator.py backend/src/us_stock_quant/application/live_publication.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/application/services.py backend/src/us_stock_quant/api/schemas.py backend/src/us_stock_quant/api/routes/providers.py backend/tests/application/test_data_coordinator.py backend/tests/application/test_live_publication.py backend/tests/integration/test_live_data_authority.py backend/tests/api/test_provider_endpoints.py
git commit -m "feat: publish authoritative live data snapshots"
```

### Task 8: Add real-provider acceptance and operational evidence

**Files:**
- Create: `scripts/verify-live-data-authority.py`
- Modify: `backend/tests/integration/test_official_provider_smoke.py`
- Modify: `docs/operations.md`

**Interfaces:**
- Consumes: active manifest endpoint and current SQLite runtime.
- Produces: redacted JSON acceptance report and non-zero exit on any formal-data failure.

- [ ] **Step 1: Write failing script tests before the script**

Add subprocess tests with a temporary SQLite runtime and stub API payloads. Required failure cases are: Demo provider present, Yahoo primary present, missing SIP receipt, missing Massive receipt, expired grant, SEC fact after `as_of`, incomplete historical/delisted coverage, checksum mismatch, and a secret-like key in serialized output.

The successful fixture must assert exactly these top-level fields:

```python
assert set(report) == {
    "authority_manifest_checksums",
    "as_of",
    "formal_data_available",
    "latest_session",
    "provider_receipts",
    "reconciliation",
    "sec_point_in_time",
    "universe_coverage",
    "symbol_exclusions",
}
```

- [ ] **Step 2: Run the script tests and verify the missing-script failure**

Run: `backend/.venv/bin/python -m pytest backend/tests/scripts/test_verify_live_data_authority.py -q`

Expected: FAIL because `scripts/verify-live-data-authority.py` does not exist.

- [ ] **Step 3: Implement the redacted verifier**

The script must open the configured runtime read-only, load the active LIVE snapshot and its persisted authority manifest, recalculate every checksum, verify receipt files, verify usage-grant expiry, confirm latest completed XNYS session, assert no future SEC fact, and print one canonical JSON object. It must never print environment values or raw provider bodies. Exit codes are fixed: `0` passed, `2` authority incomplete, `3` integrity failure, `4` runtime unavailable.

- [ ] **Step 4: Document exact local real acceptance commands**

Add to `docs/operations.md`:

```bash
backend/.venv/bin/python -m us_stock_quant.cli db-upgrade
NORTHSTAR_LIVE_SMOKE=1 backend/.venv/bin/python -m pytest backend/tests/integration/test_official_provider_smoke.py -q
backend/.venv/bin/python -m us_stock_quant.cli refresh-live --years 10
backend/.venv/bin/python scripts/verify-live-data-authority.py --runtime runtime
```

State that a skipped official-provider test is not a pass, a partial manifest is not formal-data success, runtime reports are local artifacts and must not be committed, and an external entitlement failure must identify the provider/dataset without exposing credentials.

- [ ] **Step 5: Run CI-equivalent checks**

Run: `backend/.venv/bin/python -m pytest backend/tests -q`

Expected: PASS.

Run: `backend/.venv/bin/ruff check backend/src backend/tests scripts`

Expected: `All checks passed!`.

Run: `backend/.venv/bin/ruff format --check backend/src backend/tests scripts`

Expected: no formatting changes.

Run: `git diff --check`

Expected: no output.

- [ ] **Step 6: Run the real provider acceptance**

Run: `NORTHSTAR_LIVE_SMOKE=1 backend/.venv/bin/python -m pytest backend/tests/integration/test_official_provider_smoke.py -q`

Expected: every configured Alpaca SIP, Massive and SEC test executes and passes; no required test is skipped.

Run: `backend/.venv/bin/python -m us_stock_quant.cli refresh-live --years 10`

Expected: command exits 0 and publishes a LIVE snapshot for the latest completed XNYS session.

Run: `backend/.venv/bin/python scripts/verify-live-data-authority.py --runtime runtime`

Expected: exit 0 and JSON containing `"formal_data_available":true` with no Demo/Yahoo primary source and no integrity errors.

- [ ] **Step 7: Commit operations and verification**

```bash
git add scripts/verify-live-data-authority.py backend/tests/scripts/test_verify_live_data_authority.py backend/tests/integration/test_official_provider_smoke.py docs/operations.md
git commit -m "test: verify live data authority end to end"
```

## Final Review Gate

Before opening a PR, run these commands from the repository root:

```bash
backend/.venv/bin/python -m pytest backend/tests -q
backend/.venv/bin/ruff check backend/src backend/tests scripts
backend/.venv/bin/ruff format --check backend/src backend/tests scripts
git diff --check
git status --short
```

Then run the three real-provider commands from Task 8. Record, without secrets:

- local commit SHA;
- Python version;
- Alembic head;
- latest completed XNYS session;
- active snapshot ID and authority checksum;
- source receipt IDs;
- universe and delisted coverage ratios;
- reconciliation maximum differences;
- excluded symbols and safe reason codes;
- exact test counts, passes, skips and failures.

Do not call the data-authority layer complete if an official-provider test skipped, the active manifest is partial, any required license grant is absent/expired, or the real verifier exits non-zero.
