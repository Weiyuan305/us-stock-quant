from __future__ import annotations

import hashlib
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from us_stock_quant.application.sec_factor_research import (
    SEC_FOUR_FACTOR_COLUMNS,
    sec_factor_candidate_tags,
)
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.data_authority import (
    DataAuthorityManifest,
    DataPurpose,
    DataUsageGrant,
    SourceEvidence,
)
from us_stock_quant.domain.data_bootstrap import (
    AuthorityReadiness,
    BootstrapTask,
    ReconciliationEvidence,
    SourceReceipt,
    UniverseSnapshotEvidence,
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


_UNIVERSE_EXPOSURE_COLUMNS = [
    "effective_date",
    "ticker",
    "sector",
    "cik",
    "source",
    "version",
    "checksum",
]


def _historical_exposure_frame(
    exposures: object,
    *,
    source: str,
    version: str,
) -> pd.DataFrame:
    if not isinstance(exposures, dict) or not exposures:
        raise ProviderError(
            "Wikimedia historical sector and CIK evidence is incomplete",
            category="point_in_time_incomplete",
            retryable=False,
            provider="wikimedia_sp500",
            dataset="historical_membership",
        )
    normalized: list[dict[str, object]] = []
    for effective_date, members in sorted(exposures.items()):
        if type(effective_date) is not date or not isinstance(members, dict) or not members:
            raise ValueError("historical universe exposure evidence is invalid")
        for raw_ticker, exposure in sorted(members.items()):
            ticker = str(raw_ticker).strip().upper().replace(".", "-")
            sector = str(getattr(exposure, "sector", "")).strip()
            cik = getattr(exposure, "cik", None)
            if not ticker or not sector or (cik is not None and (type(cik) is not int or cik <= 0)):
                raise ValueError("historical universe exposure evidence is invalid")
            normalized.append(
                {
                    "effective_date": effective_date,
                    "ticker": ticker,
                    "sector": sector,
                    "cik": cik,
                }
            )
    identity_checksum = canonical_checksum(normalized)
    frame = pd.DataFrame(normalized)
    frame["source"] = source
    frame["version"] = version
    frame["checksum"] = identity_checksum
    frame = frame[_UNIVERSE_EXPOSURE_COLUMNS].sort_values(
        ["effective_date", "ticker"], ignore_index=True
    )
    if frame.duplicated(["effective_date", "ticker"]).any():
        raise ValueError("historical universe exposure keys are duplicated")
    return frame


def _attach_point_in_time_sectors(
    bars: pd.DataFrame,
    exposures: pd.DataFrame,
    *,
    membership_by_session: dict[date, frozenset[str]],
) -> pd.DataFrame:
    result = bars.drop(columns=["sector", "cik"], errors="ignore").copy()
    result["session"] = pd.to_datetime(result["session"], errors="raise")
    exposure_dates = exposures.copy()
    if "cik" not in exposure_dates:
        exposure_dates["cik"] = np.nan
    exposure_dates = exposure_dates[["effective_date", "ticker", "sector", "cik"]]
    exposure_dates["effective_date"] = pd.to_datetime(
        exposure_dates["effective_date"], errors="raise"
    )
    ordered_membership: list[tuple[pd.Timestamp, frozenset[str]]] = []
    for session, tickers in sorted(membership_by_session.items()):
        if type(session) is not date or not isinstance(tickers, frozenset) or not tickers:
            raise ValueError("historical membership session evidence is invalid")
        normalized_tickers = frozenset(
            str(ticker).strip().upper().replace(".", "-") for ticker in tickers
        )
        if not all(normalized_tickers):
            raise ValueError("historical membership session evidence is invalid")
        ordered_membership.append((pd.Timestamp(session), normalized_tickers))

    membership_dates = [session for session, _tickers in ordered_membership]
    interval_by_ticker_session: dict[tuple[str, pd.Timestamp], int] = {}
    interval_number_by_ticker: dict[str, int] = {}
    previous_members: frozenset[str] = frozenset()
    for session, members in ordered_membership:
        for ticker in members:
            if ticker not in previous_members:
                interval_number_by_ticker[ticker] = interval_number_by_ticker.get(ticker, 0) + 1
            interval_by_ticker_session[(ticker, session)] = interval_number_by_ticker[ticker]
        previous_members = members

    def exposure_interval(ticker: str, effective_date: pd.Timestamp) -> int | None:
        session_index = bisect_right(membership_dates, effective_date) - 1
        if session_index < 0:
            return interval_by_ticker_session.get((ticker, membership_dates[0]))
        return interval_by_ticker_session.get((ticker, membership_dates[session_index]))

    exposure_dates["_membership_interval"] = [
        exposure_interval(str(row.ticker), row.effective_date)
        for row in exposure_dates.itertuples(index=False)
    ]

    parts: list[pd.DataFrame] = []
    expected = sum(len(members) for _session, members in ordered_membership)
    sector_available = 0
    cik_available = 0
    for ticker, ticker_bars in result.groupby("ticker", sort=False):
        ordered = ticker_bars.sort_values("session", kind="stable").copy()
        ordered["_membership_interval"] = [
            interval_by_ticker_session.get((str(ticker), session)) for session in ordered["session"]
        ]
        ordered["_row_order"] = range(len(ordered))
        ticker_exposures = exposure_dates.loc[exposure_dates["ticker"].eq(ticker)].sort_values(
            "effective_date", kind="stable"
        )
        ticker_parts: list[pd.DataFrame] = []
        outside_membership = ordered.loc[ordered["_membership_interval"].isna()].copy()
        outside_membership["sector"] = np.nan
        outside_membership["cik"] = np.nan
        ticker_parts.append(outside_membership)
        for interval in ordered["_membership_interval"].dropna().unique():
            interval_bars = ordered.loc[ordered["_membership_interval"].eq(interval)].copy()
            interval_exposures = ticker_exposures.loc[
                ticker_exposures["_membership_interval"].eq(interval)
            ]
            if interval_exposures.empty:
                interval_bars["sector"] = np.nan
                interval_bars["cik"] = np.nan
            else:
                interval_bars = pd.merge_asof(
                    interval_bars,
                    interval_exposures[["effective_date", "sector", "cik"]],
                    left_on="session",
                    right_on="effective_date",
                    direction="backward",
                    allow_exact_matches=True,
                ).drop(columns="effective_date")
            ticker_parts.append(interval_bars)
        ordered = pd.concat(ticker_parts, ignore_index=True).sort_values(
            "_row_order", kind="stable"
        )
        eligible = ordered["_membership_interval"].notna()
        eligible_rows = ordered.loc[eligible, ["session", "sector", "cik"]].copy()
        sector_available += int(
            eligible_rows.loc[eligible_rows["sector"].notna(), "session"].nunique()
        )
        eligible_ciks = pd.to_numeric(eligible_rows["cik"], errors="coerce")
        valid_cik = eligible_ciks.notna() & eligible_ciks.gt(0) & eligible_ciks.mod(1).eq(0)
        cik_available += int(eligible_rows.loc[valid_cik, "session"].nunique())
        parts.append(ordered.drop(columns=["_membership_interval", "_row_order"]))
    attached = pd.concat(parts, ignore_index=True).sort_values(
        ["session", "ticker"], ignore_index=True
    )
    attached["session"] = attached["session"].dt.date
    if expected == 0 or sector_available / expected < 0.95:
        raise ProviderError(
            "Wikimedia historical sector coverage is below 95%",
            category="point_in_time_incomplete",
            retryable=False,
            provider="wikimedia_sp500",
            dataset="historical_membership",
        )
    if cik_available / expected < 0.95:
        raise ProviderError(
            "Wikimedia historical CIK coverage is below 95%",
            category="point_in_time_incomplete",
            retryable=False,
            provider="wikimedia_sp500",
            dataset="historical_membership",
        )
    return attached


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
    symbol: str
    coverage_start: date
    coverage_end: date
    raw_checksum: str
    parser_version: str
    received_at: datetime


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
        receipt_repository: object,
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
            receipt_repository,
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
        self.receipt_repository = receipt_repository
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
        universe: UniverseSnapshotEvidence,
        eligible_symbols: tuple[str, ...],
        reconciliation: object,
        secondary_provider: str,
    ) -> DataAuthorityManifest:
        sources: list[SourceEvidence] = []
        receipts: list[SourceReceipt] = []
        for item in descriptors:
            grant = self._resolve(item.provider, item.dataset, purpose, as_of)
            task = BootstrapTask.create(
                provider=item.provider,
                dataset=item.dataset,
                symbol=item.symbol,
                start=item.coverage_start,
                end=item.coverage_end,
                parameters={"scope": "formal-manifest-v2"},
                priority=0,
                credit_cost=1,
                created_at=item.received_at,
            )
            receipt = SourceReceipt.create(
                task=task,
                received_at=max(item.received_at, item.latest_available_at),
                available_at=item.latest_available_at,
                raw_sha256=item.raw_checksum,
                normalized_sha256=item.content_checksum,
                parser_version=item.parser_version,
                license_ref=grant.license_attestation_id,
                row_count=item.row_count,
            )
            persist = getattr(self.receipt_repository, "complete", None)
            if not callable(persist):
                raise ValueError("formal source receipt repository is invalid")
            persist(receipt, observed_at=as_of)
            receipts.append(receipt)
            sources.append(
                SourceEvidence.create(
                    grant=grant,
                    purpose=purpose,
                    evidence_ids=item.evidence_ids,
                    row_count=item.row_count,
                    latest_available_at=item.latest_available_at,
                    content_checksum=item.content_checksum,
                )
            )

        by_provider = {item.provider: item for item in receipts}
        primary = by_provider["alpaca_sip"]
        secondary = by_provider[secondary_provider]
        mismatch_ratios = getattr(reconciliation, "price_mismatch_ratio_by_symbol", {})
        maxima = {
            "price_mismatch_ratio": max(
                (
                    float(mismatch_ratios[symbol])
                    for symbol in eligible_symbols
                    if mismatch_ratios.get(symbol) is not None
                ),
                default=0.0,
            )
        }
        reconciliation_evidence = ReconciliationEvidence.create(
            primary_receipt_id=primary.id,
            secondary_receipt_id=secondary.id,
            fields=("price_mismatch_ratio",),
            tolerance={
                "price_mismatch_ratio": float(reconciliation.tolerances["price_mismatch_ratio"])
            },
            maxima=maxima,
            outcome="passed",
        )
        readiness = AuthorityReadiness.create(
            state="ready",
            eligible_symbols=eligible_symbols,
            blocked_symbols=(),
            completed=len(eligible_symbols),
            total=len(eligible_symbols),
            next_retry_at=None,
        )
        return DataAuthorityManifest.create_v2(
            purpose=purpose,
            as_of=as_of,
            universe_checksum=universe_checksum,
            sources=tuple(sources),
            exclusions=exclusions,
            receipts=tuple(receipts),
            reconciliations=(reconciliation_evidence,),
            universe=universe,
            readiness=readiness,
            parent_manifest_id=None,
        )

    def _treasury(self, start: date, end: date) -> tuple[pd.DataFrame, datetime, str, str, str]:
        capture_method = getattr(self.treasury_provider, "capture", None)
        if not callable(capture_method):
            raise ValueError("official rate provider is invalid")
        captures = [capture_method(year) for year in range(start.year, end.year + 1)]
        frames = [item.frame.copy() for item in captures]
        if not frames or any(frame.empty for frame in frames):
            raise ProviderError("official rates are historically incomplete", retryable=True)
        rates = pd.concat(frames, ignore_index=True)
        required = {"observation_date", "term", "value", "provider", "fetched_at"}
        if not required <= set(rates):
            raise ProviderError("official rate evidence schema is invalid", retryable=False)
        rates["fetched_at"] = pd.to_datetime(rates["fetched_at"], utc=True, errors="raise")
        fetched_at = max(_aware(item.received_at, "Treasury receipt time") for item in captures)
        rates["series"] = rates["term"].map({"3M": "3M", "10Y": "TNX"})
        result = rates.dropna(subset=["series"]).rename(columns={"observation_date": "session"})[
            ["session", "series", "value"]
        ]
        result["session"] = pd.to_datetime(result["session"], errors="raise").dt.date
        result = result.drop_duplicates(["session", "series"], keep="last")
        if set(result["series"]) != {"3M", "TNX"}:
            raise ProviderError("official rate term coverage is incomplete", retryable=True)
        providers = set(rates["provider"].astype(str))
        if providers != {"us_treasury"}:
            raise ProviderError("official rate provider identity is invalid", retryable=False)
        raw_checksum = canonical_checksum([item.raw_sha256 for item in captures])
        parser_versions = {str(item.parser_version) for item in captures}
        if len(parser_versions) != 1:
            raise ProviderError(
                "official rate parser identity is inconsistent",
                category="schema_changed",
                retryable=False,
                provider="us_treasury",
                dataset="daily_rates",
            )
        parser_version = next(iter(parser_versions))
        return (
            result.sort_values(["session", "series"], ignore_index=True),
            fetched_at,
            "us_treasury",
            raw_checksum,
            parser_version,
        )

    def stage(
        self,
        *,
        years: int = 10,
        progress: Callable[..., None] | None = None,
    ) -> SnapshotCandidate:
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

        history_method = getattr(self.historical_universe_provider, "historical", None)
        if not callable(history_method):
            raise ValueError("historical universe provider is invalid")
        historical_evidence = history_method(start, latest_expected, started_at)
        history = getattr(historical_evidence, "membership", None)
        if not isinstance(history, dict) or not history:
            raise ProviderError(
                "Wikimedia historical membership is incomplete",
                category="point_in_time_incomplete",
                retryable=False,
                provider="wikimedia_sp500",
                dataset="historical_membership",
            )
        source_revisions = getattr(historical_evidence, "source_revisions", ())
        if isinstance(source_revisions, tuple) and source_revisions:
            history_received_at = max(
                _aware(
                    getattr(item, "revision_timestamp", None),
                    "historical universe source revision time",
                )
                for item in source_revisions
            )
            history_version = "+".join(
                str(getattr(item, "revision_id", "")) for item in source_revisions
            )
            if any(not value for value in history_version.split("+")):
                raise ValueError("historical universe source revision is invalid")
        else:
            history_received_at = _aware(
                getattr(historical_evidence, "revision_timestamp", None),
                "historical universe receipt time",
            )
            history_version = str(getattr(historical_evidence, "revision_id", ""))
        history_checksum = str(getattr(historical_evidence, "normalized_members_sha256", ""))
        history_frame = membership_frame(
            history,
            source="wikimedia_sp500",
            version=history_version,
            checksum=history_checksum,
        )
        history_exposure_frame = _historical_exposure_frame(
            getattr(historical_evidence, "exposures", None),
            source="wikimedia_sp500",
            version=history_version,
        )
        expanded = expand_membership_by_session(history, sessions)
        historical_tickers = set().union(*expanded.values()) if expanded else set()
        if not historical_tickers:
            raise ProviderError(
                "historical universe has no coverage for the request",
                retryable=False,
            )
        if progress is not None:
            progress("wikimedia_completed")

        market_symbols = tuple(sorted({*current, *historical_tickers, "SPY", "QQQ"}))
        build_market = getattr(self.market_data, "build", None)
        if not callable(build_market):
            raise ValueError("authoritative market data service is invalid")
        market_kwargs = {
            "symbols": market_symbols,
            "verification_symbols": tuple(sorted({*current, "SPY", "QQQ"})),
            "start": start,
            "end": latest_expected,
            "as_of": started_at,
            "purpose": "historical_backtest",
        }
        if progress is not None:
            market_kwargs["progress"] = progress
        market_result = build_market(**market_kwargs)
        bars = market_result.bars.copy()
        if bars.empty:
            raise ProviderError("authoritative market evidence is empty", retryable=True)
        bars = _attach_point_in_time_sectors(
            bars,
            history_exposure_frame,
            membership_by_session=expanded,
        )
        if progress is not None:
            progress("industry_exposures_completed")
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

        all_latest_rows = (
            bars.sort_values("session", kind="stable").groupby("ticker", sort=False).tail(1)
        )
        all_latest_prices = dict(
            zip(
                all_latest_rows["ticker"].astype(str),
                all_latest_rows["adjusted_close"].astype(float),
                strict=True,
            )
        )
        cik_by_ticker: dict[str, int] = {}
        historical_ciks_by_ticker: dict[str, tuple[int, ...]] = {}
        eligible_exposures = history_exposure_frame.loc[
            pd.to_datetime(history_exposure_frame["effective_date"], errors="raise")
            <= pd.Timestamp(latest_session)
        ].sort_values(["ticker", "effective_date"], kind="stable")
        for ticker, ticker_exposures in eligible_exposures.groupby("ticker", sort=False):
            ordered_ciks: list[int] = []
            for value in ticker_exposures["cik"].dropna().tolist():
                if not float(value).is_integer() or int(value) <= 0:
                    continue
                cik = int(value)
                if cik not in ordered_ciks:
                    ordered_ciks.append(cik)
            if ordered_ciks:
                normalized_ticker = str(ticker)
                historical_ciks_by_ticker[normalized_ticker] = tuple(ordered_ciks)
        latest_members = expanded.get(latest_session, frozenset())
        for row in all_latest_rows.itertuples(index=False):
            ticker = str(row.ticker)
            cik = getattr(row, "cik", None)
            if (
                pd.Timestamp(row.session).date() != latest_session
                or ticker not in latest_members
                or pd.isna(cik)
                or not float(cik).is_integer()
                or int(cik) <= 0
            ):
                continue
            cik_by_ticker[ticker] = int(cik)
        sec_tickers = sorted(({*historical_tickers, *usable}).intersection(all_latest_prices))

        sec_method = getattr(self.sec_provider, "fundamentals_with_evidence", None)
        if not callable(sec_method):
            raise ValueError("SEC evidence provider is invalid")
        sec_bundle = sec_method(
            sec_tickers,
            started_at,
            all_latest_prices,
            cik_by_ticker={
                ticker: cik_by_ticker[ticker] for ticker in sec_tickers if ticker in cik_by_ticker
            },
            historical_ciks_by_ticker={
                ticker: historical_ciks_by_ticker[ticker]
                for ticker in sec_tickers
                if ticker in historical_ciks_by_ticker
            },
        )
        if not isinstance(sec_bundle, SecEvidenceBundle) or sec_bundle.facts.empty:
            raise ProviderError("SEC returned no point-in-time facts", retryable=True)
        fundamentals = sec_bundle.fundamentals.copy()
        facts = sec_bundle.facts.copy()
        if facts["available_at"].gt(started_at).any():
            raise ValueError("SEC evidence exceeds the snapshot decision time")
        factor_tags = sec_factor_candidate_tags(
            facts,
            tuple(sorted(SEC_FOUR_FACTOR_COLUMNS)),
        )
        factor_facts = facts.loc[facts["tag"].isin(factor_tags)].copy()
        if factor_facts.empty:
            raise ProviderError(
                "SEC returned no facts usable by the fixed factor candidates",
                category="point_in_time_incomplete",
                retryable=False,
                provider="sec_edgar",
                dataset="company_facts",
            )
        observed_fundamentals = set(fundamentals["ticker"].astype(str))
        for ticker in usable:
            if ticker not in observed_fundamentals:
                live_exclusions.append((ticker, "sec_fundamentals_missing"))
        fundamentals = fundamentals.set_index("ticker").reindex(usable).reset_index()
        fundamentals["provider"] = fundamentals["provider"].fillna("sec-edgar")
        fundamentals["factor_coverage"] = pd.to_numeric(
            fundamentals["factor_coverage"], errors="coerce"
        ).fillna(0.0)
        if progress is not None:
            progress("sec_completed")

        (
            rates,
            treasury_received_at,
            rate_provider,
            treasury_raw_checksum,
            treasury_parser_version,
        ) = self._treasury(start, latest_expected)
        benchmark = bars.loc[bars["ticker"].isin({"SPY", "QQQ"})].rename(
            columns={"ticker": "series", "adjusted_close": "value"}
        )[["session", "series", "value"]]
        spy = benchmark.loc[benchmark["series"].eq("SPY")].sort_values("session").copy()
        spy_returns = np.log(spy["value"].astype(float)).diff()
        spy["rv20"] = spy_returns.rolling(20).std(ddof=1) * np.sqrt(252)
        spy["rv20_percentile"] = (
            spy["rv20"]
            .rolling(252)
            .apply(
                lambda values: float(pd.Series(values).rank(method="average", pct=True).iloc[-1]),
                raw=False,
            )
        )
        realized_risk = pd.concat(
            [
                spy.dropna(subset=["rv20"]).assign(
                    series="SPY_RV20", value=lambda frame: frame["rv20"]
                )[["session", "series", "value"]],
                spy.dropna(subset=["rv20_percentile"]).assign(
                    series="SPY_RV20_PERCENTILE",
                    value=lambda frame: frame["rv20_percentile"],
                )[["session", "series", "value"]],
            ],
            ignore_index=True,
        )
        if realized_risk["series"].nunique() != 2:
            raise ProviderError(
                "SPY realized-volatility history is incomplete",
                category="point_in_time_incomplete",
                retryable=False,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        market = pd.concat([benchmark, realized_risk, rates], ignore_index=True)
        market["session"] = pd.to_datetime(market["session"], errors="raise").dt.date
        market = market.drop_duplicates(["session", "series"], keep="last").sort_values(
            ["session", "series"], ignore_index=True
        )
        if not {
            "SPY",
            "QQQ",
            "SPY_RV20",
            "SPY_RV20_PERCENTILE",
            "TNX",
            "3M",
        } <= set(market["series"]):
            raise ProviderError("formal market context is incomplete", retryable=True)

        final_as_of = max(
            started_at,
            listing_received_at,
            history_received_at,
            market_result.evidence_as_of,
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
        historical_exclusions.extend(
            (ticker, "sec_historical_company_facts_not_found")
            for gap in sec_bundle.gaps
            for ticker in gap.tickers
        )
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
            "sec_factor_facts": factor_facts,
            "sec_fundamentals": sec_bundle.fundamentals.copy(),
            "sec_facts": facts,
            "universe": universe,
            "universe_history": history_frame,
            "universe_exposures": history_exposure_frame,
            "market": market,
        }

        action_receipts = dict(market_result.corporate_action_receipts)
        action_content_checksums = dict(market_result.corporate_action_content_checksums)
        action_raw_checksums = dict(market_result.corporate_action_raw_checksums)
        action_parser_versions = dict(market_result.corporate_action_parser_versions)
        action_row_counts = dict(market_result.corporate_action_row_counts)
        action_received_times = dict(market_result.corporate_action_received_times)
        required_action_providers = {
            "alpaca_corporate_actions",
            "massive_corporate_actions",
        }
        if (
            set(action_receipts) != required_action_providers
            or set(action_content_checksums) != required_action_providers
            or set(action_raw_checksums) != required_action_providers
            or set(action_parser_versions) != required_action_providers
            or set(action_row_counts) != required_action_providers
            or set(action_received_times) != required_action_providers
        ):
            raise ProviderError("corporate action evidence receipts are incomplete", retryable=True)
        listing_checksum = _frame_hash(listing)
        sec_raw_checksum = canonical_checksum([page.sha256 for page in sec_bundle.pages])
        history_raw_checksum = str(getattr(historical_evidence, "content_sha256", ""))
        history_parser_version = str(
            getattr(historical_evidence, "parser_version", "wikimedia-sp500-v1")
        )
        descriptors = (
            _SourceDescriptor(
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
                evidence_ids=(
                    market_result.primary_receipt_id,
                    market_result.primary_adjusted_receipt_id,
                ),
                row_count=(
                    market_result.primary_row_count + market_result.primary_adjusted_row_count
                ),
                latest_available_at=max(
                    market_result.primary_latest_available_at,
                    market_result.primary_adjusted_latest_available_at,
                ),
                content_checksum=canonical_checksum(
                    {
                        "raw": market_result.primary_content_checksum,
                        "all_adjusted": market_result.primary_adjusted_content_checksum,
                    }
                ),
                symbol="UNIVERSE",
                coverage_start=start,
                coverage_end=latest_expected,
                raw_checksum=canonical_checksum(
                    {
                        "raw": market_result.primary_raw_checksum,
                        "all_adjusted": market_result.primary_adjusted_raw_checksum,
                    }
                ),
                parser_version="alpaca-sip-raw-all-v1",
                received_at=max(
                    market_result.primary_received_at,
                    market_result.primary_adjusted_received_at,
                ),
            ),
            _SourceDescriptor(
                provider=market_result.secondary_provider,
                dataset="us_equity_daily_bars",
                evidence_ids=tuple(market_result.secondary_receipt_ids),
                row_count=market_result.secondary_row_count,
                latest_available_at=market_result.secondary_latest_available_at,
                content_checksum=market_result.secondary_content_checksum,
                symbol="UNIVERSE",
                coverage_start=market_result.secondary_coverage_start,
                coverage_end=market_result.secondary_coverage_end,
                raw_checksum=market_result.secondary_raw_checksum,
                parser_version=market_result.secondary_parser_version,
                received_at=market_result.secondary_received_at,
            ),
            *(
                _SourceDescriptor(
                    provider=provider,
                    dataset="us_equity_corporate_actions",
                    evidence_ids=(action_receipts[provider],),
                    row_count=action_row_counts[provider],
                    latest_available_at=action_received_times[provider],
                    content_checksum=action_content_checksums[provider],
                    symbol="UNIVERSE",
                    coverage_start=start,
                    coverage_end=latest_expected,
                    raw_checksum=action_raw_checksums[provider],
                    parser_version=action_parser_versions[provider],
                    received_at=action_received_times[provider],
                )
                for provider in sorted(required_action_providers)
            ),
            _SourceDescriptor(
                provider="nasdaq_trader",
                dataset="us_equity_listings",
                evidence_ids=(listing_checksum,),
                row_count=len(listing),
                latest_available_at=listing_received_at,
                content_checksum=listing_checksum,
                symbol="UNIVERSE",
                coverage_start=latest_expected,
                coverage_end=latest_expected,
                raw_checksum=listing_checksum,
                parser_version="nasdaq-listings-v1",
                received_at=listing_received_at,
            ),
            _SourceDescriptor(
                provider="sec_edgar",
                dataset="company_facts",
                evidence_ids=(sec_bundle.content_checksum,),
                row_count=len(facts),
                latest_available_at=sec_bundle.received_at,
                content_checksum=sec_bundle.content_checksum,
                symbol="UNIVERSE",
                coverage_start=start,
                coverage_end=latest_expected,
                raw_checksum=sec_raw_checksum,
                parser_version="sec-company-facts-v2",
                received_at=sec_bundle.received_at,
            ),
            _SourceDescriptor(
                provider="wikimedia_sp500",
                dataset="historical_membership",
                evidence_ids=(str(getattr(historical_evidence, "checksum", history_checksum)),),
                row_count=len(history_frame),
                latest_available_at=history_received_at,
                content_checksum=_frame_hash(history_frame),
                symbol="SP500",
                coverage_start=start,
                coverage_end=latest_expected,
                raw_checksum=history_raw_checksum,
                parser_version=history_parser_version,
                received_at=history_received_at,
            ),
            _SourceDescriptor(
                provider=rate_provider,
                dataset="daily_rates",
                evidence_ids=(treasury_raw_checksum,),
                row_count=len(rates),
                latest_available_at=treasury_received_at,
                content_checksum=_frame_hash(rates),
                symbol="UST",
                coverage_start=start,
                coverage_end=latest_expected,
                raw_checksum=treasury_raw_checksum,
                parser_version=treasury_parser_version,
                received_at=treasury_received_at,
            ),
        )
        universe_evidence = UniverseSnapshotEvidence.create(
            as_of=latest_expected,
            source_revision=history_version,
            revision_timestamp=history_received_at,
            members_sha256=history_checksum,
            attribution=str(getattr(historical_evidence, "attribution", "Wikipedia contributors")),
            license_url=str(
                getattr(
                    historical_evidence,
                    "license_url",
                    "https://creativecommons.org/licenses/by-sa/4.0/",
                )
            ),
            reconstruction_version=history_parser_version,
        )
        live_universe_checksum = canonical_checksum(sorted(usable))
        live_universe_evidence = UniverseSnapshotEvidence.create(
            as_of=latest_expected,
            source_revision=history_version,
            revision_timestamp=history_received_at,
            members_sha256=live_universe_checksum,
            attribution=str(getattr(historical_evidence, "attribution", "Wikipedia contributors")),
            license_url=str(
                getattr(
                    historical_evidence,
                    "license_url",
                    "https://creativecommons.org/licenses/by-sa/4.0/",
                )
            ),
            reconstruction_version="research-universe-intersection-v2",
        )
        live_authority = self._authority(
            purpose="live_decision",
            as_of=final_as_of,
            universe_checksum=live_universe_checksum,
            descriptors=descriptors,
            exclusions=tuple(sorted(set(live_exclusions))),
            universe=live_universe_evidence,
            eligible_symbols=tuple(sorted(usable)),
            reconciliation=market_result.reconciliation,
            secondary_provider=market_result.secondary_provider,
        )
        historical_authority = self._authority(
            purpose="historical_backtest",
            as_of=final_as_of,
            universe_checksum=history_checksum,
            descriptors=descriptors,
            exclusions=all_exclusions,
            universe=universe_evidence,
            eligible_symbols=tuple(sorted(usable)),
            reconciliation=market_result.reconciliation,
            secondary_provider=market_result.secondary_provider,
        )
        authorities = tuple(
            sorted((live_authority, historical_authority), key=lambda item: item.purpose)
        )
        authority_checksums = {item.purpose: item.checksum for item in authorities}

        stable_metadata = {
            "providers": {
                "bars_primary": "alpaca_sip",
                "bars_primary_adjustments": "raw+all",
                "bars_secondary": market_result.secondary_provider,
                "corporate_actions": [
                    "alpaca_corporate_actions",
                    "massive_corporate_actions",
                ],
                "fundamentals": "sec_edgar",
                "macro": rate_provider,
                "listings": "nasdaq_trader",
                "historical_universe": "wikimedia_sp500",
                "market_risk": "spy_rv20",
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
            "corporate_action_warnings": [
                {"ticker": ticker, "code": code, "message": code.replace("_", " ")}
                for ticker, code in market_result.corporate_action_warnings
            ],
            "fundamental_coverage": float(fundamentals["factor_coverage"].mean()),
            "macro_latest_date": max(rates["session"]),
            "research_universe_identity": research_identity,
            "historical_universe_version": history_version,
            "historical_universe_checksum": history_checksum,
            "historical_universe_state": "available",
            "historical_coverage": {
                "expected_pairs": history_coverage.expected_pairs,
                "available_pairs": history_coverage.available_pairs,
                "ratio": history_coverage.ratio,
                "exited_tickers": list(history_coverage.exited_tickers),
            },
            "reconciliation": {
                "coverage_ratio": market_result.reconciliation.coverage_ratio,
                "maximum_price_mismatch_ratio": max(
                    (
                        value
                        for value in (
                            market_result.reconciliation.price_mismatch_ratio_by_symbol.values()
                        )
                        if value is not None
                    ),
                    default=0.0,
                ),
                "maximum_volume_mismatch_ratio": max(
                    (
                        value
                        for value in (
                            market_result.reconciliation.volume_mismatch_ratio_by_symbol.values()
                        )
                        if value is not None
                    ),
                    default=0.0,
                ),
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
            "sec_evidence_gaps": [
                {
                    "cik": gap.cik,
                    "code": "sec_historical_company_facts_not_found",
                    "received_at": gap.received_at.isoformat(),
                    "status_code": gap.status_code,
                    "tickers": list(gap.tickers),
                }
                for gap in sec_bundle.gaps
            ],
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
            "provider_version": "northstar-authority-v2",
            "dataset_checksum": checksum,
        }
        staged = self.store.stage(snapshot_id, DataMode.LIVE, frames, metadata)
        if progress is not None:
            progress("snapshot_staged")
        snapshot = SnapshotRef(snapshot_id, DataMode.LIVE, latest_session, state)
        return SnapshotCandidate(snapshot, staged, checksum, authorities)


__all__ = ["DailySnapshotCoordinator", "SnapshotCandidate"]
