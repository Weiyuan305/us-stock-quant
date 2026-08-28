from datetime import UTC, date, datetime
from hashlib import sha256

import pandas as pd

from us_stock_quant.domain.data_bootstrap import BootstrapTask, SourceReceipt
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.data_bootstrap_evidence_store import (
    DataBootstrapEvidenceStore,
)
from us_stock_quant.infrastructure.twelve_data_history_provider import (
    TwelveDataDailyCapture,
    normalized_frame_records,
)

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)
SESSION = date(2026, 8, 27)


def _capture() -> TwelveDataDailyCapture:
    frame = pd.DataFrame(
        [
            {
                "session": SESSION,
                "ticker": "INTC",
                "open": 34.5,
                "high": 36.0,
                "low": 34.25,
                "close": 35.75,
                "volume": 1200.0,
                "available_at": datetime(2026, 8, 27, 20, tzinfo=UTC),
            }
        ]
    )
    raw = b'{"official":"response"}'
    return TwelveDataDailyCapture(
        symbol="INTC",
        start=SESSION,
        end=SESSION,
        adjust="none",
        frame=frame,
        raw_content=raw,
        raw_sha256=sha256(raw).hexdigest(),
        normalized_sha256=canonical_checksum(normalized_frame_records(frame)),
        received_at=NOW,
        available_at=datetime(2026, 8, 27, 20, tzinfo=UTC),
        credit_cost=1,
    )


def test_bootstrap_evidence_store_persists_only_authorized_files_and_verifies(tmp_path) -> None:  # type: ignore[no-untyped-def]
    capture = _capture()
    task = BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol="INTC",
        start=SESSION,
        end=SESSION,
        parameters={"adjust": "none", "interval": "1day"},
        priority=0,
        credit_cost=1,
        created_at=NOW,
    )
    receipt = SourceReceipt.create(
        task=task,
        received_at=capture.received_at,
        available_at=capture.available_at,
        raw_sha256=capture.raw_sha256,
        normalized_sha256=capture.normalized_sha256,
        parser_version=capture.parser_version,
        license_ref="c" * 64,
        row_count=1,
    )
    store = DataBootstrapEvidenceStore(tmp_path)

    relative = store.publish(
        receipt,
        capture,
        allow_raw_storage=True,
        allow_derived_storage=True,
    )

    assert store.verify(receipt) == relative
    assert {item.name for item in (tmp_path / relative).iterdir()} == {
        "manifest.json",
        "raw.json",
        "normalized.json",
    }
    loaded = store.load_normalized(receipt)
    assert loaded.to_dict("records") == capture.frame.to_dict("records")


def test_bootstrap_evidence_store_detects_tampering(tmp_path) -> None:  # type: ignore[no-untyped-def]
    capture = _capture()
    task = BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol="INTC",
        start=SESSION,
        end=SESSION,
        parameters={"adjust": "none"},
        priority=0,
        credit_cost=1,
        created_at=NOW,
    )
    receipt = SourceReceipt.create(
        task=task,
        received_at=capture.received_at,
        available_at=capture.available_at,
        raw_sha256=capture.raw_sha256,
        normalized_sha256=capture.normalized_sha256,
        parser_version=capture.parser_version,
        license_ref="c" * 64,
        row_count=1,
    )
    store = DataBootstrapEvidenceStore(tmp_path)
    relative = store.publish(
        receipt,
        capture,
        allow_raw_storage=True,
        allow_derived_storage=False,
    )
    (tmp_path / relative / "raw.json").write_bytes(b"tampered")

    try:
        store.verify(receipt)
    except ValueError as error:
        assert "integrity" in str(error)
    else:
        raise AssertionError("tampered evidence was accepted")
