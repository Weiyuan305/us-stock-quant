from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from us_stock_quant.application.bank_reporting_sources_v2 import FDICBankReference
from us_stock_quant.infrastructure.fdic_bankfind_evidence_v2 import (
    FdicBankFindEvidenceStore,
    FdicBankFindProvider,
)

REFERENCE = FDICBankReference(
    "SBNY", 1288784, 57053, "New York", "NY", "https://www.fdic.gov/bank-failures/failed-bank-list"
)
AUTHORITY_CHECKSUM = "a" * 64


def _response(rows: list[dict[str, object]], *, total: int | None = None) -> dict[str, object]:
    return {
        "meta": {"total": len(rows) if total is None else total},
        "data": [{"data": row} for row in rows],
    }


def _row(*, cert: int = 57053, date: str = "20221231", city: str = "NEW YORK") -> dict[str, object]:
    return {
        "CERT": cert,
        "ID": f"{cert}_{date}",
        "REPDTE": date,
        "NAME": "SIGNATURE BANK",
        "CITY": city,
        "STALP": "NY",
        "ASSET": 110363650,
    }


def test_archives_official_rows_without_inventing_a_publication_time(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_response([_row()]))

    provider = FdicBankFindProvider(transport=httpx.MockTransport(transport))
    bundle = provider.acquire(REFERENCE, observed_at=datetime(2026, 10, 9, tzinfo=UTC))
    assert len(seen) == 1
    assert seen[0].url.host == "api.fdic.gov"
    assert seen[0].url.path == "/banks/financials"
    assert seen[0].url.params["filters"] == "CERT:57053"
    assert bundle.report_dates == ("2022-12-31",)
    assert bundle.point_in_time_qualified is False
    assert bundle.first_public_at is None
    store = FdicBankFindEvidenceStore(tmp_path)
    receipt = store.publish(bundle, allow_raw_storage=True, authority_checksum=AUTHORITY_CHECKSUM)
    assert receipt == store.verify(bundle, authority_checksum=AUTHORITY_CHECKSUM)
    assert store.load(bundle.content_checksum)["point_in_time_qualified"] is False
    assert store.load(bundle.content_checksum)["authority_document_checksum"] == AUTHORITY_CHECKSUM


@pytest.mark.parametrize(
    "payload",
    [
        _response([_row(cert=58264)]),
        _response([_row(city="CHICAGO")]),
        _response([_row()], total=2),
        _response([_row(), _row()]),
        _response([_row(date="20240101")]),
    ],
)
def test_rejects_reused_bank_identity_incomplete_history_or_invalid_dates(
    payload: dict[str, object],
) -> None:
    provider = FdicBankFindProvider(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    with pytest.raises(ValueError, match="FDIC evidence"):
        provider.acquire(REFERENCE, observed_at=datetime(2026, 10, 9, tzinfo=UTC))


def test_requires_explicit_raw_storage_authority(tmp_path: Path) -> None:
    provider = FdicBankFindProvider(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_response([_row()])))
    )
    bundle = provider.acquire(REFERENCE, observed_at=datetime(2026, 10, 9, tzinfo=UTC))
    store = FdicBankFindEvidenceStore(tmp_path)
    with pytest.raises(PermissionError, match="FDIC raw-storage authority"):
        store.publish(bundle, allow_raw_storage=False, authority_checksum=AUTHORITY_CHECKSUM)


def test_rejects_changed_periods_even_when_raw_body_is_unchanged(tmp_path: Path) -> None:
    provider = FdicBankFindProvider(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_response([_row()])))
    )
    bundle = provider.acquire(REFERENCE, observed_at=datetime(2026, 10, 9, tzinfo=UTC))
    with pytest.raises(ValueError, match="FDIC evidence integrity"):
        FdicBankFindEvidenceStore(tmp_path).publish(
            replace(bundle, report_dates=("2023-03-31",)),
            allow_raw_storage=True,
            authority_checksum=AUTHORITY_CHECKSUM,
        )


def test_same_raw_history_is_idempotent_across_observation_times(tmp_path: Path) -> None:
    provider = FdicBankFindProvider(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_response([_row()])))
    )
    first = provider.acquire(REFERENCE, observed_at=datetime(2026, 10, 9, tzinfo=UTC))
    later = provider.acquire(REFERENCE, observed_at=datetime(2026, 10, 10, tzinfo=UTC))
    assert first.content_checksum == later.content_checksum
    store = FdicBankFindEvidenceStore(tmp_path)
    receipt = store.publish(first, allow_raw_storage=True, authority_checksum=AUTHORITY_CHECKSUM)
    assert (
        store.publish(later, allow_raw_storage=True, authority_checksum=AUTHORITY_CHECKSUM)
        == receipt
    )


def test_detects_archive_tampering(tmp_path: Path) -> None:
    provider = FdicBankFindProvider(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_response([_row()])))
    )
    bundle = provider.acquire(REFERENCE, observed_at=datetime(2026, 10, 9, tzinfo=UTC))
    store = FdicBankFindEvidenceStore(tmp_path)
    receipt = store.publish(bundle, allow_raw_storage=True, authority_checksum=AUTHORITY_CHECKSUM)
    (tmp_path / receipt / "raw.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="FDIC evidence integrity"):
        store.verify(bundle, authority_checksum=AUTHORITY_CHECKSUM)
