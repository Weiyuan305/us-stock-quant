from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.domain.data_authority import DataAuthorityManifest, SourceEvidence
from us_stock_quant.domain.data_bootstrap import (
    AuthorityReadiness,
    BootstrapTask,
    SourceReceipt,
    UniverseSnapshotEvidence,
)
from us_stock_quant.infrastructure.data_authority_repositories import (
    DataAuthorityRepository,
)
from us_stock_quant.infrastructure.data_bootstrap_repositories import DataBootstrapRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import DataLicenseAttestationORM, DataSnapshotORM

NOW = datetime(2026, 8, 27, 12, tzinfo=UTC)
LICENSE_ID = "a" * 64


def _database(tmp_path) -> Database:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    with database.session_factory.begin() as session:
        session.add(
            DataLicenseAttestationORM(
                id=LICENSE_ID,
                provider="alpaca_sip",
                usage_scope="private_research",
                terms_url="https://licenses.example/alpaca",
                document_checksum="b" * 64,
                private_research_permitted=True,
                source="user_attested",
                checksum=LICENSE_ID,
                expires_at=datetime(2027, 8, 27, 12, tzinfo=UTC),
                created_at=datetime(2026, 8, 1, tzinfo=UTC),
            )
        )
        session.add(
            DataSnapshotORM(
                id="snapshot-1",
                mode="live",
                state="fresh",
                latest_session=date(2026, 8, 27),
                manifest_json={},
                checksum="c" * 64,
                active=False,
                created_at=NOW,
            )
        )
    return database


def _manifest(database: Database) -> DataAuthorityManifest:
    grant = DataUsageAuthorityService(database, clock=lambda: NOW).register(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id=LICENSE_ID,
        permissions=("live_decision", "raw_storage"),
    )
    source = SourceEvidence.create(
        grant=grant,
        purpose="live_decision",
        evidence_ids=("d" * 64, "e" * 64),
        row_count=120,
        latest_available_at=NOW,
        content_checksum="f" * 64,
    )
    return DataAuthorityManifest.create(
        purpose="live_decision",
        as_of=NOW,
        universe_checksum="1" * 64,
        sources=(source,),
        exclusions=(("HALT", "trading_halt"),),
    )


def test_repository_round_trips_one_manifest_per_snapshot_purpose(tmp_path) -> None:
    database = _database(tmp_path)
    manifest = _manifest(database)
    repository = DataAuthorityRepository()

    with database.session_factory.begin() as session:
        repository.add(
            session,
            snapshot_id="snapshot-1",
            manifest=manifest,
            created_at=NOW,
        )
        repository.add(
            session,
            snapshot_id="snapshot-1",
            manifest=manifest,
            created_at=NOW,
        )

    with database.session_factory() as session:
        assert (
            repository.for_snapshot(
                session,
                snapshot_id="snapshot-1",
                purpose="live_decision",
            )
            == manifest
        )


def test_repository_rejects_reused_checksum_with_different_content(tmp_path) -> None:
    database = _database(tmp_path)
    manifest = _manifest(database)
    repository = DataAuthorityRepository()
    with database.session_factory.begin() as session:
        repository.add(
            session,
            snapshot_id="snapshot-1",
            manifest=manifest,
            created_at=NOW,
        )

    forged = replace(manifest, universe_checksum="2" * 64)
    with pytest.raises(ValueError, match="immutable data authority conflict"):
        with database.session_factory.begin() as session:
            repository.add(
                session,
                snapshot_id="snapshot-1",
                manifest=forged,
                created_at=NOW,
            )


def test_repository_round_trips_v2_manifest_and_keeps_v1_reload(tmp_path) -> None:
    database = _database(tmp_path)
    grant = DataUsageAuthorityService(database, clock=lambda: NOW).register(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id=LICENSE_ID,
        permissions=("historical_backtest", "raw_storage"),
    )
    source = SourceEvidence.create(
        grant=grant,
        purpose="historical_backtest",
        evidence_ids=("d" * 64,),
        row_count=2518,
        latest_available_at=NOW,
        content_checksum="e" * 64,
    )
    task = BootstrapTask.create(
        provider=grant.provider,
        dataset=grant.dataset,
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
        raw_sha256="f" * 64,
        normalized_sha256="1" * 64,
        parser_version="alpaca-sip-daily-v1",
        license_ref=LICENSE_ID,
        row_count=2518,
    )
    universe = UniverseSnapshotEvidence.create(
        as_of=NOW.date(),
        source_revision="123456789",
        revision_timestamp=NOW,
        members_sha256="2" * 64,
        attribution="Wikipedia contributors",
        license_url="https://creativecommons.org/licenses/by-sa/4.0/",
        reconstruction_version="wikimedia-sp500-v1",
    )
    readiness = AuthorityReadiness.create(
        state="ready",
        eligible_symbols=("INTC",),
        blocked_symbols=(),
        completed=1,
        total=1,
        next_retry_at=None,
    )
    manifest = DataAuthorityManifest.create_v2(
        purpose="historical_backtest",
        as_of=NOW,
        universe_checksum=universe.members_sha256,
        sources=(source,),
        exclusions=(),
        receipts=(receipt,),
        reconciliations=(),
        universe=universe,
        readiness=readiness,
        parent_manifest_id=None,
    )
    DataBootstrapRepository(database).complete(receipt, observed_at=NOW)
    repository = DataAuthorityRepository()
    with database.session_factory.begin() as session:
        repository.add(
            session,
            snapshot_id="snapshot-1",
            manifest=manifest,
            created_at=NOW,
        )

    with database.session_factory() as session:
        restored = repository.for_snapshot(
            session,
            snapshot_id="snapshot-1",
            purpose="historical_backtest",
        )

    assert restored == manifest
