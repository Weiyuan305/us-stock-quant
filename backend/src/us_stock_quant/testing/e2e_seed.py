from __future__ import annotations

import argparse
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

from us_stock_quant.application.container import Container
from us_stock_quant.application.news_ingestion import NewsRunCoordinator, NewsRunRequest
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderProbe,
    NewsProviderState,
    NewsRunPhase,
    NewsScope,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_news_provider import DemoNewsProvider
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    NewsProviderRegistry,
)
from us_stock_quant.infrastructure.repositories import UnitOfWork
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.testing.e2e_holding_provider import E2EHoldingDataProvider

E2E_NOW = datetime(2026, 8, 11, 16, 0, tzinfo=UTC)


class _E2ELiveNewsProvider:
    name = "yahoo"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]

    def __init__(self, fixture: Path) -> None:
        self.demo = DemoNewsProvider(fixture)

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        page = self.demo.fetch(request)
        return NewsFetchPage(
            items=tuple(
                replace(
                    item,
                    provider=self.name,
                    provider_item_id=f"e2e-{item.provider_item_id}",
                    source_name="E2E Yahoo Fixture",
                    title=item.title.removeprefix("[演示] "),
                )
                for item in page.items
            ),
            next_cursor=None,
            request_count=0,
            exhausted=True,
            covered_symbols=page.covered_symbols,
        )

    def probe(self) -> NewsProviderProbe:
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=NewsProviderState.HEALTHY,
            capabilities=self.capabilities,
        )


def seed_e2e_live(runtime: Path, project_root: Path) -> None:
    runtime = runtime.resolve()
    project_root = project_root.resolve()
    if "e2e" not in runtime.name.lower() or runtime == project_root or runtime.parent == runtime:
        raise ValueError("E2E runtime must be a dedicated e2e directory")
    shutil.rmtree(runtime, ignore_errors=True)
    runtime.mkdir(parents=True)

    database = Database.from_path(runtime / "quant.sqlite3")
    database.initialize()
    store = SnapshotStore(runtime / "snapshots")
    demo = DemoProvider(project_root / "data" / "demo" / "universe.json")
    payload = demo.seed_payload
    dataset = demo.generate(
        start=date.fromisoformat(payload["start_date"]),
        cutoff=date.fromisoformat(payload["cutoff_date"]),
    )
    dataset_checksum = dataset.checksum()
    snapshot_id = f"e2e-live-{dataset_checksum[:16]}"
    staged = store.stage(
        snapshot_id,
        DataMode.LIVE,
        dataset.frames(),
        {
            **dataset.metadata,
            "provider": "e2e-live-fixture",
            "provider_version": "e2e-v1",
            "dataset_checksum": dataset_checksum,
            "latest_session": dataset.latest_session,
            "exclusions": dataset.exclusions,
            "providers": {
                "bars": "e2e-live-fixture",
                "fundamentals": "e2e-live-fixture",
                "macro": "e2e-live-fixture",
                "universe": "e2e-live-fixture",
                "close_check": "e2e-live-fixture",
            },
            "crosscheck_status": "passed",
            "crosscheck_coverage": 1.0,
            "crosscheck_missing_symbols": [],
        },
    )
    manifest = store.materialize(staged)
    snapshot = SnapshotRef(
        snapshot_id,
        DataMode.LIVE,
        dataset.latest_session,
        DataState.FRESH,
    )
    with UnitOfWork(database) as unit:
        unit.snapshots.add(snapshot, manifest, dataset_checksum, active=True)
        unit.commit()

    settings = ProviderSettings(news_background_enabled=False)
    container = Container.for_demo(
        runtime,
        project_root=project_root,
        inline_runs=True,
        provider_settings=settings,
    )
    try:
        # The acceptance seed deliberately contains a holding outside the
        # fixed screening universe.  Inject its deterministic offline provider
        # explicitly so the seed exercises the real holding-sync persistence
        # path without depending on process-global environment state.  The
        # product callback intentionally refreshes live holding news, but this
        # offline seed supplies its own fixed news page below; disable only the
        # seed container's callback so a network-capable test runner cannot
        # contaminate the deterministic acceptance database.
        container.holding_sync.provider = E2EHoldingDataProvider(container.data)
        container.holding_sync.on_portfolio_ready = None
        container.screenings.create(DataMode.LIVE)
        portfolio = container.portfolios.import_portfolio(
            "E2E live holdings",
            [{"ticker": "INTC", "shares": 10, "cost_basis": 22}],
            mode=DataMode.LIVE,
            cash_balance_usd=1000,
        )
        if portfolio["invalid_tickers"]:
            raise RuntimeError("E2E live portfolio seed rejected INTC")
        today = container.today.get(DataMode.LIVE)
        if today["snapshot_id"] != snapshot_id:
            raise RuntimeError("E2E live Today seed did not bind the active snapshot")
        provider = _E2ELiveNewsProvider(project_root / "data" / "demo" / "news.json")
        registry = NewsProviderRegistry((provider,))
        coordinator = NewsRunCoordinator(
            container.news.universes,
            container.news_repository,
            registry,
            clock=lambda: E2E_NOW,
        )
        result = coordinator.run(
            NewsRunRequest(
                mode=DataMode.LIVE,
                phase=NewsRunPhase.FIXED,
                since=datetime(2026, 8, 1, tzinfo=UTC),
                until=E2E_NOW,
                providers=("yahoo",),
                scope=NewsScope.ALL,
                slot="e2e-live-seed",
                scheduled_for=E2E_NOW,
            )
        )
        if result.event_count != 6:
            raise RuntimeError("E2E live news seed did not create six events")
        if not container.check_live_consistency():
            raise RuntimeError("E2E live seed did not publish a consistent LIVE state")
    finally:
        container.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--project-root", type=Path, required=True)
    args = parser.parse_args()
    seed_e2e_live(args.runtime, args.project_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
