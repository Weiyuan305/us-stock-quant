from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Any

import pandas as pd

from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.provider_errors import ProviderError

_BAR_COLUMNS = (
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
)
_FUNDAMENTAL_COLUMNS = (
    "ticker",
    "observed_at",
    "available_at",
    "return_on_equity",
    "net_margin",
    "free_cash_flow_margin",
    "debt_to_equity",
    "earnings_yield",
    "free_cash_flow_yield",
    "factor_coverage",
    "provider",
)


def _ticker(value: str) -> str:
    if type(value) is not str:
        raise ValueError("invalid holding ticker")
    result = value.strip().upper().replace(".", "-")
    if (
        not result
        or len(result) > 16
        or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-" for character in result)
    ):
        raise ValueError("invalid holding ticker")
    return result


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("decision time must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class HoldingIdentity:
    ticker: str
    name: str
    exchange: str
    sector: str
    cik: str | None
    listing_state: str
    source: str
    validated_at: datetime


@dataclass(frozen=True, slots=True)
class HoldingDataBundle:
    identity: HoldingIdentity
    bars: pd.DataFrame
    fundamentals: Mapping[str, Any] | None
    sources: Mapping[str, str]


class PublishedListingProvider:
    """Reuse the immutable listing frame already admitted into the live snapshot."""

    def __init__(self, data: Any) -> None:
        self.data = data

    def current(self) -> pd.DataFrame:
        frame = self.data.read_frame("listings", DataMode.LIVE)
        if not isinstance(frame, pd.DataFrame) or not {
            "ticker",
            "name",
            "exchange",
            "active",
        } <= set(frame.columns):
            raise ProviderError(
                "Published holding identity source is unavailable",
                category="identity_unavailable",
                retryable=True,
                provider="nasdaq_trader",
                dataset="us_equity_listings",
            )
        return frame.copy()


@dataclass(frozen=True, slots=True)
class PublishedHoldingHistory:
    bars: pd.DataFrame
    primary_provider: str
    secondary_provider: str
    exclusions: tuple[tuple[str, str], ...]


class PublishedHoldingHistoryProvider:
    """Serve holding history from the already verified active LIVE snapshot."""

    _REQUIRED_SOURCES = frozenset(
        {
            "alpaca_sip/us_equity_daily_bars",
            "massive_bars/us_equity_daily_bars",
        }
    )

    def __init__(self, data: Any, data_authorities: Any) -> None:
        self.data = data
        self.data_authorities = data_authorities

    def build(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        as_of: datetime,
        purpose: str,
    ) -> PublishedHoldingHistory:
        normalized = tuple(sorted({_ticker(symbol) for symbol in symbols}))
        cutoff = _aware(as_of)
        if (
            not normalized
            or type(start) is not date
            or type(end) is not date
            or start > end
            or purpose != "live_decision"
        ):
            raise ValueError("published holding history scope is invalid")
        snapshot = self.data.active_snapshot(DataMode.LIVE)
        status = self.data_authorities.active_status()
        formal = status.get("formal_data_available") if isinstance(status, Mapping) else None
        sources = status.get("sources") if isinstance(status, Mapping) else None
        if (
            not isinstance(status, Mapping)
            or status.get("snapshot_id") != snapshot.id
            or not isinstance(formal, Mapping)
            or formal.get("live_decision") is not True
            or not isinstance(sources, list)
            or not self._REQUIRED_SOURCES <= set(sources)
            or snapshot.latest_session > cutoff.date()
        ):
            raise ProviderError(
                "Published holding history authority is unavailable",
                category="identity_unavailable",
                retryable=True,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        frame = self.data.read_frame("bars", DataMode.LIVE)
        if not isinstance(frame, pd.DataFrame) or not {"session", "ticker"} <= set(frame.columns):
            raise ProviderError(
                "Published holding history is unavailable",
                category="history_unavailable",
                retryable=True,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        result = frame.copy()
        result["ticker"] = (
            result["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False)
        )
        result["session"] = pd.to_datetime(result["session"], errors="raise").dt.date
        result = result.loc[
            result["ticker"].isin(normalized)
            & result["session"].ge(start)
            & result["session"].le(end)
        ].reset_index(drop=True)
        observed = set(result["ticker"].astype(str))
        exclusions = tuple(
            (symbol, "point_in_time_incomplete") for symbol in normalized if symbol not in observed
        )
        return PublishedHoldingHistory(
            bars=result,
            primary_provider="alpaca_sip",
            secondary_provider="massive_bars",
            exclusions=exclusions,
        )


class HoldingDataProvider:
    def __init__(
        self,
        listing_provider: Any,
        authoritative_history: Any,
        *,
        secondary_history: Any | None = None,
        massive_history: Any | None = None,
        fundamental_provider: Any | None = None,
        clock: Any = lambda: datetime.now(UTC),
    ) -> None:
        self.listing_provider = listing_provider
        self.authoritative_history = authoritative_history
        self.secondary_history = secondary_history
        self.massive_history = massive_history
        self.fundamental_provider = fundamental_provider
        self.clock = clock

    def validate(self, ticker: str) -> HoldingIdentity:
        normalized = _ticker(ticker)
        frame = self.listing_provider.current()
        if not isinstance(frame, pd.DataFrame) or not {
            "ticker",
            "name",
            "exchange",
            "active",
        } <= set(frame.columns):
            raise ProviderError(
                "Holding identity source is unavailable",
                category="identity_unavailable",
                retryable=True,
            )
        candidates = frame.loc[
            frame["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False) == normalized
        ]
        if candidates.empty:
            raise ProviderError(
                "Holding ticker is not a recognized US listing",
                category="invalid_ticker",
                retryable=False,
            )
        if len(candidates) != 1:
            raise ProviderError(
                "Holding identity source is ambiguous",
                category="identity_unavailable",
                retryable=True,
            )
        row = candidates.iloc[0]
        if not bool(row["active"]):
            raise ProviderError(
                "Holding ticker is not an active listing",
                category="inactive_listing",
                retryable=False,
            )
        now = self.clock()
        return HoldingIdentity(
            ticker=normalized,
            name=str(row["name"]).strip(),
            exchange=str(row["exchange"]).strip(),
            sector=(
                str(row["sector"]).strip()
                if "sector" in candidates.columns and pd.notna(row["sector"])
                else "Unknown"
            ),
            cik=(
                str(row["cik"]).zfill(10)
                if "cik" in candidates.columns and pd.notna(row["cik"])
                else None
            ),
            listing_state="active",
            source="nasdaq_trader",
            validated_at=_aware(now),
        )

    @staticmethod
    def _usable_bars(frame: object, ticker: str) -> pd.DataFrame | None:
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            return None
        if not set(_BAR_COLUMNS) <= set(frame.columns):
            return None
        result = frame.loc[:, _BAR_COLUMNS].copy()
        result["ticker"] = (
            result["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False)
        )
        if set(result["ticker"]) != {ticker}:
            return None
        result["session"] = pd.to_datetime(result["session"], errors="coerce").dt.date
        if result["session"].isna().any() or result["session"].duplicated().any():
            return None
        for column in _BAR_COLUMNS[2:]:
            result[column] = pd.to_numeric(result[column], errors="coerce")
            if result[column].isna().any() or not result[column].map(math.isfinite).all():
                return None
        if (result[["open", "high", "low", "close", "adjusted_close"]] <= 0).any().any():
            return None
        if (result["volume"] < 0).any():
            return None
        return result.sort_values("session").reset_index(drop=True)

    def _formal_history(
        self,
        ticker: str,
        start: date,
        end: date,
        decision_time: datetime,
    ) -> tuple[pd.DataFrame, str]:
        build = getattr(self.authoritative_history, "build", None)
        if not callable(build):
            raise ValueError("formal holding history dependencies are invalid")
        result = build(
            symbols=(ticker,),
            start=start,
            end=end,
            as_of=decision_time,
            purpose="live_decision",
        )
        exclusions = dict(getattr(result, "exclusions", ()))
        if ticker in exclusions:
            reason = exclusions[ticker]
            raise ProviderError(
                "Holding history did not pass formal evidence checks",
                category=(
                    reason
                    if reason in {"evidence_mismatch", "point_in_time_incomplete"}
                    else "bootstrap_in_progress"
                ),
                retryable=reason != "evidence_mismatch",
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        if (
            getattr(result, "primary_provider", None) != "alpaca_sip"
            or getattr(result, "secondary_provider", None) != "massive_bars"
        ):
            raise ProviderError(
                "Holding history authority identity is invalid",
                category="schema_changed",
                retryable=False,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        frame = self._usable_bars(getattr(result, "bars", None), ticker)
        if frame is None:
            raise ProviderError(
                "Holding history is unavailable",
                category="point_in_time_incomplete",
                retryable=False,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        return frame, "alpaca_sip+massive_bars"

    def _legacy_history(self, ticker: str, start: date, end: date) -> tuple[pd.DataFrame, str]:
        try:
            frame = self._usable_bars(
                self.authoritative_history.prices([ticker], start, end), ticker
            )
            if frame is not None:
                return frame, "yahoo"
        except ProviderError as error:
            if not error.retryable:
                raise
        if self.massive_history is not None:
            try:
                frame = self._usable_bars(self.massive_history.prices([ticker], start, end), ticker)
                if frame is not None:
                    return frame, "massive"
            except ProviderError as error:
                if not error.retryable:
                    raise
        raise ProviderError(
            "Holding history is unavailable",
            category="history_unavailable",
            retryable=True,
        )

    def fetch(
        self,
        ticker: str,
        start: date,
        end: date,
        decision_time: datetime,
    ) -> HoldingDataBundle:
        decision = _aware(decision_time)
        identity = self.validate(ticker)
        bars, history_source = (
            self._formal_history(identity.ticker, start, end, decision)
            if self.secondary_history is not None
            else self._legacy_history(identity.ticker, start, end)
        )
        latest_price = float(bars.iloc[-1]["adjusted_close"])
        fundamental: Mapping[str, Any] | None = None
        fundamental_source = "unavailable"
        if self.fundamental_provider is not None:
            try:
                frame = self.fundamental_provider.fundamentals(
                    [identity.ticker], decision, {identity.ticker: latest_price}
                )
                if (
                    isinstance(frame, pd.DataFrame)
                    and not frame.empty
                    and set(_FUNDAMENTAL_COLUMNS) <= set(frame.columns)
                ):
                    rows = frame.loc[frame["ticker"] == identity.ticker]
                    if len(rows) == 1:
                        row = rows.loc[:, _FUNDAMENTAL_COLUMNS].iloc[0].to_dict()
                        fundamental = MappingProxyType(row)
                        provider = row.get("provider")
                        if type(provider) is str and provider.strip():
                            fundamental_source = provider.strip()
            except ProviderError:
                fundamental = None
                fundamental_source = "unavailable"
        return HoldingDataBundle(
            identity=identity,
            bars=bars,
            fundamentals=fundamental,
            sources=MappingProxyType(
                {"history": history_source, "fundamentals": fundamental_source}
            ),
        )
