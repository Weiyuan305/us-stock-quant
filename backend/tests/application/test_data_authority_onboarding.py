from datetime import UTC, datetime

import pytest

from us_stock_quant.application.data_authority_onboarding import (
    REQUIREMENTS,
    DataAuthorityOnboardingService,
    TermsCaptureRequiredError,
    TermsDocumentChangedError,
)
from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)
EXPIRY = datetime(2027, 8, 28, 12, tzinfo=UTC)


class UsageAuthorityStub:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def attest_and_register(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(kwargs)
        return {"checksum": "a" * 64}

    def confirmed_until(self, **_kwargs: object) -> None:
        return None


def test_status_recovers_saved_confirmation_and_invalidates_changed_terms(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    authority = DataUsageAuthorityService(database, clock=lambda: NOW)
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW)
    requirement = REQUIREMENTS[0]
    capture = store.capture(requirement, transport=lambda _url: b"official terms")
    service = DataAuthorityOnboardingService(authority, store)
    assert service.status()[0]["confirmed_until"] is None
    service.confirm(
        requirement_id=requirement.id,
        document_checksum=capture.document_checksum,
        expires_at=EXPIRY,
        confirmed=True,
    )
    reopened = DataAuthorityOnboardingService(authority, store)
    assert reopened.status()[0]["confirmed_until"] == EXPIRY
    authority.clock = lambda: EXPIRY
    assert reopened.status()[0]["confirmed_until"] is None
    authority.clock = lambda: NOW
    store.capture(requirement, transport=lambda _url: b"updated official terms")
    assert reopened.status()[0]["confirmed_until"] is None


def test_catalog_contains_exactly_the_eight_formal_datasets(tmp_path) -> None:  # type: ignore[no-untyped-def]
    service = DataAuthorityOnboardingService(
        UsageAuthorityStub(),
        TermsDocumentStore(tmp_path, clock=lambda: NOW),
    )

    assert {(item.provider, item.dataset) for item in service.requirements() if item.required} == {
        ("alpaca_sip", "us_equity_daily_bars"),
        ("massive_bars", "us_equity_daily_bars"),
        ("alpaca_corporate_actions", "us_equity_corporate_actions"),
        ("massive_corporate_actions", "us_equity_corporate_actions"),
        ("nasdaq_trader", "us_equity_listings"),
        ("sec_edgar", "company_facts"),
        ("wikimedia_sp500", "historical_membership"),
        ("us_treasury", "daily_rates"),
    }
    optional = [item for item in service.requirements() if not item.required]
    assert [(item.provider, item.dataset, item.permissions) for item in optional] == [
        ("sec_edgar", "original_filing", ("historical_backtest", "raw_storage")),
        ("fdic_bankfind", "bank_call_reports", ("historical_backtest", "raw_storage")),
    ]
    assert service.requirements() == REQUIREMENTS


def test_optional_original_filing_authority_is_not_implicitly_confirmed(tmp_path) -> None:  # type: ignore[no-untyped-def]
    authority = UsageAuthorityStub()
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW)
    service = DataAuthorityOnboardingService(authority, store)
    optional = next(item for item in REQUIREMENTS if item.dataset == "original_filing")

    assert next(item for item in service.status() if item["dataset"] == "original_filing") == {
        "requirement_id": optional.id,
        "provider": "sec_edgar",
        "dataset": "original_filing",
        "terms_url": optional.terms_url,
        "permissions": ["historical_backtest", "raw_storage"],
        "required": False,
        "document_checksum": None,
        "captured_at": None,
        "confirmed_until": None,
    }
    assert authority.calls == []


def test_optional_fdic_authority_requires_its_own_terms_and_confirmation(tmp_path) -> None:  # type: ignore[no-untyped-def]
    authority = UsageAuthorityStub()
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW)
    service = DataAuthorityOnboardingService(authority, store)
    fdic = next(item for item in REQUIREMENTS if item.provider == "fdic_bankfind")

    assert fdic.required is False
    assert fdic.terms_url == "https://www.fdic.gov/about/website-policies"
    assert (
        next(item for item in service.status() if item["provider"] == "fdic_bankfind")[
            "confirmed_until"
        ]
        is None
    )
    with pytest.raises(TermsCaptureRequiredError):
        service.confirm(
            requirement_id=fdic.id,
            document_checksum="a" * 64,
            expires_at=EXPIRY,
            confirmed=True,
        )
    assert authority.calls == []


def test_confirmation_rejects_a_hash_not_captured_by_the_server(tmp_path) -> None:  # type: ignore[no-untyped-def]
    authority = UsageAuthorityStub()
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW)
    requirement = next(item for item in REQUIREMENTS if item.provider == "massive_bars")
    capture = store.capture(requirement, transport=lambda _url: b"official terms")
    service = DataAuthorityOnboardingService(authority, store)

    with pytest.raises(TermsDocumentChangedError, match="captured terms"):
        service.confirm(
            requirement_id=requirement.id,
            document_checksum="f" * 64,
            expires_at=EXPIRY,
            confirmed=True,
        )

    assert capture.document_checksum != "f" * 64
    assert authority.calls == []


def test_confirmation_requires_a_server_capture_and_explicit_true(tmp_path) -> None:  # type: ignore[no-untyped-def]
    authority = UsageAuthorityStub()
    service = DataAuthorityOnboardingService(
        authority,
        TermsDocumentStore(tmp_path, clock=lambda: NOW),
    )
    requirement = REQUIREMENTS[0]

    with pytest.raises(TermsCaptureRequiredError, match="captured terms"):
        service.confirm(
            requirement_id=requirement.id,
            document_checksum="a" * 64,
            expires_at=EXPIRY,
            confirmed=True,
        )
    with pytest.raises(ValueError, match="explicit confirmation"):
        service.confirm(
            requirement_id=requirement.id,
            document_checksum="a" * 64,
            expires_at=EXPIRY,
            confirmed=False,
        )


def test_confirmation_registers_exact_catalog_permissions(tmp_path) -> None:  # type: ignore[no-untyped-def]
    authority = UsageAuthorityStub()
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW)
    requirement = REQUIREMENTS[0]
    capture = store.capture(requirement, transport=lambda _url: b"official terms")
    service = DataAuthorityOnboardingService(authority, store)

    service.confirm(
        requirement_id=requirement.id,
        document_checksum=capture.document_checksum,
        expires_at=EXPIRY,
        confirmed=True,
    )

    assert authority.calls == [
        {
            "provider": requirement.provider,
            "dataset": requirement.dataset,
            "terms_url": requirement.terms_url,
            "document_checksum": capture.document_checksum,
            "expires_at": EXPIRY,
            "permissions": requirement.permissions,
            "confirmed": True,
        }
    ]
