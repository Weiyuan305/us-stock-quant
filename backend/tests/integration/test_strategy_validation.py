from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
from sqlalchemy import func, inspect, select

from us_stock_quant.api.routes import ROUTERS
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.orm import BacktestORM, SignalOutcomeORM
from us_stock_quant.infrastructure.repositories import UnitOfWork
from us_stock_quant.infrastructure.settings import ProviderSettings


def _offline_settings() -> ProviderSettings:
    return ProviderSettings(
        alpaca_api_key=None,
        alpaca_secret_key=None,
        twelve_data_api_key=None,
        sec_user_agent=None,
        finnhub_api_key=None,
        marketaux_api_token=None,
        alpha_vantage_api_key=None,
        news_ai_base_url=None,
        news_ai_api_key=None,
        news_ai_model=None,
        news_background_enabled=False,
    )


def _seed_fixture_live_snapshot(container: Container, project_root: Path) -> str:
    provider = DemoProvider(project_root / "data" / "demo" / "universe.json")
    payload = provider.seed_payload
    dataset = provider.generate(
        start=date.fromisoformat(payload["start_date"]),
        cutoff=date.fromisoformat(payload["cutoff_date"]),
    )
    frames = dataset.frames()
    history_checksum = canonical_checksum(
        {"source": "pinned-offline-acceptance", "version": "acceptance-v1"}
    )
    history = frames["universe_history"].assign(
        source="pinned-offline-acceptance",
        version="acceptance-v1",
        checksum=history_checksum,
    )
    frames["universe_history"] = pd.concat(
        [
            history,
            pd.DataFrame(
                [
                    {
                        "effective_date": date.fromisoformat(payload["start_date"]),
                        "ticker": "DELISTED1",
                        "source": "pinned-offline-acceptance",
                        "version": "acceptance-v1",
                        "checksum": history_checksum,
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    snapshot_id = "live-strategy-acceptance"
    dataset_checksum = canonical_checksum(
        {"snapshot_id": snapshot_id, "missing_price_ticker": "DELISTED1"}
    )
    staged = container.data.store.stage(
        snapshot_id,
        DataMode.LIVE,
        frames,
        {
            **dataset.metadata,
            "provider": "pinned-offline-acceptance",
            "provider_version": "acceptance-v1",
            "dataset_checksum": dataset_checksum,
            "latest_session": dataset.latest_session,
            "exclusions": dataset.exclusions,
            "historical_universe_state": "available",
            "historical_universe_version": "acceptance-v1",
            "historical_universe_checksum": history_checksum,
        },
    )
    manifest = container.data.store.promote(staged)
    snapshot = SnapshotRef(
        snapshot_id,
        DataMode.LIVE,
        dataset.latest_session,
        DataState.PARTIAL,
    )
    with UnitOfWork(container.database) as unit:
        unit.snapshots.add(snapshot, manifest, dataset_checksum, active=True)
        unit.commit()
    return snapshot_id


def test_live_strategy_stays_research_only_when_delisted_price_coverage_is_incomplete(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).resolve().parents[3]
    container = Container.for_demo(
        tmp_path,
        project_root=project_root,
        inline_runs=True,
        provider_settings=_offline_settings(),
    )
    try:
        demo_snapshot = container.data.ensure_demo()
        live_snapshot_id = _seed_fixture_live_snapshot(container, project_root)

        backtest_id = container.backtests.create(DataMode.LIVE)
        evidence = container.research.strategy_evidence(DataMode.LIVE)
        checks = {item["code"]: item for item in evidence["checks"]}

        assert evidence["backtest_id"] == backtest_id
        assert evidence["snapshot_id"] == live_snapshot_id
        assert evidence["snapshot_id"] != demo_snapshot.id
        assert evidence["mode"] == "live"
        assert evidence["status"] == "research_only"
        assert checks["universe_coverage"]["state"] == "limited"
        assert checks["signal_outcomes"]["state"] == "limited"
        assert "缺少价格历史" in checks["universe_coverage"]["message"]
        with container.database.session_factory() as session:
            stored_backtest = session.get(BacktestORM, backtest_id)
            assert stored_backtest is not None
            assert stored_backtest.strategy_version_id == "strategy-price-baseline-v2"

        # The fixture ends on a normal trading day, so the observation workflow
        # must not invent a month-end signal or any future 1/5/20-session return.
        assert container.signal_observations.generate(DataMode.LIVE) is None
        assert container.signal_observations.settle_due(DataMode.LIVE) == 0
        assert container.research.signals(DataMode.LIVE) == []
        with container.database.session_factory() as session:
            assert session.scalar(select(func.count()).select_from(SignalOutcomeORM)) == 0

        table_names = set(inspect(container.database.engine).get_table_names())
        route_paths = {route.path for router in ROUTERS for route in router.routes}
        assert "orders" not in table_names
        assert not hasattr(container, "orders")
        assert not any("order" in path.lower() for path in route_paths)
    finally:
        container.close()
