from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataLicenseAttestationORM,
    DataUsageAuthorityORM,
)

NOW = datetime(2026, 8, 27, 12, tzinfo=UTC)
EXPIRY = datetime(2027, 8, 27, 12, tzinfo=UTC)
LICENSE_ID = "a" * 64


def _seed_license(database: Database, *, provider: str = "alpaca_sip") -> None:
    with database.session_factory.begin() as session:
        session.add(
            DataLicenseAttestationORM(
                id=LICENSE_ID,
                provider=provider,
                usage_scope="private_research",
                terms_url=f"https://licenses.example/{provider}",
                document_checksum="b" * 64,
                private_research_permitted=True,
                source="user_attested",
                checksum=LICENSE_ID,
                expires_at=EXPIRY,
                created_at=datetime(2026, 8, 1, tzinfo=UTC),
            )
        )


def test_usage_grant_requires_an_active_matching_attestation(tmp_path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    service = DataUsageAuthorityService(database, clock=lambda: NOW)

    with pytest.raises(LookupError, match="active license attestation"):
        service.register(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            license_attestation_id=LICENSE_ID,
            permissions=("live_decision", "raw_storage"),
        )


def test_usage_grant_registers_idempotently_and_resolves_by_purpose(tmp_path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    _seed_license(database)
    service = DataUsageAuthorityService(database, clock=lambda: NOW)

    created = service.register(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id=LICENSE_ID,
        permissions=("raw_storage", "live_decision", "live_decision"),
    )
    repeated = service.register(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id=LICENSE_ID,
        permissions=("live_decision", "raw_storage"),
    )

    assert repeated == created
    assert created.permissions == ("live_decision", "raw_storage")
    assert (
        service.resolve(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            purpose="live_decision",
            now=NOW,
        )
        == created
    )

    with pytest.raises(LookupError, match="active data usage authority"):
        service.resolve(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            purpose="historical_backtest",
            now=NOW,
        )


def test_usage_authority_rows_are_immutable(tmp_path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    _seed_license(database)
    service = DataUsageAuthorityService(database, clock=lambda: NOW)
    created = service.register(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id=LICENSE_ID,
        permissions=("live_decision", "raw_storage"),
    )

    with database.engine.begin() as connection:
        with pytest.raises(Exception, match="data_usage_authorities is immutable"):
            connection.exec_driver_sql(
                "UPDATE data_usage_authorities SET dataset='forged' WHERE id=?",
                (created.checksum,),
            )
        with pytest.raises(Exception, match="data_usage_authorities is immutable"):
            connection.exec_driver_sql(
                "DELETE FROM data_usage_authorities WHERE id=?",
                (created.checksum,),
            )


def test_expired_usage_authority_cannot_resolve(tmp_path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    _seed_license(database)
    service = DataUsageAuthorityService(database, clock=lambda: NOW)
    service.register(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id=LICENSE_ID,
        permissions=("live_decision",),
    )

    with pytest.raises(LookupError, match="active data usage authority"):
        service.resolve(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            purpose="live_decision",
            now=datetime(2028, 8, 27, 12, tzinfo=UTC),
        )


def test_explicit_attestation_and_grant_are_written_atomically_and_idempotently(tmp_path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    service = DataUsageAuthorityService(database, clock=lambda: NOW)
    arguments = {
        "provider": "twelve_data_bars",
        "dataset": "us_equity_daily_bars",
        "terms_url": "https://twelvedata.com/terms",
        "document_checksum": "b" * 64,
        "expires_at": EXPIRY,
        "permissions": ("historical_backtest", "raw_storage"),
        "confirmed": True,
    }

    created = service.attest_and_register(**arguments)  # type: ignore[arg-type]
    repeated = service.attest_and_register(**arguments)  # type: ignore[arg-type]

    assert repeated == created
    assert (
        service.resolve(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            purpose="historical_backtest",
            now=NOW,
        )
        == created
    )
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(DataLicenseAttestationORM)) == 1
        assert session.scalar(select(func.count()).select_from(DataUsageAuthorityORM)) == 1


def test_separate_sec_dataset_confirmations_do_not_invalidate_each_other(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    service = DataUsageAuthorityService(database, clock=lambda: NOW)
    company_facts = service.attest_and_register(
        provider="sec_edgar",
        dataset="company_facts",
        terms_url="https://www.sec.gov/about/webmaster-frequently-asked-questions",
        document_checksum="b" * 64,
        expires_at=EXPIRY,
        permissions=("live_decision", "historical_backtest", "raw_storage"),
        confirmed=True,
    )
    original_filing = service.attest_and_register(
        provider="sec_edgar",
        dataset="original_filing",
        terms_url="https://www.sec.gov/about/webmaster-frequently-asked-questions",
        document_checksum="b" * 64,
        expires_at=datetime(2027, 9, 27, 12, tzinfo=UTC),
        permissions=("historical_backtest", "raw_storage"),
        confirmed=True,
    )

    assert (
        service.resolve(
            provider="sec_edgar",
            dataset="company_facts",
            purpose="live_decision",
            now=NOW,
        )
        == company_facts
    )
    assert (
        service.resolve(
            provider="sec_edgar",
            dataset="original_filing",
            purpose="raw_storage",
            now=NOW,
        )
        == original_filing
    )
    with pytest.raises(LookupError):
        service.resolve(
            provider="sec_edgar",
            dataset="original_filing",
            purpose="live_decision",
            now=NOW,
        )
