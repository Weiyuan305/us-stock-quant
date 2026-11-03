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
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "volume": 1_000_000.0,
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
    assert result.status_by_symbol == {"AAPL": "passed", "MSFT": "evidence_mismatch"}
    assert result.exclusions == (("MSFT", "evidence_mismatch"),)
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
    assert result.exclusions == ()
    assert result.price_mismatch_ratio_by_symbol == {"AAPL": 0.0, "MSFT": None}


def test_reconciliation_checks_ohlc_and_volume_with_explicit_tolerances() -> None:
    primary = pd.DataFrame(
        [
            {
                "ticker": "INTC",
                "session": date(2026, 8, 27),
                "open": 35.0,
                "high": 36.0,
                "low": 34.5,
                "close": 35.5,
                "volume": 10_000_000,
                "receipt_id": "a" * 64,
            }
        ]
    )
    secondary = pd.DataFrame(
        [
            {
                "ticker": "INTC",
                "session": date(2026, 8, 27),
                "open": 35.01,
                "high": 36.0,
                "low": 34.5,
                "close": 35.51,
                "volume": 10_100_000,
                "receipt_id": "b" * 64,
            }
        ]
    )

    result = MarketEvidenceReconciler().reconcile(primary, secondary)

    assert result.status_by_symbol == {"INTC": "passed"}
    assert result.field_maxima_by_symbol["INTC"]["close_bps"] <= 10
    assert result.field_maxima_by_symbol["INTC"]["volume_ratio"] <= 0.05
    assert result.tolerances == {
        "price_absolute": 0.01,
        "price_bps": 10.0,
        "volume_ratio": 0.05,
        "price_mismatch_ratio": 0.05,
    }


def test_any_ohlcv_mismatch_is_evidence_mismatch_and_secondary_never_wins() -> None:
    primary = pd.DataFrame(
        [
            {
                "ticker": "INTC",
                "session": date(2026, 8, 27),
                "open": 35.0,
                "high": 36.0,
                "low": 34.5,
                "close": 35.5,
                "volume": 10_000_000,
                "receipt_id": "a" * 64,
            }
        ]
    )
    secondary = primary.assign(high=40.0, receipt_id="b" * 64)

    result = MarketEvidenceReconciler().reconcile(primary, secondary)

    assert result.status_by_symbol == {"INTC": "evidence_mismatch"}
    assert result.exclusions == (("INTC", "evidence_mismatch"),)


def test_volume_disagreement_is_audited_without_rejecting_primary_prices() -> None:
    primary = _frame("a" * 64, {"INTC": (35.0, 35.5)})
    secondary = primary.assign(volume=2_000_000.0, receipt_id="b" * 64)

    result = MarketEvidenceReconciler().reconcile(primary, secondary)

    assert result.status_by_symbol == {"INTC": "passed"}
    assert result.exclusions == ()
    assert result.volume_mismatch_ratio_by_symbol == {"INTC": 1.0}


def test_isolated_historical_price_outlier_does_not_reject_entire_symbol() -> None:
    sessions = pd.date_range("2026-07-01", periods=21, freq="B").date
    primary = pd.DataFrame(
        [
            {
                "ticker": "INTC",
                "session": session,
                "open": 35.0,
                "high": 35.0,
                "low": 35.0,
                "close": 35.0,
                "volume": 1_000_000.0,
                "receipt_id": "a" * 64,
            }
            for session in sessions
        ]
    )
    secondary = primary.assign(receipt_id="b" * 64)
    secondary.loc[0, ["open", "high", "low", "close"]] = 40.0

    result = MarketEvidenceReconciler().reconcile(primary, secondary)

    assert result.price_mismatch_ratio_by_symbol["INTC"] == pytest.approx(1 / 21)
    assert result.status_by_symbol == {"INTC": "passed"}
    assert result.exclusions == ()
