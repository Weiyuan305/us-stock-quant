from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from tests.authority_fixtures import (
    FakeAuthoritativeMarketData,
    FakeHistoricalUniverse,
    FakeSecEvidenceProvider,
    make_authoritative_coordinator,
)
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode, DataState
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import DataSnapshotORM
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.research_universe_provider import (
    ResearchUniverseProvider,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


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
        sec_provider=sec_provider,
        historical_universe=historical_universe,
    )


def test_coordinator_builds_auditable_authoritative_snapshot(tmp_path: Path) -> None:
    sec = FakeSecEvidenceProvider()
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
        "bars_secondary": "twelve_data_bars",
        "corporate_actions": "alpaca_corporate_actions",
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
    assert {source.grant.provider for source in authorities["live_decision"].sources} == {
        "alpaca_corporate_actions",
        "alpaca_sip",
        "twelve_data_bars",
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
        canonical_checksum({"raw": "alpaca_sip"})
    )
    assert live_receipts[("twelve_data_bars", "us_equity_daily_bars")].raw_sha256 == (
        canonical_checksum({"raw": "twelve_data_bars"})
    )
    assert "demo" not in str(candidate.authorities).lower()
    assert "yahoo" not in str(candidate.authorities).lower()

    bars = coordinator.store.read_frame(manifest, "bars")
    facts = coordinator.store.read_frame(manifest, "sec_facts")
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
    assert sec.calls == 1


def test_v2_coordinator_uses_exactly_the_allowed_formal_sources(tmp_path: Path) -> None:
    coordinator = _coordinator(tmp_path)

    candidate = coordinator.stage(years=2)
    providers = {source.grant.provider for source in candidate.authorities[0].sources}

    assert providers == {
        "alpaca_sip",
        "twelve_data_bars",
        "alpaca_corporate_actions",
        "nasdaq_trader",
        "sec_edgar",
        "wikimedia_sp500",
        "us_treasury",
    }
    assert (
        not {
            "massive_bars",
            "massive_corporate_actions",
            "cboe_indices",
            "federal_reserve_fred",
            "sp500_reference",
            "yahoo",
        }
        & providers
    )


def test_secondary_evidence_gap_excludes_only_the_affected_symbol(tmp_path: Path) -> None:
    coordinator = _coordinator(
        tmp_path,
        market_data=FakeAuthoritativeMarketData(excluded_tickers=("AAPL",)),
    )

    candidate = coordinator.stage(years=2)
    manifest = coordinator.store.materialize(candidate.staged)
    bars = coordinator.store.read_frame(manifest, "bars")

    assert candidate.snapshot.state is DataState.PARTIAL
    assert "AAPL" not in set(bars["ticker"])
    assert {(item["ticker"], item["code"]) for item in manifest["metadata"]["exclusions"]} >= {
        ("AAPL", "secondary_market_data_missing")
    }
    assert any(
        item == ("AAPL", "secondary_market_data_missing")
        for authority in candidate.authorities
        for item in authority.exclusions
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
        sec_provider=FakeSecEvidenceProvider(future_fact=True),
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
