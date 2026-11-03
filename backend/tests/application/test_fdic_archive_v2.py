from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from us_stock_quant.application.fdic_archive_v2 import (
    archive_fdic_bank_history,
    confirmed_fdic_authority,
)


@dataclass
class Onboarding:
    expires_at: datetime | None
    checksum: str | None = "a" * 64

    def status(self) -> tuple[dict[str, object], ...]:
        return (
            {
                "requirement_id": "fdic_bankfind/bank_call_reports",
                "provider": "fdic_bankfind",
                "permissions": ["historical_backtest", "raw_storage"],
                "document_checksum": self.checksum,
                "confirmed_until": self.expires_at,
            },
        )


def test_fdic_archive_fails_before_network_when_grant_is_missing() -> None:
    now = datetime(2026, 10, 9, tzinfo=UTC)
    with pytest.raises(PermissionError, match="FDIC BankFind authority"):
        confirmed_fdic_authority(Onboarding(None), now=now)


def test_fdic_archive_rechecks_grant_before_storage() -> None:
    now = datetime(2026, 10, 9, tzinfo=UTC)
    onboarding = Onboarding(now + timedelta(days=1))

    class Provider:
        def acquire(self, reference: object, *, observed_at: datetime) -> object:
            onboarding.expires_at = None
            return object()

    class Store:
        def publish(self, *_: object, **__: object) -> None:
            raise AssertionError("raw data must not be stored after authority revocation")

    with pytest.raises(PermissionError, match="FDIC BankFind authority"):
        archive_fdic_bank_history(
            reference=object(),
            onboarding=onboarding,
            provider=Provider(),
            store=Store(),
            now=now,
            clock=lambda: now,
        )


def test_fdic_archive_passes_current_terms_checksum_to_store() -> None:
    now = datetime(2026, 10, 9, tzinfo=UTC)
    calls: list[tuple[object, dict[str, object]]] = []

    class Provider:
        def acquire(self, reference: object, *, observed_at: datetime) -> object:
            assert observed_at == now
            return "bank_history"

    class Store:
        def publish(self, bundle: object, **kwargs: object) -> str:
            calls.append((bundle, kwargs))
            return "receipt"

        def verify(self, bundle: object, *, authority_checksum: str) -> str:
            assert bundle == "bank_history"
            assert authority_checksum == "a" * 64
            return "receipt"

    receipt = archive_fdic_bank_history(
        reference=object(),
        onboarding=Onboarding(now + timedelta(days=1)),
        provider=Provider(),
        store=Store(),
        now=now,
        clock=lambda: now,
    )
    assert receipt == "receipt"
    assert calls == [("bank_history", {"allow_raw_storage": True, "authority_checksum": "a" * 64})]


def test_fdic_archive_rechecks_expiry_after_download_before_storage() -> None:
    now = datetime(2026, 10, 9, tzinfo=UTC)

    class Provider:
        def acquire(self, reference: object, *, observed_at: datetime) -> object:
            assert observed_at == now
            return "bank_history"

    class Store:
        def publish(self, *_: object, **__: object) -> None:
            raise AssertionError("expired authority must not publish raw data")

    with pytest.raises(PermissionError, match="FDIC BankFind authority"):
        archive_fdic_bank_history(
            reference=object(),
            onboarding=Onboarding(now + timedelta(seconds=1)),
            provider=Provider(),
            store=Store(),
            now=now,
            clock=lambda: now + timedelta(seconds=2),
        )
