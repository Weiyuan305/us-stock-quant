from datetime import date

import pandas as pd
import pytest

from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler


def _frame(
    receipt_id: str,
    values: dict[str, tuple[float, ...]],
) -> pd.DataFrame:
    sessions = (date(2026, 8, 20), date(2026, 8, 21))
    return pd.DataFrame(
        [
            {
                "ticker": ticker,
                "session": session,
                "close": close,
                "receipt_id": receipt_id,
            }
            for ticker, closes in values.items()
            for session, close in zip(sessions, closes, strict=True)
        ]
    )


def test_reconciliation_is_per_symbol_and_session() -> None:
    primary = _frame(
        "a" * 64,
        {"AAPL": (100.0, 101.0), "MSFT": (200.0, 202.0)},
    )
    secondary = _frame(
        "b" * 64,
        {"AAPL": (100.1, 101.1), "MSFT": (200.0, 204.1)},
    )

    result = MarketEvidenceReconciler(max_close_difference=0.005).reconcile(
        primary,
        secondary,
    )

    assert result.coverage_ratio == pytest.approx(1.0)
    assert result.status_by_symbol == {"AAPL": "passed", "MSFT": "conflict"}
    assert result.exclusions == (("MSFT", "secondary_close_conflict"),)
    assert result.maximum_difference_by_symbol["AAPL"] == pytest.approx(0.1 / 100.1)
    assert result.primary_receipt_id == "a" * 64
    assert result.secondary_receipt_id == "b" * 64
    assert len(result.checksum) == 64


def test_reconciliation_requires_95_percent_of_each_primary_symbol() -> None:
    primary = _frame("a" * 64, {"AAPL": (100.0, 101.0), "MSFT": (200.0, 202.0)})
    secondary = _frame("b" * 64, {"AAPL": (100.0, 101.0)}).iloc[[0]]

    result = MarketEvidenceReconciler().reconcile(primary, secondary)

    assert result.coverage_ratio == pytest.approx(0.25)
    assert result.status_by_symbol == {"AAPL": "missing", "MSFT": "missing"}
    assert result.maximum_difference_by_symbol == {"AAPL": 0.0, "MSFT": None}
    assert result.exclusions == (
        ("AAPL", "secondary_close_missing"),
        ("MSFT", "secondary_close_missing"),
    )
