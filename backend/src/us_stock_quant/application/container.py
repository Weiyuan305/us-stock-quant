from __future__ import annotations

from pathlib import Path

from us_stock_quant.application.run_manager import RunManager
from us_stock_quant.application.services import (
    BacktestService,
    DataService,
    MarketService,
    PortfolioService,
    ResearchService,
    ScreeningService,
    StockService,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.repositories import UnitOfWork
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


class Container:
    def __init__(
        self,
        *,
        database: Database,
        data: DataService,
        market: MarketService,
        screenings: ScreeningService,
        stocks: StockService,
        portfolios: PortfolioService,
        backtests: BacktestService,
        research: ResearchService,
        runs: RunManager,
    ) -> None:
        self.database = database
        self.data = data
        self.market = market
        self.screenings = screenings
        self.stocks = stocks
        self.portfolios = portfolios
        self.backtests = backtests
        self.research = research
        self.runs = runs

    @classmethod
    def for_demo(
        cls,
        runtime_path: Path,
        *,
        project_root: Path | None = None,
        inline_runs: bool = True,
    ) -> Container:
        root = project_root or Path(__file__).resolve().parents[4]
        runtime_path.mkdir(parents=True, exist_ok=True)
        database = Database.from_path(runtime_path / "quant.sqlite3")
        database.initialize()
        data = DataService(
            database,
            SnapshotStore(runtime_path / "snapshots"),
            DemoProvider(root / "data" / "demo" / "universe.json"),
        )
        screenings = ScreeningService(database, data)
        backtests = BacktestService(database, data)
        return cls(
            database=database,
            data=data,
            market=MarketService(data),
            screenings=screenings,
            stocks=StockService(data, screenings),
            portfolios=PortfolioService(database, data, screenings),
            backtests=backtests,
            research=ResearchService(database, data, screenings, backtests),
            runs=RunManager(database, inline=inline_runs),
        )

    def unit_of_work(self) -> UnitOfWork:
        return UnitOfWork(self.database)

    def close(self) -> None:
        self.runs.shutdown()
        self.database.engine.dispose()
