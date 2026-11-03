from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import func, select

from tests.authority_fixtures import (
    FakeAuthoritativeMarketData,
    FakeHistoricalUniverse,
    FakeSecEvidenceProvider,
    make_authoritative_coordinator,
)
from us_stock_quant.application.container import Container
from us_stock_quant.application.data_coordinator import _attach_point_in_time_sectors
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode, DataState
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import DataSnapshotORM
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.research_universe_provider import (
    ResearchUniverseProvider,
)
from us_stock_quant.infrastructure.sec_provider import SecEvidenceGap
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.wikimedia_sp500_provider import WikimediaMemberExposure


class _HistoricalCikAwareSecProvider(FakeSecEvidenceProvider):
    def fundamentals_with_evidence(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: dict[str, float],
        *,
        cik_by_ticker: Mapping[str, int] | None = None,
        historical_ciks_by_ticker: Mapping[str, tuple[int, ...]] | None = None,
    ):  # type: ignore[no-untyped-def]
        return super().fundamentals_with_evidence(
            tickers,
            decision_time,
            latest_prices,
            cik_by_ticker=dict(cik_by_ticker or {}),
            historical_ciks_by_ticker=dict(historical_ciks_by_ticker or {}),
        )


def _coordinator(
    tmp_path: Path,
    *,
    market_data: FakeAuthoritativeMarketData | None = None,
    sec_provider: FakeSecEvidenceProvider | None = None,
    historical_universe: FakeHistoricalUniverse | None = None,
):  # type: ignore[no-untyped-def]
    project_root = Path(__file__).parents[3]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    return make_authoritative_coordinator(
        database,
        SnapshotStore(tmp_path / "snapshots"),
        tmp_path,
        project_root,
        market_data=market_data,
        sec_provider=sec_provider or _HistoricalCikAwareSecProvider(),
        historical_universe=historical_universe,
    )


def test_corporate_action_authority_keeps_each_provider_receipt_time(tmp_path: Path) -> None:
    class DifferentReceiptTimes(FakeAuthoritativeMarketData):
        def build(self, **kwargs):  # type: ignore[no-untyped-def]
            result = super().build(**kwargs)
            values = {field.name: getattr(result, field.name) for field in fields(result)}
            values["corporate_action_received_times"] = (
                ("alpaca_corporate_actions", result.evidence_as_of - timedelta(hours=2)),
                ("massive_corporate_actions", result.evidence_as_of - timedelta(hours=1)),
            )
            return SimpleNamespace(**values)

    coordinator = _coordinator(tmp_path, market_data=DifferentReceiptTimes())
    candidate = coordinator.stage(years=2)
    for authority in candidate.authorities:
        receipts = {receipt.provider: receipt for receipt in authority.receipts}
        for provider, hours in (("alpaca_corporate_actions", 2), ("massive_corporate_actions", 1)):
            expected = coordinator.clock() - timedelta(hours=hours)
            assert receipts[provider].received_at == expected
            assert receipts[provider].available_at == expected


def test_sector_coverage_only_counts_sessions_when_ticker_is_an_index_member() -> None:
    bars = pd.DataFrame(
        [
            {"session": date(2026, 1, 2), "ticker": "OLD"},
            {"session": date(2026, 1, 5), "ticker": "OLD"},
            {"session": date(2026, 1, 2), "ticker": "NEW"},
            {"session": date(2026, 1, 5), "ticker": "NEW"},
        ]
    )
    exposures = pd.DataFrame(
        [
            {
                "effective_date": date(2026, 1, 2),
                "ticker": "OLD",
                "sector": "Old",
                "cik": 111,
            },
            {
                "effective_date": date(2026, 1, 5),
                "ticker": "NEW",
                "sector": "New",
                "cik": 222,
            },
        ]
    )

    attached = _attach_point_in_time_sectors(
        bars,
        exposures,
        membership_by_session={
            date(2026, 1, 2): frozenset({"OLD"}),
            date(2026, 1, 5): frozenset({"NEW"}),
        },
    )

    assert (
        attached.loc[
            attached["ticker"].eq("NEW") & attached["session"].eq(date(2026, 1, 2)),
            "sector",
        ]
        .isna()
        .all()
    )
    assert (
        attached.loc[
            attached["ticker"].eq("NEW") & attached["session"].eq(date(2026, 1, 5)),
            "sector",
        ]
        .eq("New")
        .all()
    )


def test_sector_coverage_still_fails_closed_for_missing_member_evidence() -> None:
    bars = pd.DataFrame(
        [
            {"session": date(2026, 1, 2), "ticker": "OLD"},
            {"session": date(2026, 1, 5), "ticker": "NEW"},
        ]
    )
    exposures = pd.DataFrame(
        [
            {"effective_date": date(2026, 1, 2), "ticker": "OLD", "sector": "Old"},
        ]
    )

    with pytest.raises(ProviderError, match="below 95%"):
        _attach_point_in_time_sectors(
            bars,
            exposures,
            membership_by_session={
                date(2026, 1, 2): frozenset({"OLD"}),
                date(2026, 1, 5): frozenset({"NEW"}),
            },
        )


def test_point_in_time_exposure_attaches_cik_without_leaking_previous_identity() -> None:
    initial_sessions = tuple(item.date() for item in pd.bdate_range("2025-12-01", periods=20))
    missing_identity_session = date(2026, 1, 5)
    replacement_identity_session = date(2026, 1, 6)
    bars = pd.DataFrame(
        [
            *({"session": session, "ticker": "SAME"} for session in initial_sessions),
            {"session": missing_identity_session, "ticker": "SAME"},
            {"session": replacement_identity_session, "ticker": "SAME"},
        ]
    )
    exposures = pd.DataFrame(
        [
            {
                "effective_date": initial_sessions[0],
                "ticker": "SAME",
                "sector": "Industrials",
                "cik": 111,
            },
            {
                "effective_date": missing_identity_session,
                "ticker": "SAME",
                "sector": "Industrials",
                "cik": None,
            },
            {
                "effective_date": replacement_identity_session,
                "ticker": "SAME",
                "sector": "Industrials",
                "cik": 222,
            },
        ]
    )

    attached = _attach_point_in_time_sectors(
        bars,
        exposures,
        membership_by_session={
            session: frozenset({"SAME"})
            for session in (
                *initial_sessions,
                missing_identity_session,
                replacement_identity_session,
            )
        },
    )

    assert attached.loc[attached["session"].eq(initial_sessions[0]), "cik"].eq(111).all()
    assert attached.loc[attached["session"].eq(missing_identity_session), "cik"].isna().all()
    assert attached.loc[attached["session"].eq(replacement_identity_session), "cik"].eq(222).all()


def test_point_in_time_identity_does_not_cross_a_membership_gap_before_next_anchor() -> None:
    old_interval = tuple(item.date() for item in pd.bdate_range("2026-01-02", "2026-01-30"))
    gap_session = date(2026, 2, 2)
    reentry_session = date(2026, 2, 3)
    next_month_end_anchor = date(2026, 2, 27)
    bars = pd.DataFrame(
        [
            *({"session": session, "ticker": "SAME"} for session in old_interval),
            {"session": gap_session, "ticker": "OTHER"},
            {"session": reentry_session, "ticker": "SAME"},
            {"session": next_month_end_anchor, "ticker": "SAME"},
        ]
    )
    # This is the real provider shape: a ticker absent from the intervening
    # month-end anchor has no flattened row recording the membership gap.
    exposures = pd.DataFrame(
        [
            {
                "effective_date": old_interval[0],
                "ticker": "SAME",
                "sector": "Industrials",
                "cik": 111,
            },
            {
                "effective_date": next_month_end_anchor,
                "ticker": "SAME",
                "sector": "Industrials",
                "cik": 222,
            },
            {
                "effective_date": gap_session,
                "ticker": "OTHER",
                "sector": "Industrials",
                "cik": 333,
            },
        ]
    )
    membership_by_session = {
        **{session: frozenset({"SAME"}) for session in old_interval},
        gap_session: frozenset({"OTHER"}),
        reentry_session: frozenset({"SAME"}),
        next_month_end_anchor: frozenset({"SAME"}),
    }

    attached = _attach_point_in_time_sectors(
        bars,
        exposures,
        membership_by_session=membership_by_session,
    )

    assert attached.loc[attached["session"].eq(reentry_session), "cik"].isna().all()
    assert attached.loc[attached["session"].eq(next_month_end_anchor), "cik"].eq(222).all()


def test_point_in_time_identity_requires_independent_member_grid_cik_coverage() -> None:
    sessions = tuple(item.date() for item in pd.bdate_range("2026-01-02", periods=20))
    bars = pd.DataFrame([{"session": session, "ticker": "NO-CIK"} for session in sessions])
    exposures = pd.DataFrame(
        [
            {
                "effective_date": sessions[0],
                "ticker": "NO-CIK",
                "sector": "Industrials",
                "cik": None,
            }
        ]
    )

    with pytest.raises(ProviderError, match="CIK coverage is below 95%"):
        _attach_point_in_time_sectors(
            bars,
            exposures,
            membership_by_session={session: frozenset({"NO-CIK"}) for session in sessions},
        )


def test_point_in_time_exposure_coverage_uses_the_full_membership_grid() -> None:
    sessions = tuple(item.date() for item in pd.bdate_range("2026-01-02", periods=20))
    bars = pd.DataFrame(
        [{"session": session, "ticker": "MISSING-BARS"} for session in sessions[:18]]
    )
    exposures = pd.DataFrame(
        [
            {
                "effective_date": sessions[0],
                "ticker": "MISSING-BARS",
                "sector": "Industrials",
                "cik": 111,
            }
        ]
    )

    with pytest.raises(ProviderError, match="coverage is below 95%"):
        _attach_point_in_time_sectors(
            bars,
            exposures,
            membership_by_session={session: frozenset({"MISSING-BARS"}) for session in sessions},
        )


def test_coordinator_sends_current_and_all_historical_ciks_for_reused_ticker(
    tmp_path: Path,
) -> None:
    class MultiCikHistoricalUniverse(FakeHistoricalUniverse):
        def historical(self, start: date, end: date, as_of: datetime):  # type: ignore[no-untyped-def]
            evidence = super().historical(start, end, as_of)
            changed_at = min(end, start + timedelta(days=365))
            initial = dict(evidence.exposures[start])
            changed = dict(initial)
            old = initial["AAPL"]
            changed["AAPL"] = WikimediaMemberExposure(sector=old.sector, cik=9_999_999)
            members = evidence.membership[start]
            return replace(
                evidence,
                membership={start: members, changed_at: members},
                anchor_checksums={
                    start: canonical_checksum(sorted(members)),
                    changed_at: canonical_checksum(sorted(members)),
                },
                exposures={start: initial, changed_at: changed},
            )

    project_root = Path(__file__).parents[3]
    reference = ResearchUniverseProvider(
        project_root / "data" / "reference" / "research-universe.json"
    )
    sec = _HistoricalCikAwareSecProvider()
    coordinator = _coordinator(
        tmp_path,
        sec_provider=sec,
        historical_universe=MultiCikHistoricalUniverse(reference.symbols()),
    )

    coordinator.stage(years=2)

    assert sec.last_cik_by_ticker["AAPL"] == 9_999_999
    assert sec.last_historical_ciks_by_ticker["AAPL"] == (1_000_000, 9_999_999)


def test_coordinator_does_not_pin_a_stale_cik_after_current_interval_reentry(
    tmp_path: Path,
) -> None:
    class ReenteredHistoricalUniverse(FakeHistoricalUniverse):
        def historical(self, start: date, end: date, as_of: datetime):  # type: ignore[no-untyped-def]
            evidence = super().historical(start, end, as_of)
            members = evidence.membership[start]
            exit_session = end - timedelta(days=1)
            return replace(
                evidence,
                membership={
                    start: members,
                    exit_session: frozenset(set(members) - {"AAPL"}),
                    end: members,
                },
            )

    project_root = Path(__file__).parents[3]
    reference = ResearchUniverseProvider(
        project_root / "data" / "reference" / "research-universe.json"
    )
    sec = _HistoricalCikAwareSecProvider()
    coordinator = _coordinator(
        tmp_path,
        sec_provider=sec,
        historical_universe=ReenteredHistoricalUniverse(reference.symbols()),
    )

    coordinator.stage(years=2)

    assert "AAPL" not in sec.last_cik_by_ticker
    assert sec.last_historical_ciks_by_ticker["AAPL"] == (1_000_000,)


def test_coordinator_does_not_pin_prior_interval_cik_when_current_bars_are_missing(
    tmp_path: Path,
) -> None:
    class ReenteredHistoricalUniverse(FakeHistoricalUniverse):
        def historical(self, start: date, end: date, as_of: datetime):  # type: ignore[no-untyped-def]
            evidence = super().historical(start, end, as_of)
            members = evidence.membership[start]
            return replace(
                evidence,
                membership={
                    start: members,
                    end - timedelta(days=1): frozenset(set(members) - {"AAPL"}),
                    end: members,
                },
            )

    class MissingCurrentIntervalBars(FakeAuthoritativeMarketData):
        def build(self, **kwargs):  # type: ignore[no-untyped-def]
            result = super().build(**kwargs)
            cutoff = kwargs["end"] - timedelta(days=1)
            bars = result.bars.loc[
                ~(
                    result.bars["ticker"].eq("AAPL")
                    & pd.to_datetime(result.bars["session"]).dt.date.ge(cutoff)
                )
            ].copy()
            return replace(result, bars=bars)

    project_root = Path(__file__).parents[3]
    reference = ResearchUniverseProvider(
        project_root / "data" / "reference" / "research-universe.json"
    )
    sec = _HistoricalCikAwareSecProvider()
    coordinator = _coordinator(
        tmp_path,
        market_data=MissingCurrentIntervalBars(),
        sec_provider=sec,
        historical_universe=ReenteredHistoricalUniverse(reference.symbols()),
    )

    coordinator.stage(years=2)

    assert "AAPL" not in sec.last_cik_by_ticker


def test_coordinator_builds_auditable_authoritative_snapshot(tmp_path: Path) -> None:
    sec = _HistoricalCikAwareSecProvider()
    coordinator = _coordinator(tmp_path, sec_provider=sec)

    candidate = coordinator.stage(years=2)
    assert coordinator.store.active_manifest(DataMode.LIVE) is None
    with coordinator.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(DataSnapshotORM)) == 0
    manifest = coordinator.store.materialize(candidate.staged)

    assert candidate.snapshot.state is DataState.FRESH
    assert manifest["metadata"]["provider"] == "licensed-multi-source"
    assert manifest["metadata"]["providers"] == {
        "bars_primary": "alpaca_sip",
        "bars_primary_adjustments": "raw+all",
        "bars_secondary": "massive_bars",
        "corporate_actions": [
            "alpaca_corporate_actions",
            "massive_corporate_actions",
        ],
        "fundamentals": "sec_edgar",
        "macro": "us_treasury",
        "listings": "nasdaq_trader",
        "historical_universe": "wikimedia_sp500",
        "market_risk": "spy_rv20",
    }
    authorities = {item.purpose: item for item in candidate.authorities}
    assert set(authorities) == {"historical_backtest", "live_decision"}
    assert manifest["metadata"]["authority_manifest_checksums"] == {
        purpose: authority.checksum for purpose, authority in authorities.items()
    }
    exposures = coordinator.store.read_frame(manifest, "universe_exposures")
    bars = coordinator.store.read_frame(manifest, "bars")
    assert exposures.columns.tolist() == [
        "effective_date",
        "ticker",
        "sector",
        "cik",
        "source",
        "version",
        "checksum",
    ]
    assert exposures["sector"].str.strip().ne("").all()
    exact_sessions = set(
        TradingCalendar().sessions_in_range(
            pd.to_datetime(bars["session"]).min().date(),
            pd.to_datetime(bars["session"]).max().date(),
        )
    )
    member_grid = bars["ticker"].isin(exposures["ticker"]) & bars["session"].isin(exact_sessions)
    assert bars.loc[member_grid, "sector"].notna().all()
    assert bars.loc[member_grid, "cik"].notna().all()
    assert set(sec.last_cik_by_ticker) == set(exposures["ticker"])
    assert {source.grant.provider for source in authorities["live_decision"].sources} == {
        "alpaca_corporate_actions",
        "alpaca_sip",
        "massive_corporate_actions",
        "massive_bars",
        "nasdaq_trader",
        "sec_edgar",
        "wikimedia_sp500",
        "us_treasury",
    }
    assert {item.schema_version for item in candidate.authorities} == {2}
    live_receipts = {
        (item.provider, item.dataset): item for item in authorities["live_decision"].receipts
    }
    assert live_receipts[("alpaca_sip", "us_equity_daily_bars")].raw_sha256 == (
        canonical_checksum(
            {
                "raw": canonical_checksum({"raw": "alpaca_sip"}),
                "all_adjusted": canonical_checksum({"raw": "alpaca_sip", "adjustment": "all"}),
            }
        )
    )
    assert live_receipts[("massive_bars", "us_equity_daily_bars")].raw_sha256 == (
        canonical_checksum({"raw": "massive_bars"})
    )
    assert "demo" not in str(candidate.authorities).lower()
    assert "yahoo" not in str(candidate.authorities).lower()

    bars = coordinator.store.read_frame(manifest, "bars")
    facts = coordinator.store.read_frame(manifest, "sec_facts")
    factor_facts = coordinator.store.read_frame(manifest, "sec_factor_facts")
    listings = coordinator.store.read_frame(manifest, "listings")
    rates = coordinator.store.read_frame(manifest, "rates")
    assert {"receipt_id", "row_checksum", "action_checksum"} <= set(bars)
    assert {"ticker", "active"} <= set(listings)
    assert set(rates["series"]) == {"3M", "TNX"}
    assert facts.columns.tolist() == [
        "ticker",
        "tag",
        "value",
        "unit",
        "period_start",
        "period_end",
        "fiscal_year",
        "fiscal_period",
        "form",
        "filing_date",
        "accepted_at",
        "available_at",
        "accession",
    ]
    assert factor_facts.columns.tolist() == facts.columns.tolist()
    assert set(factor_facts["tag"]) <= set(facts["tag"])
    assert not factor_facts.empty
    assert sec.calls == 1


def test_v2_coordinator_uses_exactly_the_allowed_formal_sources(tmp_path: Path) -> None:
    coordinator = _coordinator(tmp_path)

    candidate = coordinator.stage(years=2)
    providers = {source.grant.provider for source in candidate.authorities[0].sources}

    assert providers == {
        "alpaca_sip",
        "massive_bars",
        "alpaca_corporate_actions",
        "massive_corporate_actions",
        "nasdaq_trader",
        "sec_edgar",
        "wikimedia_sp500",
        "us_treasury",
    }
    assert (
        not {
            "cboe_indices",
            "federal_reserve_fred",
            "sp500_reference",
            "yahoo",
        }
        & providers
    )


def test_secondary_evidence_gap_is_reported_without_discarding_primary_bars(
    tmp_path: Path,
) -> None:
    coordinator = _coordinator(
        tmp_path,
        market_data=FakeAuthoritativeMarketData(excluded_tickers=("AAPL",)),
    )

    candidate = coordinator.stage(years=2)
    manifest = coordinator.store.materialize(candidate.staged)
    bars = coordinator.store.read_frame(manifest, "bars")

    assert candidate.snapshot.state is DataState.FRESH
    assert "AAPL" in set(bars["ticker"])
    assert not manifest["metadata"]["exclusions"]
    assert manifest["metadata"]["reconciliation"]["coverage_ratio"] < 1.0


def test_missing_historical_sec_page_is_audited_without_blocking_live_authority(
    tmp_path: Path,
) -> None:
    gap = SecEvidenceGap.create(1_132_979, ("AAPL",), 404, datetime(2026, 8, 27, 12, tzinfo=UTC))
    coordinator = _coordinator(
        tmp_path,
        sec_provider=_HistoricalCikAwareSecProvider(gaps=(gap,)),
    )

    candidate = coordinator.stage(years=2)
    manifest = coordinator.store.materialize(candidate.staged)
    authorities = {authority.purpose: authority for authority in candidate.authorities}

    assert candidate.snapshot.state is DataState.PARTIAL
    assert manifest["metadata"]["sec_evidence_gaps"] == [
        {
            "cik": 1_132_979,
            "code": "sec_historical_company_facts_not_found",
            "received_at": "2026-08-27T12:00:00+00:00",
            "status_code": 404,
            "tickers": ["AAPL"],
        }
    ]
    assert ("AAPL", "sec_historical_company_facts_not_found") in set(
        authorities["historical_backtest"].exclusions
    )
    assert ("AAPL", "sec_historical_company_facts_not_found") not in set(
        authorities["live_decision"].exclusions
    )


def test_missing_formal_market_provider_fails_before_staging(tmp_path: Path) -> None:
    coordinator = _coordinator(tmp_path)

    class UnavailableMarketData:
        def build(self, **_kwargs: object) -> None:
            raise ProviderError(
                "Formal market data is not configured",
                category="configuration",
                retryable=False,
            )

        def build_index(self, **_kwargs: object) -> None:
            raise AssertionError("index must not be requested after the primary failure")

    coordinator.market_data = UnavailableMarketData()

    with pytest.raises(ProviderError, match="not configured"):
        coordinator.stage(years=2)

    assert not (tmp_path / "snapshots" / "live").exists()


def test_identical_authoritative_sources_reuse_snapshot_id(tmp_path: Path) -> None:
    coordinator = _coordinator(tmp_path)

    first = coordinator.stage(years=2)
    coordinator.store.materialize(first.staged)
    second = coordinator.stage(years=2)
    coordinator.store.materialize(second.staged)

    assert second.snapshot.id == first.snapshot.id
    assert second.checksum == first.checksum
    assert second.authorities == first.authorities


def test_coordinator_snapshots_pinned_historical_membership(tmp_path: Path) -> None:
    coordinator = _coordinator(tmp_path)

    candidate = coordinator.stage(years=2)
    manifest = coordinator.store.materialize(candidate.staged)
    history = coordinator.store.read_frame(manifest, "universe_history")

    assert not history.empty
    assert history["source"].eq("wikimedia_sp500").all()
    assert manifest["metadata"]["historical_universe_version"] == "123456"
    assert manifest["metadata"]["historical_universe_checksum"] == "c" * 64
    assert manifest["metadata"]["historical_universe_state"] == "available"
    assert manifest["metadata"]["historical_coverage"]["ratio"] == 1.0
    assert manifest["metadata"]["reconciliation"]["maximum_difference"] == 0.0


def test_historical_membership_failure_fails_closed_without_snapshot(tmp_path: Path) -> None:
    project_root = Path(__file__).parents[3]
    reference = ResearchUniverseProvider(
        project_root / "data" / "reference" / "research-universe.json"
    )
    coordinator = _coordinator(
        tmp_path,
        historical_universe=FakeHistoricalUniverse(reference.symbols(), fail=True),
    )

    with pytest.raises(RuntimeError, match="historical membership unavailable"):
        coordinator.stage(years=2)

    assert not (tmp_path / "snapshots" / "live").exists()


def test_future_sec_fact_is_rejected_before_snapshot_staging(tmp_path: Path) -> None:
    coordinator = _coordinator(
        tmp_path,
        sec_provider=_HistoricalCikAwareSecProvider(future_fact=True),
    )

    with pytest.raises(ValueError, match="exceeds the snapshot decision time"):
        coordinator.stage(years=2)

    assert not (tmp_path / "snapshots" / "live").exists()


def test_container_live_coordinator_uses_only_formal_reference_dependencies(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).parents[3]
    container = Container.for_demo(tmp_path, project_root=project_root)
    try:
        coordinator = container.live_publication.coordinator
        provider = coordinator.research_universe

        assert isinstance(provider, ResearchUniverseProvider)
        assert provider.seed_path == (
            project_root / "data" / "reference" / "research-universe.json"
        )
        assert not hasattr(coordinator, "seed_provider")
        assert not hasattr(coordinator, "bars_provider")
        assert not hasattr(coordinator, "close_validator")
        assert coordinator.sec_provider is not None
    finally:
        container.close()
