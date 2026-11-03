from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from us_stock_quant.application.data_authority_onboarding import (
    REQUIREMENTS,
    DataAuthorityOnboardingService,
)
from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.application.sec_original_filing_acquisition_v2 import (
    SecOriginalFilingAcquisitionV2,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore

NOW = datetime(2026, 10, 8, 12, tzinfo=UTC)


class ProviderStub:
    def __init__(self) -> None:
        self.calls = 0

    def collect(self, *, cik: int, accession: str, filing_date: date | None = None) -> object:
        self.calls += 1
        assert (cik, accession) == (19617, "0000019617-26-000123")
        assert filing_date is None
        return SimpleNamespace(evidence=SimpleNamespace(accession=accession))


class ArchiveStub:
    def __init__(self) -> None:
        self.calls = 0

    def publish(self, _collected: object, *, allow_raw_storage: bool) -> Path:
        self.calls += 1
        assert allow_raw_storage is True
        return Path("sec-filing-shares-v2") / ("a" * 64)

    def find(self, *, cik: int, accession: str) -> Path | None:
        assert (cik, accession) == (19617, "0000019617-26-000123")
        return getattr(self, "existing", None)

    def verify(self, _relative: Path) -> object:
        return SimpleNamespace(
            evidence=SimpleNamespace(cik=19617, accession="0000019617-26-000123")
        )


class AuthorityStub:
    def __init__(self, *, confirmed: bool = True) -> None:
        self.confirmed = confirmed
        self.checksum = "b" * 64

    def status(self) -> tuple[dict[str, object], ...]:
        return (
            {
                "requirement_id": "sec_edgar/original_filing",
                "provider": "sec_edgar",
                "dataset": "original_filing",
                "required": False,
                "permissions": ["historical_backtest", "raw_storage"],
                "document_checksum": self.checksum,
                "confirmed_until": NOW + timedelta(days=1) if self.confirmed else None,
            },
        )


def test_original_filing_acquisition_requires_separate_authority_before_network() -> None:
    provider, archive = ProviderStub(), ArchiveStub()
    service = SecOriginalFilingAcquisitionV2(
        provider,
        archive,
        AuthorityStub(confirmed=False),
        clock=lambda: NOW,
    )

    with pytest.raises(PermissionError, match="original-filing authority"):
        service.collect_and_archive(cik=19617, accession="0000019617-26-000123")
    assert (provider.calls, archive.calls) == (0, 0)


def test_original_filing_acquisition_rechecks_authority_before_raw_write() -> None:
    provider, archive, authority = ProviderStub(), ArchiveStub(), AuthorityStub()
    service = SecOriginalFilingAcquisitionV2(
        provider,
        archive,
        authority,
        clock=lambda: NOW,
    )

    result = service.collect_and_archive(cik=19617, accession="0000019617-26-000123")
    assert result.authority_document_checksum == "b" * 64
    assert result.archive_relative == Path("sec-filing-shares-v2") / ("a" * 64)
    assert (provider.calls, archive.calls) == (1, 1)

    class RevokingProvider(ProviderStub):
        def collect(self, *, cik: int, accession: str, filing_date: date | None = None) -> object:
            result = super().collect(cik=cik, accession=accession, filing_date=filing_date)
            authority.confirmed = False
            return result

    archive.calls = 0
    authority.confirmed = True
    with pytest.raises(PermissionError, match="original-filing authority"):
        SecOriginalFilingAcquisitionV2(
            RevokingProvider(),
            archive,
            authority,
            clock=lambda: NOW,
        ).collect_and_archive(cik=19617, accession="0000019617-26-000123")
    assert archive.calls == 0


def test_original_filing_acquisition_reuses_only_verified_archive_under_current_grant() -> None:
    provider, archive, authority = ProviderStub(), ArchiveStub(), AuthorityStub()
    archive.existing = Path("sec-filing-shares-v2") / ("a" * 64)
    service = SecOriginalFilingAcquisitionV2(provider, archive, authority, clock=lambda: NOW)

    result = service.reuse_or_collect(cik=19617, accession="0000019617-26-000123")

    assert result.archive_relative == archive.existing
    assert result.authority_document_checksum == authority.checksum
    assert (provider.calls, archive.calls) == (0, 0)
    authority.confirmed = False
    with pytest.raises(PermissionError, match="original-filing authority"):
        service.reuse_or_collect(cik=19617, accession="0000019617-26-000123")


def test_real_authority_store_keeps_companyfacts_valid_and_blocks_changed_terms(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    usage = DataUsageAuthorityService(database, clock=lambda: NOW)
    terms = TermsDocumentStore(tmp_path, clock=lambda: NOW)
    authority = DataAuthorityOnboardingService(usage, terms)
    company = next(item for item in REQUIREMENTS if item.dataset == "company_facts")
    original = next(item for item in REQUIREMENTS if item.dataset == "original_filing")
    company_capture = terms.capture(company, transport=lambda _url: b"SEC official terms")
    authority.confirm(
        requirement_id=company.id,
        document_checksum=company_capture.document_checksum,
        expires_at=NOW + timedelta(days=2),
        confirmed=True,
    )
    provider, archive = ProviderStub(), ArchiveStub()
    acquisition = SecOriginalFilingAcquisitionV2(provider, archive, authority, clock=lambda: NOW)
    with pytest.raises(PermissionError, match="original-filing authority"):
        acquisition.collect_and_archive(cik=19617, accession="0000019617-26-000123")
    assert (provider.calls, archive.calls) == (0, 0)

    original_capture = terms.capture(original, transport=lambda _url: b"SEC official terms")
    authority.confirm(
        requirement_id=original.id,
        document_checksum=original_capture.document_checksum,
        expires_at=NOW + timedelta(days=3),
        confirmed=True,
    )
    assert (
        usage.resolve(
            provider="sec_edgar",
            dataset="company_facts",
            purpose="live_decision",
            now=NOW,
        ).dataset
        == "company_facts"
    )
    assert (
        acquisition.collect_and_archive(
            cik=19617,
            accession="0000019617-26-000123",
        ).authority_document_checksum
        == original_capture.document_checksum
    )

    terms.capture(original, transport=lambda _url: b"updated SEC official terms")
    with pytest.raises(PermissionError, match="original-filing authority"):
        acquisition.collect_and_archive(cik=19617, accession="0000019617-26-000123")
    assert (provider.calls, archive.calls) == (1, 1)
