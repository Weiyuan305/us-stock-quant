import hashlib
import json
from datetime import date
from pathlib import Path

import httpx
import pandas as pd
import pytest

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
        "adjustment_factor",
        "adjusted_open",
        "adjusted_high",
        "adjusted_low",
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


def test_yahoo_mapping_applies_one_factor_to_every_adjusted_ohlc_column() -> None:
    raw = pd.DataFrame(
        {
            "Open": [96.0],
            "High": [104.0],
            "Low": [92.0],
            "Close": [100.0],
            "Adj Close": [25.0],
            "Volume": [1_000],
        },
        index=pd.to_datetime(["2020-08-28"]),
    )

    mapped = YahooProvider.map_history("AAPL", raw)

    assert mapped.loc[0, "adjustment_factor"] == pytest.approx(0.25)
    assert mapped.loc[0, "adjusted_open"] == pytest.approx(24.0)
    assert mapped.loc[0, "adjusted_high"] == pytest.approx(26.0)
    assert mapped.loc[0, "adjusted_low"] == pytest.approx(23.0)
    assert mapped.loc[0, "adjusted_close"] == pytest.approx(25.0)


@pytest.mark.parametrize(
    ("close", "adjusted"),
    [(0.0, 25.0), (-1.0, 25.0), (100.0, 0.0), (100.0, float("inf"))],
)
def test_yahoo_mapping_drops_invalid_adjustment_factors(close: float, adjusted: float) -> None:
    raw = pd.DataFrame(
        {
            "Open": [96.0],
            "High": [104.0],
            "Low": [92.0],
            "Close": [close],
            "Adj Close": [adjusted],
            "Volume": [1_000],
        },
        index=pd.to_datetime(["2020-08-28"]),
    )

    assert YahooProvider.map_history("AAPL", raw).empty


def test_sp500_mapping_handles_wikipedia_and_historical_shapes() -> None:
    current = pd.DataFrame(
        {"Symbol": ["BRK.B", "AAPL"], "GICS Sector": ["Financials", "Information Technology"]}
    )
    historical = pd.DataFrame({"date": ["2026-08-05"], "tickers": ["AAPL,MSFT,BRK.B"]})

    mapped = Sp500Provider.map_current_table(current)
    membership = Sp500Provider.map_historical_table(historical)

    assert mapped.iloc[0]["ticker"] == "BRK-B"
    assert membership[date(2026, 8, 5)] == {"AAPL", "MSFT", "BRK-B"}


def test_project_sp500_manifest_targets_the_pinned_date_tickers_history() -> None:
    project_root = Path(__file__).resolve().parents[3]
    manifest = json.loads(
        (project_root / "data" / "reference" / "sp500-source.json").read_text(
            encoding="utf-8"
        )
    )

    assert manifest["file"] == "S&P 500 Historical Components & Changes (Updated).csv"
    assert manifest["raw_url"].endswith(
        "/S%26P%20500%20Historical%20Components%20%26%20Changes%20%28Updated%29.csv"
    )
    assert manifest["sha256"] == (
        "39a9202c9ef69a74c0ff07e2113ad41fb6da7c8c5b6cd9541f0185fb4391e717"
    )


def test_sp500_history_uses_exact_pinned_manifest_identity(tmp_path: Path) -> None:
    content = b'date,tickers\n2026-08-05,"AAPL,MSFT,BRK.B"\n'
    digest = hashlib.sha256(content).hexdigest()
    manifest = tmp_path / "sp500-source.json"
    manifest.write_text(
        json.dumps(
            {
                "repository": "https://github.com/example/sp500",
                "git_commit": "a" * 40,
                "file": "sp500.csv",
                "raw_url": "https://raw.example/sp500.csv",
                "sha256": digest,
                "license": "MIT",
                "caveat": "fixture",
            }
        ),
        encoding="utf-8",
    )
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=content))
    provider = Sp500Provider(manifest, transport=transport)

    assert provider.identity() == {
        "repository": "https://github.com/example/sp500",
        "git_commit": "a" * 40,
        "file": "sp500.csv",
        "sha256": digest,
    }
    assert provider.historical()[date(2026, 8, 5)] == {"AAPL", "MSFT", "BRK-B"}


def test_sp500_history_rejects_schema_change_before_mapping(tmp_path: Path) -> None:
    content = b"when,symbols\n2026-08-05,AAPL\n"
    manifest = tmp_path / "sp500-source.json"
    manifest.write_text(
        json.dumps(
            {
                "repository": "https://github.com/example/sp500",
                "git_commit": "a" * 40,
                "file": "sp500.csv",
                "raw_url": "https://raw.example/sp500.csv",
                "sha256": hashlib.sha256(content).hexdigest(),
                "license": "MIT",
                "caveat": "fixture",
            }
        ),
        encoding="utf-8",
    )
    provider = Sp500Provider(
        manifest,
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=content)),
    )

    with pytest.raises(ProviderError, match="schema"):
        provider.historical()
