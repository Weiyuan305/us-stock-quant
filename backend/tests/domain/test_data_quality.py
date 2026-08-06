from datetime import date

import pandas as pd
import pytest

from us_stock_quant.domain.data_quality import (
    assess_price_series,
    classify_freshness,
    require_same_mode,
)
from us_stock_quant.domain.errors import DomainValidationError, ModeMismatchError
from us_stock_quant.domain.models import DataMode, DataState, PriceBar, SnapshotRef


def test_price_bar_rejects_impossible_ohlc_and_negative_volume() -> None:
    with pytest.raises(DomainValidationError, match="high"):
        PriceBar("AAPL", date(2026, 8, 5), 100, 99, 98, 99, 99, 10)

    with pytest.raises(DomainValidationError, match="volume"):
        PriceBar("AAPL", date(2026, 8, 5), 100, 102, 98, 101, 101, -1)


def test_freshness_uses_nyse_session_distance() -> None:
    latest = date(2026, 8, 5)

    assert classify_freshness(latest, latest) is DataState.FRESH
    assert classify_freshness(latest, date(2026, 7, 31)) is DataState.STALE
    assert classify_freshness(latest, date(2026, 7, 30)) is DataState.BLOCKED


def test_price_quality_reports_coverage_duplicates_and_impossible_rows() -> None:
    frame = pd.DataFrame(
        [
            {
                "session": "2026-08-03",
                "open": 100,
                "high": 105,
                "low": 99,
                "close": 104,
                "adj_close": 104,
                "volume": 1_000,
            },
            {
                "session": "2026-08-03",
                "open": 104,
                "high": 103,
                "low": 101,
                "close": 102,
                "adj_close": 102,
                "volume": 1_000,
            },
        ]
    )

    result = assess_price_series(frame, expected_sessions=5, minimum_sessions=3)

    assert result.coverage == pytest.approx(0.4)
    assert result.state is DataState.BLOCKED
    assert {issue.code for issue in result.issues} >= {
        "duplicate_session",
        "impossible_ohlc",
        "low_coverage",
        "insufficient_history",
    }


def test_mode_isolation_lists_conflicting_snapshots() -> None:
    demo = SnapshotRef("demo-1", DataMode.DEMO, date(2026, 8, 5), DataState.FRESH)
    live = SnapshotRef("live-1", DataMode.LIVE, date(2026, 8, 5), DataState.FRESH)

    assert (
        require_same_mode(
            demo, SnapshotRef("demo-2", DataMode.DEMO, date(2026, 8, 5), DataState.FRESH)
        )
        is DataMode.DEMO
    )
    with pytest.raises(ModeMismatchError) as error:
        require_same_mode(demo, live)

    assert error.value.details["refs"] == [
        {"id": "demo-1", "mode": "demo"},
        {"id": "live-1", "mode": "live"},
    ]
