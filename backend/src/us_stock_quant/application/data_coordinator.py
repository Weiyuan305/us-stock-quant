from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.data_authority import (
    DataAuthorityManifest,
    DataPurpose,
    DataUsageGrant,
    SourceEvidence,
)
from us_stock_quant.domain.data_quality import classify_freshness
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import (
    assess_point_in_time_price_coverage,
    expand_membership_by_session,
    membership_frame,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.sec_provider import SecEvidenceBundle
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore, StagedSnapshot


def _frame_hash(frame: pd.DataFrame) -> str:
    values = pd.util.hash_pandas_object(frame, index=True).values.tobytes()
    return hashlib.sha256(values).hexdigest()


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SnapshotCandidate:
    snapshot: SnapshotRef
    staged: StagedSnapshot
    checksum: str
    authorities: tuple[DataAuthorityManifest, ...]


@dataclass(frozen=True, slots=True)
class _SourceDescriptor:
    provider: str
    dataset: str
    evidence_ids: tuple[str, ...]
    row_count: int
    latest_available_at: datetime
    content_checksum: str


class DailySnapshotCoordinator:
    """Build one immutable LIVE snapshot from licensed, receipt-backed sources."""

    def __init__(
        self,
        database: Database,
        store: SnapshotStore,
        *,
        research_universe: object,
        market_data: object,
        listing_provider: object,
        sec_provider: object,
        treasury_provider: object,
        historical_universe_provider: object,
        usage_authority: object,
        sec_evidence_store: object,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        required = (
            research_universe,
            market_data,
            listing_provider,
            sec_provider,
            treasury_provider,
            historical_universe_provider,
            usage_authority,
            sec_evidence_store,
        )
        if any(item is None for item in required):
            raise ValueError("formal LIVE data dependencies are required")
        self.database = database
        self.store = store
        self.research_universe = research_universe
        self.market_data = market_data
        self.listing_provider = listing_provider
        self.sec_provider = sec_provider
        self.treasury_provider = treasury_provider
        self.historical_universe_provider = historical_universe_provider
        self.usage_authority = usage_authority
        self.sec_evidence_store = sec_evidence_store
        self.clock = clock
        self.calendar = TradingCalendar()

    def _seed(
        self,
    ) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str], dict[str, object]]:
        load_symbols = getattr(self.research_universe, "symbols", None)
        identity_method = getattr(self.research_universe, "identity", None)
        if not callable(load_symbols) or not callable(identity_method):
            raise ValueError("research universe provider is invalid")
        symbols = sorted(load_symbols(), key=lambda item: item["ticker"])
        if not symbols:
            raise ValueError("research universe is empty")
        sectors = {str(item["ticker"]): str(item["sector"]) for item in symbols}
        names = {str(item["ticker"]): str(item["name"]) for item in symbols}
        identity = dict(identity_method())
        if type(identity.get("checksum")) is not str:
            raise ValueError("research universe identity is invalid")
        return symbols, sectors, names, identity

    def _resolve(
        self,
        provider: str,
        dataset: str,
        purpose: str,
        as_of: datetime,
    ) -> DataUsageGrant:
        resolve = getattr(self.usage_authority, "resolve", None)
        if not callable(resolve):
            raise ValueError("data usage authority resolver is invalid")
        grant = resolve(provider=provider, dataset=dataset, purpose=purpose, now=as_of)
        if not isinstance(grant, DataUsageGrant):
            raise ValueError("data usage authority resolver returned invalid authority")
        return grant

    def _authority(
        self,
        *,
        purpose: DataPurpose,
        as_of: datetime,
        universe_checksum: str,
        descriptors: tuple[_SourceDescriptor, ...],
        exclusions: tuple[tuple[str, str], ...],
    ) -> DataAuthorityManifest:
        sources = tuple(
            SourceEvidence.create(
                grant=self._resolve(item.provider, item.dataset, purpose, as_of),
                purpose=purpose,
                evidence_ids=item.evidence_ids,
                row_count=item.row_count,
                latest_available_at=item.latest_available_at,
                content_checksum=item.content_checksum,
            )
            for item in descriptors
        )
        return DataAuthorityManifest.create(
            purpose=purpose,
            as_of=as_of,
            universe_checksum=universe_checksum,
            sources=sources,
            exclusions=exclusions,
        )

    def _treasury(self, start: date, end: date) -> tuple[pd.DataFrame, datetime, str]:
        rates_method = getattr(self.treasury_provider, "rates", None)
        if not callable(rates_method):
            raise ValueError("official rate provider is invalid")
        frames = [rates_method(year).copy() for year in range(start.year, end.year + 1)]
        if not frames or any(frame.empty for frame in frames):
            raise ProviderError("official rates are historically incomplete", retryable=True)
        rates = pd.concat(frames, ignore_index=True)
        required = {"observation_date", "term", "value", "provider", "fetched_at"}
        if not required <= set(rates):
            raise ProviderError("official rate evidence schema is invalid", retryable=False)
        rates["fetched_at"] = pd.to_datetime(rates["fetched_at"], utc=True, errors="raise")
        fetched_at = rates["fetched_at"].max().to_pydatetime()
        rates["series"] = rates["term"].map({"3M": "3M", "10Y": "TNX"})
        result = rates.dropna(subset=["series"]).rename(columns={"observation_date": "session"})[
            ["session", "series", "value"]
        ]
        result["session"] = pd.to_datetime(result["session"], errors="raise").dt.date
        result = result.drop_duplicates(["session", "series"], keep="last")
        if set(result["series"]) != {"3M", "TNX"}:
            raise ProviderError("official rate term coverage is incomplete", retryable=True)
        providers = set(rates["provider"].astype(str))
        if providers != {"federal-reserve-fred"}:
            raise ProviderError("official rate provider identity is invalid", retryable=False)
        return (
            result.sort_values(["session", "series"], ignore_index=True),
            fetched_at,
            "federal_reserve_fred",
        )

    def stage(self, *, years: int = 10) -> SnapshotCandidate:
        if not 2 <= years <= 20:
            raise ValueError("live history must be between 2 and 20 years")
        started_at = _aware(self.clock(), "coordinator clock")
        latest_expected = self.calendar.latest_completed_session(started_at)
        start = latest_expected - timedelta(days=round(365.25 * years))
        sessions = self.calendar.sessions_in_range(start, latest_expected)

        symbols, sectors, names, research_identity = self._seed()
        requested = tuple(str(item["ticker"]) for item in symbols)
        listing_method = getattr(self.listing_provider, "current", None)
        if not callable(listing_method):
            raise ValueError("Nasdaq listing provider is invalid")
        listing = listing_method().copy()
        listing_received_at = _aware(self.clock(), "Nasdaq listing receipt time")
        if not {"ticker", "active"} <= set(listing):
            raise ProviderError("Nasdaq listing schema is invalid", retryable=False)
        active = set(listing.loc[listing["active"].astype(bool), "ticker"].astype(str))
        current = tuple(ticker for ticker in requested if ticker in active)
        live_exclusions: list[tuple[str, str]] = [
            (ticker, "inactive_listing") for ticker in requested if ticker not in active
        ]
        if not current:
            raise ProviderError(
                "Nasdaq validation returned no active research stocks",
                retryable=True,
            )

        identity_method = getattr(self.historical_universe_provider, "identity", None)
        history_method = getattr(self.historical_universe_provider, "historical", None)
        if not callable(identity_method) or not callable(history_method):
            raise ValueError("historical universe provider is invalid")
        historical_identity = dict(identity_method())
        history = history_method()
        history_received_at = _aware(self.clock(), "historical universe receipt time")
        history_checksum = str(historical_identity.get("sha256") or "")
        history_version = str(historical_identity.get("git_commit") or "")
        history_frame = membership_frame(
            history,
            source="sp500-reference",
            version=history_version,
            checksum=history_checksum,
        )
        expanded = expand_membership_by_session(history, sessions)
        historical_tickers = set().union(*expanded.values()) if expanded else set()
        if not historical_tickers:
            raise ProviderError(
                "historical universe has no coverage for the request",
                retryable=False,
            )

        market_symbols = tuple(sorted({*current, *historical_tickers, "SPY", "QQQ"}))
        build_market = getattr(self.market_data, "build", None)
        build_index = getattr(self.market_data, "build_index", None)
        if not callable(build_market) or not callable(build_index):
            raise ValueError("authoritative market data service is invalid")
        market_result = build_market(
            symbols=market_symbols,
            start=start,
            end=latest_expected,
            as_of=started_at,
            purpose="historical_backtest",
        )
        vix_result = build_index(
            symbol="I:VIX",
            start=start,
            end=latest_expected,
            as_of=started_at,
            purpose="historical_backtest",
        )
        bars = market_result.bars.copy()
        if bars.empty:
            raise ProviderError("authoritative market evidence is empty", retryable=True)
        bars["sector"] = bars["ticker"].map(sectors)
        market_exclusions = list(market_result.exclusions)
        excluded = {ticker for ticker, _code in market_exclusions}

        usable: list[str] = []
        for ticker in current:
            count = int(bars["ticker"].eq(ticker).sum())
            if ticker not in excluded and count >= 252:
                usable.append(ticker)
            elif ticker not in excluded:
                live_exclusions.append((ticker, "insufficient_live_history"))
        if not usable:
            raise ProviderError("no research stocks have sufficient formal history", retryable=True)
        latest_rows = (
            bars.loc[bars["ticker"].isin(usable)]
            .sort_values("session")
            .groupby("ticker", sort=False)
            .tail(1)
        )
        latest_session = pd.to_datetime(latest_rows["session"], errors="raise").max().date()
        latest_prices = dict(
            zip(
                latest_rows["ticker"],
                latest_rows["adjusted_close"].astype(float),
                strict=True,
            )
        )

        sec_method = getattr(self.sec_provider, "fundamentals_with_evidence", None)
        if not callable(sec_method):
            raise ValueError("SEC evidence provider is invalid")
        sec_bundle = sec_method(usable, started_at, latest_prices)
        if not isinstance(sec_bundle, SecEvidenceBundle) or sec_bundle.facts.empty:
            raise ProviderError("SEC returned no point-in-time facts", retryable=True)
        fundamentals = sec_bundle.fundamentals.copy()
        facts = sec_bundle.facts.copy()
        if facts["available_at"].gt(started_at).any():
            raise ValueError("SEC evidence exceeds the snapshot decision time")
        observed_fundamentals = set(fundamentals["ticker"].astype(str))
        for ticker in usable:
            if ticker not in observed_fundamentals:
                live_exclusions.append((ticker, "sec_fundamentals_missing"))
        fundamentals = fundamentals.set_index("ticker").reindex(usable).reset_index()
        fundamentals["provider"] = fundamentals["provider"].fillna("sec-edgar")
        fundamentals["factor_coverage"] = pd.to_numeric(
            fundamentals["factor_coverage"], errors="coerce"
        ).fillna(0.0)

        rates, treasury_received_at, rate_provider = self._treasury(start, latest_expected)
        benchmark = bars.loc[bars["ticker"].isin({"SPY", "QQQ"})].rename(
            columns={"ticker": "series", "adjusted_close": "value"}
        )[["session", "series", "value"]]
        market = pd.concat([benchmark, vix_result.frame, rates], ignore_index=True)
        market["session"] = pd.to_datetime(market["session"], errors="raise").dt.date
        market = market.drop_duplicates(["session", "series"], keep="last").sort_values(
            ["session", "series"], ignore_index=True
        )
        if not {"SPY", "QQQ", "VIX", "TNX", "3M"} <= set(market["series"]):
            raise ProviderError("formal market context is incomplete", retryable=True)

        final_as_of = max(
            started_at,
            listing_received_at,
            history_received_at,
            market_result.evidence_as_of,
            vix_result.evidence_as_of,
            sec_bundle.received_at,
            treasury_received_at,
        )
        raw_sec_storage = True
        try:
            self._resolve("sec_edgar", "company_facts", "raw_storage", final_as_of)
        except LookupError:
            raw_sec_storage = False
        publish_sec = getattr(self.sec_evidence_store, "publish", None)
        if not callable(publish_sec):
            raise ValueError("SEC evidence store is invalid")
        sec_relative = publish_sec(sec_bundle, allow_raw_storage=raw_sec_storage)

        available_pairs = {
            (pd.Timestamp(row.session).date(), str(row.ticker))
            for row in bars.itertuples(index=False)
        }
        history_coverage = assess_point_in_time_price_coverage(
            history,
            sessions,
            available_pairs,
        )
        historical_exclusions = [
            (ticker, "historical_price_coverage_incomplete")
            for ticker in sorted({ticker for _session, ticker in history_coverage.missing_pairs})
        ]
        live_exclusions.extend(item for item in market_exclusions if item[0] in set(current))
        all_exclusions = tuple(sorted(set((*live_exclusions, *historical_exclusions))))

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
            "bars": bars.sort_values(["session", "ticker"], ignore_index=True),
            "fundamentals": fundamentals,
            "listings": listing.reset_index(drop=True),
            "rates": rates.reset_index(drop=True),
            "sec_facts": facts,
            "universe": universe,
            "universe_history": history_frame,
            "market": market,
        }

        action_receipts = dict(market_result.corporate_action_receipts)
        action_content_checksums = dict(market_result.corporate_action_content_checksums)
        action_row_counts = dict(market_result.corporate_action_row_counts)
        required_action_providers = {
            "alpaca_corporate_actions",
            "massive_corporate_actions",
        }
        if (
            set(action_receipts) != required_action_providers
            or set(action_content_checksums) != required_action_providers
            or set(action_row_counts) != required_action_providers
        ):
            raise ProviderError("corporate action evidence receipts are incomplete", retryable=True)
        action_latest = market_result.evidence_as_of
        descriptors = (
            _SourceDescriptor(
                "alpaca_sip",
                "us_equity_daily_bars",
                (market_result.primary_receipt_id,),
                market_result.primary_row_count,
                market_result.primary_latest_available_at,
                market_result.primary_content_checksum,
            ),
            _SourceDescriptor(
                "massive_bars",
                "us_equity_daily_bars",
                (market_result.secondary_receipt_id,),
                market_result.secondary_row_count,
                market_result.secondary_latest_available_at,
                market_result.secondary_content_checksum,
            ),
            _SourceDescriptor(
                vix_result.provider,
                "us_index_daily_bars",
                (vix_result.receipt_id,),
                vix_result.row_count,
                vix_result.latest_available_at,
                vix_result.content_checksum,
            ),
            *(
                _SourceDescriptor(
                    provider,
                    "us_equity_corporate_actions",
                    (action_receipts[provider],),
                    action_row_counts[provider],
                    action_latest,
                    action_content_checksums[provider],
                )
                for provider in sorted(required_action_providers)
            ),
            _SourceDescriptor(
                "nasdaq_trader",
                "us_equity_listings",
                (_frame_hash(listing),),
                len(listing),
                listing_received_at,
                _frame_hash(listing),
            ),
            _SourceDescriptor(
                "sec_edgar",
                "company_facts",
                (sec_bundle.content_checksum,),
                len(facts),
                sec_bundle.received_at,
                sec_bundle.content_checksum,
            ),
            _SourceDescriptor(
                "sp500_reference",
                "historical_membership",
                (history_checksum,),
                len(history_frame),
                history_received_at,
                _frame_hash(history_frame),
            ),
            _SourceDescriptor(
                rate_provider,
                "daily_rates",
                (_frame_hash(rates),),
                len(rates),
                treasury_received_at,
                _frame_hash(rates),
            ),
        )
        live_authority = self._authority(
            purpose="live_decision",
            as_of=final_as_of,
            universe_checksum=str(research_identity["checksum"]),
            descriptors=descriptors,
            exclusions=tuple(sorted(set(live_exclusions))),
        )
        historical_authority = self._authority(
            purpose="historical_backtest",
            as_of=final_as_of,
            universe_checksum=history_checksum,
            descriptors=descriptors,
            exclusions=all_exclusions,
        )
        authorities = tuple(
            sorted((live_authority, historical_authority), key=lambda item: item.purpose)
        )
        authority_checksums = {item.purpose: item.checksum for item in authorities}

        stable_metadata = {
            "providers": {
                "bars_primary": "alpaca_sip",
                "bars_secondary": "massive_bars",
                "index": "cboe_indices",
                "fundamentals": "sec_edgar",
                "macro": rate_provider,
                "universe": "nasdaq_trader",
                "historical_universe": "sp500_reference",
            },
            "authority_manifest_checksums": authority_checksums,
            "as_of": final_as_of,
            "latest_session": latest_session,
            "symbol_count": len(usable),
            "requested_symbol_count": len(requested),
            "exclusions": [
                {"ticker": ticker, "code": code, "message": code.replace("_", " ")}
                for ticker, code in all_exclusions
            ],
            "fundamental_coverage": float(fundamentals["factor_coverage"].mean()),
            "macro_latest_date": max(rates["session"]),
            "research_universe_identity": research_identity,
            "historical_universe_version": history_version,
            "historical_universe_checksum": history_checksum,
            "historical_coverage": {
                "expected_pairs": history_coverage.expected_pairs,
                "available_pairs": history_coverage.available_pairs,
                "ratio": history_coverage.ratio,
                "exited_tickers": list(history_coverage.exited_tickers),
            },
            "reconciliation": {
                "coverage_ratio": market_result.reconciliation.coverage_ratio,
                "maximum_difference": max(
                    (
                        value
                        for value in (
                            market_result.reconciliation.maximum_difference_by_symbol.values()
                        )
                        if value is not None
                    ),
                    default=0.0,
                ),
                "checksum": market_result.reconciliation.checksum,
            },
            "sec_evidence_path": str(sec_relative),
            "sec_raw_stored": raw_sec_storage,
        }
        checksum = canonical_checksum(
            {
                "frames": {name: _frame_hash(frame) for name, frame in frames.items()},
                **stable_metadata,
            }
        )
        snapshot_id = f"live-{latest_session.isoformat()}-{checksum[:10]}"
        state = classify_freshness(latest_expected, latest_session)
        if state is DataState.FRESH and all_exclusions:
            state = DataState.PARTIAL
        metadata = {
            **stable_metadata,
            "provider": "licensed-multi-source",
            "provider_version": "northstar-authority-v1",
            "dataset_checksum": checksum,
        }
        staged = self.store.stage(snapshot_id, DataMode.LIVE, frames, metadata)
        snapshot = SnapshotRef(snapshot_id, DataMode.LIVE, latest_session, state)
        return SnapshotCandidate(snapshot, staged, checksum, authorities)


__all__ = ["DailySnapshotCoordinator", "SnapshotCandidate"]
