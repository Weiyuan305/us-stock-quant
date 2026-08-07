from datetime import date

import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.sp500_provider import Sp500Provider
from us_stock_quant.infrastructure.yahoo_provider import YahooProvider


def test_shared_provider_error_has_safe_structured_fields() -> None:
    error = ProviderError(
        "request unavailable", category="network", retryable=True, status_code=503
    )

    assert str(error) == "request unavailable"
    assert error.category == "network"
    assert error.retryable is True
    assert error.status_code == 503


def test_yahoo_history_mapping_normalizes_columns_dates_and_duplicates() -> None:
    raw = pd.DataFrame(
        {
            "Open": [99.0, 100.0, 100.0],
            "High": [102.0, 103.0, 103.0],
            "Low": [98.0, 99.0, 99.0],
            "Close": [101.0, 102.0, 102.0],
            "Adj Close": [100.5, 101.5, 101.5],
            "Volume": [1_000, 2_000, 2_000],
        },
        index=pd.to_datetime(["2026-08-04 20:00Z", "2026-08-05 20:00Z", "2026-08-05 20:00Z"]),
    )

    mapped = YahooProvider.map_history("AAPL", raw)

    assert list(mapped.columns) == [
        "session",
        "ticker",
        "open",
        "high",
        "low",
        "close",
        "adjusted_close",
        "volume",
    ]
    assert mapped["session"].tolist() == [date(2026, 8, 4), date(2026, 8, 5)]
    assert mapped["ticker"].unique().tolist() == ["AAPL"]


def test_yahoo_history_mapping_accepts_single_ticker_multiindex_columns() -> None:
    raw = pd.DataFrame(
        [[100.5, 101.0, 102.0, 98.0, 99.0, 1_000]],
        index=pd.to_datetime(["2026-08-05"]),
        columns=pd.MultiIndex.from_tuples(
            [
                ("Adj Close", "AAPL"),
                ("Close", "AAPL"),
                ("High", "AAPL"),
                ("Low", "AAPL"),
                ("Open", "AAPL"),
                ("Volume", "AAPL"),
            ]
        ),
    )

    mapped = YahooProvider.map_history("AAPL", raw)

    assert mapped.loc[0, "open"] == 99.0
    assert mapped.loc[0, "adjusted_close"] == 100.5
    assert mapped.loc[0, "ticker"] == "AAPL"


def test_sp500_mapping_handles_wikipedia_and_historical_shapes() -> None:
    current = pd.DataFrame(
        {"Symbol": ["BRK.B", "AAPL"], "GICS Sector": ["Financials", "Information Technology"]}
    )
    historical = pd.DataFrame({"date": ["2026-08-05"], "tickers": ["AAPL,MSFT,BRK.B"]})

    mapped = Sp500Provider.map_current_table(current)
    membership = Sp500Provider.map_historical_table(historical)

    assert mapped.iloc[0]["ticker"] == "BRK-B"
    assert membership[date(2026, 8, 5)] == {"AAPL", "MSFT", "BRK-B"}
