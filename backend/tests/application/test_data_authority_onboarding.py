from datetime import UTC, datetime

import pytest

from us_stock_quant.application.data_authority_onboarding import (
    REQUIREMENTS,
    DataAuthorityOnboardingService,
    TermsCaptureRequiredError,
    TermsDocumentChangedError,
)
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)
EXPIRY = datetime(2027, 8, 28, 12, tzinfo=UTC)


class UsageAuthorityStub:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def attest_and_register(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(kwargs)
        return {"checksum": "a" * 64}


def test_catalog_contains_exactly_the_seven_formal_datasets(tmp_path) -> None:  # type: ignore[no-untyped-def]
    service = DataAuthorityOnboardingService(
        UsageAuthorityStub(),
        TermsDocumentStore(tmp_path, clock=lambda: NOW),
    )

    assert {(item.provider, item.dataset) for item in service.requirements()} == {
        ("alpaca_sip", "us_equity_daily_bars"),
        ("twelve_data_bars", "us_equity_daily_bars"),
        ("alpaca_corporate_actions", "us_equity_corporate_actions"),
        ("nasdaq_trader", "us_equity_listings"),
        ("sec_edgar", "company_facts"),
        ("wikimedia_sp500", "historical_membership"),
        ("us_treasury", "daily_rates"),
    }
    assert service.requirements() == REQUIREMENTS


def test_confirmation_rejects_a_hash_not_captured_by_the_server(tmp_path) -> None:  # type: ignore[no-untyped-def]
    authority = UsageAuthorityStub()
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW)
    requirement = next(item for item in REQUIREMENTS if item.provider == "twelve_data_bars")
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
