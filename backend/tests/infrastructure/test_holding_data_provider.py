from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from us_stock_quant.infrastructure.holding_data_provider import (
    HoldingDataProvider,
    PublishedHoldingHistoryProvider,
    PublishedListingProvider,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

NOW = datetime(2026, 8, 14, 12, tzinfo=UTC)


def test_published_listing_provider_reuses_the_active_formal_snapshot() -> None:
    frame = pd.DataFrame(
        [
            {
                "ticker": "INTC",
                "name": "Intel Corporation",
                "exchange": "Nasdaq Global Select",
                "active": True,
            }
        ]
    )

    class Data:
        def read_frame(self, name, mode):  # type: ignore[no-untyped-def]
            assert name == "listings"
            assert mode.value == "live"
            return frame

    observed = PublishedListingProvider(Data()).current()

    assert observed.equals(frame)
    assert observed is not frame


def test_published_holding_history_reuses_formal_bars_without_network_capture() -> None:
    frame = _bars()

    class Data:
        def active_snapshot(self, mode):  # type: ignore[no-untyped-def]
            assert mode.value == "live"
            return SimpleNamespace(id="live-1", latest_session=date(2026, 8, 12))

        def read_frame(self, name, mode):  # type: ignore[no-untyped-def]
            assert name == "bars"
            assert mode.value == "live"
            return frame

    status = {
        "snapshot_id": "live-1",
        "formal_data_available": {"historical_backtest": True, "live_decision": True},
        "sources": [
            "alpaca_sip/us_equity_daily_bars",
            "massive_bars/us_equity_daily_bars",
        ],
    }
    result = PublishedHoldingHistoryProvider(
        Data(), SimpleNamespace(active_status=lambda: status)
    ).build(
        symbols=("INTC",),
        start=date(2026, 8, 1),
        end=date(2026, 8, 14),
        as_of=NOW,
        purpose="live_decision",
    )

    assert result.primary_provider == "alpaca_sip"
    assert result.secondary_provider == "massive_bars"
    assert result.exclusions == ()
    assert result.bars.equals(frame)
    assert result.bars is not frame


def _bars(ticker: str = "INTC") -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "session": date(2026, 8, 12),
                "ticker": ticker,
                "open": 22.0,
                "high": 23.0,
                "low": 21.5,
                "close": 22.5,
                "adjustment_factor": 1.0,
                "adjusted_open": 22.0,
                "adjusted_high": 23.0,
                "adjusted_low": 21.5,
                "adjusted_close": 22.5,
                "volume": 20_000_000,
            }
        ]
    )


class Listings:
    def current(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "ticker": "INTC",
                    "name": "Intel Corporation",
                    "exchange": "Nasdaq Global Select",
                    "active": True,
                },
                {
                    "ticker": "OLD",
                    "name": "Old Corp",
                    "exchange": "NYSE",
                    "active": False,
                },
            ]
        )


class History:
    def __init__(self, frame: pd.DataFrame | None = None) -> None:
        self.frame = _bars() if frame is None else frame
        self.error: ProviderError | None = None
        self.calls: list[tuple[list[str], date, date]] = []

    def prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        self.calls.append((tickers, start, end))
        if self.error is not None:
            raise self.error
        return self.frame.copy()


class Fundamentals:
    def __init__(self) -> None:
        self.error: ProviderError | None = None
        self.calls: list[tuple[list[str], datetime, dict[str, float]]] = []

    def fundamentals(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: dict[str, float],
    ) -> pd.DataFrame:
        self.calls.append((tickers, decision_time, latest_prices))
        if self.error is not None:
            raise self.error
        return pd.DataFrame(
            [
                {
                    "ticker": "INTC",
                    "observed_at": NOW,
                    "available_at": NOW,
                    "return_on_equity": 0.08,
                    "net_margin": 0.12,
                    "free_cash_flow_margin": 0.10,
                    "debt_to_equity": 0.45,
                    "earnings_yield": 0.06,
                    "free_cash_flow_yield": 0.05,
                    "factor_coverage": 1.0,
                    "provider": "sec-edgar",
                }
            ]
        )


class FormalHistory:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def build(self, **scope: object):  # type: ignore[no-untyped-def]
        self.calls.append(scope)
        return type(
            "FormalResult",
            (),
            {
                "bars": _bars(),
                "primary_provider": "alpaca_sip",
                "secondary_provider": "massive_bars",
                "exclusions": (),
            },
        )()


class SecondaryHistory:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def receipt_for(self, **scope: object):  # type: ignore[no-untyped-def]
        self.calls.append(scope)
        return type("Receipt", (), {"id": "a" * 64})()


def test_validate_accepts_active_us_listing_and_rejects_unknown_or_inactive() -> None:
    provider = HoldingDataProvider(Listings(), History(), fundamental_provider=None)

    identity = provider.validate("intc")

    assert identity.ticker == "INTC"
    assert identity.name == "Intel Corporation"
    assert identity.sector == "Unknown"
    with pytest.raises(ProviderError) as missing:
        provider.validate("NOTREAL")
    assert missing.value.category == "invalid_ticker"
    with pytest.raises(ProviderError) as inactive:
        provider.validate("OLD")
    assert inactive.value.category == "inactive_listing"


def test_fetch_uses_yahoo_then_sec_without_position_egress() -> None:
    yahoo = History()
    massive = History()
    sec = Fundamentals()
    provider = HoldingDataProvider(
        Listings(), yahoo, massive_history=massive, fundamental_provider=sec
    )

    bundle = provider.fetch("INTC", date(2025, 8, 1), date(2026, 8, 14), NOW)

    assert bundle.sources == {"history": "yahoo", "fundamentals": "sec-edgar"}
    assert bundle.bars["adjusted_close"].tolist() == [22.5]
    assert bundle.fundamentals is not None
    assert yahoo.calls == [(["INTC"], date(2025, 8, 1), date(2026, 8, 14))]
    assert massive.calls == []
    assert sec.calls == [(["INTC"], NOW, {"INTC": 22.5})]
    serialized = repr(yahoo.calls + sec.calls)
    assert "shares" not in serialized
    assert "cost_basis" not in serialized
    assert "cash_balance" not in serialized


def test_fetch_uses_shared_alpaca_massive_authority_without_legacy_fallback() -> None:
    formal = FormalHistory()
    secondary = SecondaryHistory()
    sec = Fundamentals()
    provider = HoldingDataProvider(
        Listings(),
        formal,
        secondary_history=secondary,
        fundamental_provider=sec,
    )

    bundle = provider.fetch("INTC", date(2025, 8, 1), date(2026, 8, 14), NOW)

    assert bundle.sources == {
        "history": "alpaca_sip+massive_bars",
        "fundamentals": "sec-edgar",
    }
    assert formal.calls == [
        {
            "symbols": ("INTC",),
            "start": date(2025, 8, 1),
            "end": date(2026, 8, 14),
            "as_of": NOW,
            "purpose": "live_decision",
        }
    ]
    assert secondary.calls == []


def test_retryable_yahoo_failure_uses_massive_history() -> None:
    yahoo = History()
    yahoo.error = ProviderError("safe", category="network", retryable=True)
    massive = History()
    provider = HoldingDataProvider(
        Listings(), yahoo, massive_history=massive, fundamental_provider=None
    )

    bundle = provider.fetch("INTC", date(2025, 8, 1), date(2026, 8, 14), NOW)

    assert bundle.sources == {"history": "massive", "fundamentals": "unavailable"}
    assert massive.calls == [(["INTC"], date(2025, 8, 1), date(2026, 8, 14))]


def test_permanent_yahoo_failure_does_not_hide_behind_fallback() -> None:
    yahoo = History()
    yahoo.error = ProviderError("safe", category="schema_changed", retryable=False)
    massive = History()
    provider = HoldingDataProvider(Listings(), yahoo, massive_history=massive)

    with pytest.raises(ProviderError) as captured:
        provider.fetch("INTC", date(2025, 8, 1), date(2026, 8, 14), NOW)

    assert captured.value.category == "schema_changed"
    assert massive.calls == []


def test_fundamental_failure_is_explicit_partial_coverage() -> None:
    sec = Fundamentals()
    sec.error = ProviderError("safe", category="rate_limited", retryable=True)
    provider = HoldingDataProvider(Listings(), History(), fundamental_provider=sec)

    bundle = provider.fetch("INTC", date(2025, 8, 1), date(2026, 8, 14), NOW)

    assert bundle.fundamentals is None
    assert bundle.sources == {"history": "yahoo", "fundamentals": "unavailable"}


def test_malformed_fundamental_frame_is_explicit_partial_coverage() -> None:
    class MalformedFundamentals:
        def fundamentals(self, *_args: object) -> pd.DataFrame:
            return pd.DataFrame([{"wrong": "shape"}])

    provider = HoldingDataProvider(
        Listings(), History(), fundamental_provider=MalformedFundamentals()
    )

    bundle = provider.fetch("INTC", date(2025, 8, 1), date(2026, 8, 14), NOW)

    assert bundle.fundamentals is None
    assert bundle.sources["fundamentals"] == "unavailable"


def test_empty_or_wrong_symbol_history_is_not_reported_as_usable() -> None:
    for frame in (pd.DataFrame(), _bars("AAPL")):
        provider = HoldingDataProvider(Listings(), History(frame), fundamental_provider=None)
        with pytest.raises(ProviderError) as captured:
            provider.fetch("INTC", date(2025, 8, 1), date(2026, 8, 14), NOW)
        assert captured.value.category == "history_unavailable"
