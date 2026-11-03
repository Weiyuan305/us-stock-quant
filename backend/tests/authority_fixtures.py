from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd

from us_stock_quant.application.authoritative_market_data import (
    MarketDatasetResult,
)
from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.data_bootstrap_repositories import DataBootstrapRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import DataLicenseAttestationORM
from us_stock_quant.infrastructure.research_universe_provider import ResearchUniverseProvider
from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore
from us_stock_quant.infrastructure.sec_provider import (
    SecEvidenceBundle,
    SecEvidenceGap,
    SecEvidencePage,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.treasury_provider import TreasuryRateCapture
from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    WikimediaMemberExposure,
    WikimediaMembershipEvidence,
    WikimediaRevision,
)

TEST_NOW = datetime(2026, 8, 27, 12, tzinfo=UTC)

AUTHORITATIVE_DATASETS = (
    ("alpaca_sip", "us_equity_daily_bars"),
    ("massive_bars", "us_equity_daily_bars"),
    ("alpaca_corporate_actions", "us_equity_corporate_actions"),
    ("massive_corporate_actions", "us_equity_corporate_actions"),
    ("nasdaq_trader", "us_equity_listings"),
    ("sec_edgar", "company_facts"),
    ("wikimedia_sp500", "historical_membership"),
    ("us_treasury", "daily_rates"),
)


def seed_data_authorities(
    database: Database, *, now: datetime = TEST_NOW
) -> DataUsageAuthorityService:
    providers = sorted({provider for provider, _dataset in AUTHORITATIVE_DATASETS})
    license_ids = {
        provider: canonical_checksum({"fixture_license": provider}) for provider in providers
    }
    with database.session_factory.begin() as session:
        for provider in providers:
            license_id = license_ids[provider]
            if session.get(DataLicenseAttestationORM, license_id) is None:
                session.add(
                    DataLicenseAttestationORM(
                        id=license_id,
                        provider=provider,
                        usage_scope="private_research",
                        terms_url=f"https://licenses.example/{provider}",
                        document_checksum=canonical_checksum({"fixture_terms": provider}),
                        private_research_permitted=True,
                        source="user_attested",
                        checksum=license_id,
                        expires_at=now + timedelta(days=365),
                        created_at=now - timedelta(days=1),
                    )
                )
    service = DataUsageAuthorityService(database, clock=lambda: now)
    for provider, dataset in AUTHORITATIVE_DATASETS:
        service.register(
            provider=provider,
            dataset=dataset,
            license_attestation_id=license_ids[provider],
            permissions=(
                "derived_storage",
                "historical_backtest",
                "live_decision",
                "raw_storage",
            ),
        )
    return service


class FakeListingProvider:
    def __init__(self, symbols: tuple[dict[str, str], ...]) -> None:
        self.symbols = symbols

    def current(self) -> pd.DataFrame:
        return pd.DataFrame([{"ticker": item["ticker"], "active": True} for item in self.symbols])


class FakeHistoricalUniverse:
    def __init__(self, symbols: tuple[dict[str, str], ...], *, fail: bool = False) -> None:
        self.symbols = symbols
        self.fail = fail

    def historical(self, start: date, end: date, as_of: datetime) -> WikimediaMembershipEvidence:
        if self.fail:
            raise RuntimeError("fixture historical membership unavailable")
        members = frozenset(str(item["ticker"]) for item in self.symbols)
        return WikimediaMembershipEvidence(
            revision_id=123456,
            revision_timestamp=as_of,
            page_title="List of S&P 500 companies",
            content_sha256="d" * 64,
            normalized_members_sha256="c" * 64,
            attribution="Wikipedia contributors",
            license_url="https://creativecommons.org/licenses/by-sa/4.0/",
            license="CC-BY-SA-4.0",
            parser_version="wikimedia-sp500-v1",
            membership={start: members},
            anchor_checksums={start: canonical_checksum(sorted(members))},
            raw_content=b"fixture wikimedia membership",
            source_revisions=(
                WikimediaRevision(
                    revision_id=123456,
                    revision_timestamp=as_of,
                    page_title="List of S&P 500 companies",
                    content_sha256="d" * 64,
                ),
            ),
            exposures={
                start: {
                    str(item["ticker"]): WikimediaMemberExposure(
                        sector=str(item["sector"]),
                        cik=1_000_000 + index,
                    )
                    for index, item in enumerate(self.symbols)
                }
            },
            checksum="e" * 64,
        )


class FakeAuthoritativeMarketData:
    def __init__(self, *, excluded_tickers: tuple[str, ...] = ()) -> None:
        self.shift = 0.0
        self.excluded_tickers = excluded_tickers

    def build(
        self,
        *,
        symbols: tuple[str, ...],
        verification_symbols: tuple[str, ...],
        start: date,
        end: date,
        as_of: datetime,
        purpose: str,
        progress: Callable[[str], None] | None = None,
    ) -> MarketDatasetResult:
        assert purpose == "historical_backtest"
        sessions = tuple(item.date() for item in pd.bdate_range(start=start, end=end))
        secondary_start = max(start, end - timedelta(days=729))
        primary_receipt = canonical_checksum(
            {"provider": "alpaca_sip", "shift": self.shift, "start": start, "end": end}
        )
        primary_adjusted_receipt = canonical_checksum(
            {
                "provider": "alpaca_sip",
                "adjustment": "all",
                "shift": self.shift,
                "start": start,
                "end": end,
            }
        )
        assert set(verification_symbols).issubset(symbols)
        secondary_receipt = canonical_checksum(
            {"provider": "massive_bars", "shift": self.shift, "start": start, "end": end}
        )
        excluded = set(self.excluded_tickers)
        rows: list[dict[str, object]] = []
        primary_crosscheck: list[dict[str, object]] = []
        secondary_crosscheck: list[dict[str, object]] = []
        for offset, ticker in enumerate(symbols):
            for index, session in enumerate(sessions):
                price = 50.0 + offset * 2.0 + index * 0.05 + self.shift
                primary_crosscheck.append(
                    {
                        "ticker": ticker,
                        "session": session,
                        "close": price + 0.2,
                        "open": price,
                        "high": price + 1.0,
                        "low": price - 1.0,
                        "volume": 2_000_000,
                        "currency": "USD",
                        "adjustment": "raw",
                        "receipt_id": primary_receipt,
                    }
                )
                if (
                    ticker in verification_symbols
                    and ticker not in excluded
                    and session >= secondary_start
                ):
                    secondary_crosscheck.append(
                        {
                            "ticker": ticker,
                            "session": session,
                            "close": price + 0.2,
                            "open": price,
                            "high": price + 1.0,
                            "low": price - 1.0,
                            "volume": 2_000_000,
                            "currency": "USD",
                            "adjustment": "raw",
                            "receipt_id": secondary_receipt,
                        }
                    )
                rows.append(
                    {
                        "session": session,
                        "ticker": ticker,
                        "open": price,
                        "high": price + 1.0,
                        "low": price - 1.0,
                        "close": price + 0.2,
                        "adjustment_factor": 1.0,
                        "adjusted_open": price,
                        "adjusted_high": price + 1.0,
                        "adjusted_low": price - 1.0,
                        "adjusted_close": price + 0.2,
                        "volume": 2_000_000,
                        "trade_count": 20_000,
                        "vwap": price + 0.1,
                        "available_at": as_of,
                        "receipt_id": primary_receipt,
                        "action_checksum": canonical_checksum({"ticker": ticker, "actions": []}),
                        "row_checksum": canonical_checksum(
                            {
                                "ticker": ticker,
                                "session": session,
                                "price": price,
                                "shift": self.shift,
                            }
                        ),
                    }
                )
        if progress is not None:
            progress("alpaca_completed")
        reconciliation = MarketEvidenceReconciler().reconcile(
            pd.DataFrame(primary_crosscheck),
            pd.DataFrame(secondary_crosscheck),
        )
        if progress is not None:
            for completed in range(1, len(verification_symbols) + 1):
                progress("massive_symbol_completed", completed, len(verification_symbols))
            progress("massive_completed")
        bars = pd.DataFrame(rows)
        action_receipts = (
            (
                "alpaca_corporate_actions",
                canonical_checksum({"provider": "alpaca_corporate_actions"}),
            ),
            (
                "massive_corporate_actions",
                canonical_checksum({"provider": "massive_corporate_actions"}),
            ),
        )
        return MarketDatasetResult(
            bars=bars,
            primary_provider="alpaca_sip",
            primary_receipt_id=primary_receipt,
            primary_raw_checksum=canonical_checksum({"raw": "alpaca_sip"}),
            primary_parser_version="alpaca-sip-fixture-v1",
            primary_received_at=as_of,
            primary_content_checksum=canonical_checksum(
                {"content": "alpaca_sip", "shift": self.shift}
            ),
            primary_row_count=len(primary_crosscheck),
            primary_latest_available_at=as_of,
            primary_adjusted_receipt_id=primary_adjusted_receipt,
            primary_adjusted_raw_checksum=canonical_checksum(
                {"raw": "alpaca_sip", "adjustment": "all"}
            ),
            primary_adjusted_parser_version="alpaca-sip-fixture-v1",
            primary_adjusted_received_at=as_of,
            primary_adjusted_content_checksum=canonical_checksum(
                {"content": "alpaca_sip", "adjustment": "all", "shift": self.shift}
            ),
            primary_adjusted_row_count=len(primary_crosscheck),
            primary_adjusted_latest_available_at=as_of,
            secondary_provider="massive_bars",
            secondary_receipt_id=secondary_receipt,
            secondary_receipt_ids=(secondary_receipt,),
            secondary_raw_checksum=canonical_checksum({"raw": "massive_bars"}),
            secondary_parser_version="massive-bars-fixture-v1",
            secondary_received_at=as_of,
            secondary_content_checksum=canonical_checksum(
                {"content": "massive_bars", "shift": self.shift}
            ),
            secondary_row_count=len(secondary_crosscheck),
            secondary_latest_available_at=as_of,
            secondary_coverage_start=secondary_start,
            secondary_coverage_end=end,
            secondary_symbol_count=len(verification_symbols),
            reconciliation=reconciliation,
            corporate_action_receipt_ids=tuple(value for _provider, value in action_receipts),
            corporate_action_receipts=action_receipts,
            corporate_action_content_checksums=tuple(
                (
                    provider,
                    canonical_checksum({"content": provider}),
                )
                for provider, _receipt_id in action_receipts
            ),
            corporate_action_raw_checksums=tuple(
                (provider, canonical_checksum({"raw": provider}))
                for provider, _receipt_id in action_receipts
            ),
            corporate_action_parser_versions=tuple(
                (provider, "alpaca-corporate-actions-fixture-v1")
                for provider, _receipt_id in action_receipts
            ),
            corporate_action_row_counts=tuple(
                (provider, 0) for provider, _receipt_id in action_receipts
            ),
            corporate_action_received_at=as_of,
            corporate_action_received_times=tuple(
                (provider, as_of) for provider, _receipt_id in action_receipts
            ),
            evidence_as_of=as_of,
            exclusions=reconciliation.exclusions,
            corporate_action_warnings=(),
            checksum=canonical_checksum(
                {
                    "primary": primary_receipt,
                    "secondary": secondary_receipt,
                    "reconciliation": reconciliation.checksum,
                }
            ),
        )


class FakeSecEvidenceProvider:
    def __init__(
        self,
        *,
        future_fact: bool = False,
        gaps: tuple[SecEvidenceGap, ...] = (),
    ) -> None:
        self.calls = 0
        self.future_fact = future_fact
        self.gaps = gaps

    def fundamentals_with_evidence(
        self,
        tickers: list[str],
        decision_time: datetime,
        _latest_prices: dict[str, float],
        *,
        cik_by_ticker: Mapping[str, int] | None = None,
        historical_ciks_by_ticker: Mapping[str, tuple[int, ...]] | None = None,
    ) -> SecEvidenceBundle:
        self.calls += 1
        self.last_cik_by_ticker = dict(cik_by_ticker or {})
        self.last_historical_ciks_by_ticker = {
            ticker: tuple(ciks) for ticker, ciks in (historical_ciks_by_ticker or {}).items()
        }
        available_at = decision_time + timedelta(seconds=1) if self.future_fact else decision_time
        fundamentals = pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "observed_at": decision_time,
                    "available_at": available_at,
                    "return_on_equity": 0.24,
                    "net_margin": 0.18,
                    "free_cash_flow_margin": 0.12,
                    "debt_to_equity": 0.7,
                    "earnings_yield": 0.075,
                    "free_cash_flow_yield": 0.06,
                    "factor_coverage": 1.0,
                    "provider": "sec-edgar",
                }
                for ticker in tickers
            ]
        )
        facts = pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "tag": "NetIncomeLoss",
                    "value": 10.0,
                    "unit": "USD",
                    "period_start": date(2026, 1, 1),
                    "period_end": date(2026, 3, 31),
                    "fiscal_year": 2026,
                    "fiscal_period": "Q1",
                    "form": "10-Q",
                    "filing_date": decision_time.date(),
                    "accepted_at": decision_time,
                    "available_at": available_at,
                    "accession": f"{ticker}-2026-Q1",
                }
                for ticker in tickers
            ]
        )
        page = SecEvidencePage.create(
            "ticker_map",
            None,
            b'{"fixture":"ticker-map"}',
            decision_time,
        )
        return SecEvidenceBundle.create(
            fundamentals,
            facts,
            (page,),
            decision_time,
            gaps=self.gaps,
        )


class FakeTreasuryRateProvider:
    def capture(self, year: int) -> TreasuryRateCapture:
        frame = pd.DataFrame(
            [
                {
                    "observation_date": date(year, 1, 2),
                    "term": "3M",
                    "value": 4.1,
                    "provider": "us_treasury",
                    "fetched_at": TEST_NOW,
                },
                {
                    "observation_date": date(year, 1, 2),
                    "term": "10Y",
                    "value": 3.9,
                    "provider": "us_treasury",
                    "fetched_at": TEST_NOW,
                },
            ]
        )
        return TreasuryRateCapture(
            frame=frame,
            provider="us_treasury",
            raw_sha256=canonical_checksum({"year": year, "source": "us_treasury"}),
            source_urls=(f"https://home.treasury.gov/{year}",),
            received_at=TEST_NOW,
        )


def make_authoritative_coordinator(
    database: Database,
    store: SnapshotStore,
    runtime_path: Path,
    project_root: Path,
    *,
    market_data: FakeAuthoritativeMarketData | None = None,
    sec_provider: FakeSecEvidenceProvider | None = None,
    historical_universe: FakeHistoricalUniverse | None = None,
    clock: Callable[[], datetime] | None = None,
) -> DailySnapshotCoordinator:
    universe = ResearchUniverseProvider(
        project_root / "data" / "reference" / "research-universe.json"
    )
    symbols = universe.symbols()
    resolved_clock = clock or (lambda: TEST_NOW)
    authority = seed_data_authorities(database, now=resolved_clock())
    return DailySnapshotCoordinator(
        database,
        store,
        research_universe=universe,
        market_data=market_data or FakeAuthoritativeMarketData(),
        listing_provider=FakeListingProvider(symbols),
        sec_provider=sec_provider or FakeSecEvidenceProvider(),
        treasury_provider=FakeTreasuryRateProvider(),
        historical_universe_provider=historical_universe or FakeHistoricalUniverse(symbols),
        usage_authority=authority,
        sec_evidence_store=SecEvidenceStore(runtime_path),
        receipt_repository=DataBootstrapRepository(database),
        clock=resolved_clock,
    )
