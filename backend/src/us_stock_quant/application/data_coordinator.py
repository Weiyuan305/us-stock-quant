from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import numpy as np
import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.data_quality import classify_freshness
from us_stock_quant.domain.market_data import reconcile_close
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import membership_frame
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore, StagedSnapshot


def _frame_hash(frame: pd.DataFrame) -> str:
    values = pd.util.hash_pandas_object(frame, index=True).values.tobytes()
    return hashlib.sha256(values).hexdigest()


@dataclass(frozen=True, slots=True)
class SnapshotCandidate:
    snapshot: SnapshotRef
    staged: StagedSnapshot
    checksum: str


class DailySnapshotCoordinator:
    """Build one immutable research snapshot from explicitly assigned free sources."""

    def __init__(
        self,
        database: Database,
        store: SnapshotStore,
        seed_provider: Any,
        bars_provider: Any,
        universe_provider: Any,
        fundamental_provider: Any | None,
        macro_provider: Any,
        close_validator: Any | None,
        historical_universe_provider: Any | None = None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.database = database
        self.store = store
        self.seed_provider = seed_provider
        self.bars_provider = bars_provider
        self.universe_provider = universe_provider
        self.fundamental_provider = fundamental_provider
        self.macro_provider = macro_provider
        self.close_validator = close_validator
        self.historical_universe_provider = historical_universe_provider
        self.clock = clock

    def _seed(
        self,
    ) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str], dict[str, object]]:
        load_symbols = getattr(self.seed_provider, "symbols", None)
        if callable(load_symbols):
            raw_symbols = load_symbols()
        else:
            payload = getattr(self.seed_provider, "seed_payload", None)
            if type(payload) is not dict or type(payload.get("symbols")) is not list:
                raise ValueError("research universe provider is invalid")
            raw_symbols = payload["symbols"]
        symbols = sorted(raw_symbols, key=lambda item: item["ticker"])
        sectors = {str(item["ticker"]): str(item["sector"]) for item in symbols}
        names = {str(item["ticker"]): str(item["name"]) for item in symbols}
        identity_method = getattr(self.seed_provider, "identity", None)
        identity = (
            dict(identity_method())
            if callable(identity_method)
            else {
                "schema_version": 0,
                "source": "injected-test-universe",
                "checksum": canonical_checksum(symbols),
            }
        )
        return symbols, sectors, names, identity

    @staticmethod
    def _placeholder_fundamentals(tickers: list[str], observed_at: datetime) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "ticker": tickers,
                "observed_at": observed_at,
                "available_at": pd.NaT,
                "return_on_equity": np.nan,
                "net_margin": np.nan,
                "free_cash_flow_margin": np.nan,
                "debt_to_equity": np.nan,
                "earnings_yield": np.nan,
                "free_cash_flow_yield": np.nan,
                "factor_coverage": 0.0,
                "provider": "unavailable",
            }
        )

    def _fundamentals(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: dict[str, float],
    ) -> tuple[pd.DataFrame, pd.DataFrame | None]:
        if self.fundamental_provider is None:
            return self._placeholder_fundamentals(tickers, decision_time), None
        snapshot_method = getattr(self.fundamental_provider, "fundamentals_with_facts", None)
        if callable(snapshot_method):
            frame, facts = snapshot_method(tickers, decision_time, latest_prices)
            facts = facts.copy()
        else:
            frame = self.fundamental_provider.fundamentals(tickers, decision_time, latest_prices)
            facts = None
        frame = frame.copy()
        if frame.empty:
            return self._placeholder_fundamentals(tickers, decision_time), facts
        frame = frame.set_index("ticker").reindex(tickers).reset_index()
        frame["provider"] = frame["provider"].fillna("unavailable")
        frame["factor_coverage"] = pd.to_numeric(frame["factor_coverage"], errors="coerce").fillna(
            0.0
        )
        return frame, facts

    def _market(self, start: date, end: date, latest_session: date) -> tuple[pd.DataFrame, date]:
        market_prices = self.bars_provider.prices(["SPY", "QQQ", "^VIX"], start, end)
        if market_prices.empty:
            raise ProviderError("market reference series are empty", retryable=True)
        series_names = {"SPY": "SPY", "QQQ": "QQQ", "^VIX": "VIX"}
        market_prices = market_prices.copy()
        market_prices["series"] = market_prices["ticker"].map(series_names)
        market = market_prices.dropna(subset=["series"]).rename(
            columns={"adjusted_close": "value"}
        )[["session", "series", "value"]]
        rates = self.macro_provider.rates(latest_session.year).copy()
        if rates.empty:
            raise ProviderError("Treasury returned no rates", retryable=True)
        rates["series"] = rates["term"].map({"3M": "3M", "10Y": "TNX"})
        rates = rates.dropna(subset=["series"]).rename(columns={"observation_date": "session"})[
            ["session", "series", "value"]
        ]
        macro_latest = pd.to_datetime(rates["session"]).max().date()
        market["session"] = pd.to_datetime(market["session"]).dt.date
        rates["session"] = pd.to_datetime(rates["session"]).dt.date
        combined = (
            pd.concat([market, rates], ignore_index=True)
            .drop_duplicates(["session", "series"], keep="last")
            .sort_values(["session", "series"])
            .reset_index(drop=True)
        )
        required = {"SPY", "QQQ", "VIX", "TNX", "3M"}
        missing = sorted(required.difference(combined["series"].unique()))
        if missing:
            raise ProviderError(f"market series are missing: {', '.join(missing)}", retryable=True)
        return combined, macro_latest

    def stage(self, *, years: int = 10) -> SnapshotCandidate:
        if not 2 <= years <= 20:
            raise ValueError("live history must be between 2 and 20 years")
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("coordinator clock must be timezone-aware")
        symbols, sectors, names, research_universe_identity = self._seed()
        requested = [str(item["ticker"]) for item in symbols]
        listing_frame = self.universe_provider.current()
        active = set(listing_frame.loc[listing_frame["active"].astype(bool), "ticker"].astype(str))
        tickers = [ticker for ticker in requested if ticker in active]
        exclusions: list[dict[str, str]] = [
            {
                "ticker": ticker,
                "code": "inactive_listing",
                "message": "Ticker is not active in the Nasdaq Trader listing files.",
            }
            for ticker in requested
            if ticker not in active
        ]
        if not tickers:
            raise ProviderError("Nasdaq validation returned no active seed stocks", retryable=True)

        end = now.date() + timedelta(days=1)
        start = now.date() - timedelta(days=round(365.25 * years))
        bars = self.bars_provider.prices(tickers, start, end)
        if bars.empty:
            raise ProviderError("Yahoo returned no price history", retryable=True)
        required_adjusted = {
            "adjustment_factor",
            "adjusted_open",
            "adjusted_high",
            "adjusted_low",
            "adjusted_close",
        }
        missing_adjusted = sorted(required_adjusted.difference(bars.columns))
        if missing_adjusted:
            raise ProviderError(
                f"Yahoo normalized bars are missing: {', '.join(missing_adjusted)}",
                retryable=False,
            )
        bars = bars[bars["ticker"].isin(tickers)].copy()
        bars["sector"] = bars["ticker"].map(sectors)
        usable: list[str] = []
        for ticker in tickers:
            count = int((bars["ticker"] == ticker).sum())
            if count >= 252:
                usable.append(ticker)
            else:
                exclusions.append(
                    {
                        "ticker": ticker,
                        "code": "insufficient_live_history",
                        "message": f"Only {count} sessions are available; 252 are required.",
                    }
                )
        if not usable:
            raise ProviderError("Yahoo returned no stocks with sufficient history", retryable=True)
        bars = (
            bars[bars["ticker"].isin(usable)]
            .sort_values(["session", "ticker"])
            .reset_index(drop=True)
        )
        latest_session = pd.to_datetime(bars["session"]).max().date()
        latest_rows = bars.sort_values("session").groupby("ticker", sort=False).tail(1)
        latest_prices = dict(
            zip(latest_rows["ticker"], latest_rows["adjusted_close"].astype(float), strict=True)
        )
        decision_time = datetime.combine(latest_session, time.max, tzinfo=UTC)
        fundamentals, sec_facts = self._fundamentals(usable, decision_time, latest_prices)
        fundamental_coverage = float(fundamentals["factor_coverage"].mean())
        market, macro_latest = self._market(start, end, latest_session)

        crosscheck_status = "unconfigured" if self.close_validator is None else "unavailable"
        close_check_provider = "unavailable"
        crosscheck_missing_symbols = list(usable)
        if self.close_validator is not None:
            secondary = self.close_validator.latest_closes(usable)
            close_check_provider = str(
                getattr(self.close_validator, "provider_name", "twelve-data")
            )
            checks = {
                ticker: reconcile_close(latest_prices[ticker], value)
                for ticker, value in secondary.items()
                if ticker in latest_prices
            }
            crosscheck_missing_symbols = sorted(set(usable).difference(checks))
            if checks:
                crosscheck_status = "partial" if crosscheck_missing_symbols else "passed"
                for ticker, check in checks.items():
                    if not check.accepted:
                        crosscheck_status = "pending_review"
                        exclusions.append(
                            {
                                "ticker": ticker,
                                "code": "close_crosscheck_failed",
                                "message": (
                                    f"Close difference {check.difference:.4f} exceeds "
                                    f"threshold {check.threshold:.4f}."
                                ),
                            }
                        )

        universe = pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "name": names[ticker],
                    "sector": sectors[ticker],
                    "start_date": start,
                    "end_date": None,
                }
                for ticker in usable
            ]
        )
        frames = {
            "bars": bars,
            "fundamentals": fundamentals,
            "universe": universe,
            "market": market,
        }
        if sec_facts is not None and not sec_facts.empty:
            frames["sec_facts"] = sec_facts
        historical_universe_state = "unconfigured"
        historical_universe_version: str | None = None
        historical_universe_checksum: str | None = None
        if self.historical_universe_provider is not None:
            try:
                identity = self.historical_universe_provider.identity()
                history = self.historical_universe_provider.historical()
                historical_universe_version = str(identity["git_commit"])
                historical_universe_checksum = str(identity["sha256"])
                frames["universe_history"] = membership_frame(
                    history,
                    source="sp500-reference",
                    version=historical_universe_version,
                    checksum=historical_universe_checksum,
                )
                historical_universe_state = "available"
            except ProviderError:
                historical_universe_state = "unavailable"
                historical_universe_version = None
                historical_universe_checksum = None
        providers = {
            "bars": "yahoo-finance-free",
            "fundamentals": "sec-edgar" if self.fundamental_provider is not None else "unavailable",
            "macro": "us-treasury",
            "universe": "nasdaq-trader",
            "close_check": close_check_provider,
        }
        source_timestamp = listing_frame.attrs.get("source_timestamps")
        stable_metadata = {
            "providers": providers,
            "crosscheck_status": crosscheck_status,
            "crosscheck_coverage": ((len(usable) - len(crosscheck_missing_symbols)) / len(usable)),
            "crosscheck_missing_symbols": crosscheck_missing_symbols,
            "fundamental_coverage": fundamental_coverage,
            "macro_latest_date": macro_latest,
            "universe_source_timestamp": source_timestamp,
            "research_universe_identity": research_universe_identity,
            "latest_session": latest_session,
            "symbol_count": len(usable),
            "requested_symbol_count": len(requested),
            "exclusions": exclusions,
            "history_start": start,
            "historical_universe_state": historical_universe_state,
            "historical_universe_version": historical_universe_version,
            "historical_universe_checksum": historical_universe_checksum,
        }
        checksum = canonical_checksum(
            {
                "frames": {name: _frame_hash(frame) for name, frame in frames.items()},
                **stable_metadata,
            }
        )
        snapshot_id = f"live-{latest_session.isoformat()}-{checksum[:10]}"
        expected = TradingCalendar().latest_completed_session(now)
        state = classify_freshness(expected, latest_session)
        partial = (
            bool(exclusions)
            or self.fundamental_provider is None
            or crosscheck_status != "passed"
            or fundamental_coverage < 0.8
            or historical_universe_state != "available"
        )
        if state is DataState.FRESH and partial:
            state = DataState.PARTIAL
        metadata = {
            **stable_metadata,
            "provider": "multi-source-free",
            "provider_version": "northstar-v1",
            "dataset_checksum": checksum,
        }
        staged = self.store.stage(snapshot_id, DataMode.LIVE, frames, metadata)
        snapshot = SnapshotRef(snapshot_id, DataMode.LIVE, latest_session, state)
        return SnapshotCandidate(snapshot=snapshot, staged=staged, checksum=checksum)
