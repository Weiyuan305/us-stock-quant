# ruff: noqa: E402
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.application.test_live_refresh import _install_live_coordinator  # noqa: E402
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.orm import (
    DataAuthorityManifestORM,
    DataSnapshotORM,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError


def test_live_publication_binds_authority_in_the_same_transaction(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        snapshot = container.live_publication.run(years=2)
        authorities = {
            item.purpose: item for item in container.data_authorities.for_snapshot(snapshot.id)
        }
        manifest = container.data.manifest_for_snapshot(snapshot.id, DataMode.LIVE)

        assert manifest["metadata"]["authority_manifest_checksums"] == {
            purpose: authority.checksum for purpose, authority in authorities.items()
        }
        assert set(authorities) == {"historical_backtest", "live_decision"}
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
        assert {item.schema_version for item in authorities.values()} == {2}
        assert "yahoo" not in str(authorities).lower()
        assert "demo" not in str(authorities).lower()

        status = container.data_authorities.active_status()
        assert status["snapshot_id"] == snapshot.id
        assert status["formal_data_available"] == {
            "live_decision": True,
            "historical_backtest": True,
        }
        assert (
            status["authority_manifest_checksums"]
            == manifest["metadata"]["authority_manifest_checksums"]
        )
    finally:
        container.close()


def test_failed_candidate_does_not_replace_last_qualified_snapshot(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        previous = container.live_publication.run(years=2)

        class FailedMarket:
            def build(self, **_kwargs: object) -> None:
                raise ProviderError(
                    "secondary evidence mismatch",
                    category="evidence_mismatch",
                    retryable=False,
                    provider="massive_bars",
                    dataset="us_equity_daily_bars",
                )

        container.live_publication.coordinator.market_data = FailedMarket()
        with pytest.raises(ProviderError, match="mismatch"):
            container.live_publication.run(years=2)

        assert container.data.active_snapshot(DataMode.LIVE).id == previous.id
    finally:
        container.close()


def test_authority_failure_publishes_neither_snapshot_nor_manifest(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    container.live_publication.fail_at = "authority_manifest"
    try:
        with pytest.raises(RuntimeError, match="authority_manifest"):
            container.live_publication.run(years=2)

        with container.database.session_factory() as session:
            assert session.scalar(select(func.count()).select_from(DataAuthorityManifestORM)) == 0
            assert session.scalar(select(func.count()).select_from(DataSnapshotORM)) == 0
    finally:
        container.close()
