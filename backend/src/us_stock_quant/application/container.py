from __future__ import annotations

from pathlib import Path

from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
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
from us_stock_quant.infrastructure.nasdaq_provider import NasdaqUniverseProvider
from us_stock_quant.infrastructure.repositories import UnitOfWork
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.treasury_provider import TreasuryRateProvider
from us_stock_quant.infrastructure.twelve_data_provider import TwelveDataProvider
from us_stock_quant.infrastructure.yahoo_provider import YahooProvider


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
        store = SnapshotStore(runtime_path / "snapshots")
        demo_provider = DemoProvider(root / "data" / "demo" / "universe.json")
        settings = ProviderSettings.load(root)
        sec_provider = (
            SecFundamentalProvider(settings.sec_user_agent.get_secret_value())
            if settings.sec_user_agent is not None
            else None
        )
        close_validator = (
            TwelveDataProvider(settings.twelve_data_api_key)
            if settings.twelve_data_api_key is not None
            else None
        )
        live_coordinator = DailySnapshotCoordinator(
            database,
            store,
            demo_provider,
            YahooProvider(),
            NasdaqUniverseProvider(),
            sec_provider,
            TreasuryRateProvider(),
            close_validator,
        )
        data = DataService(
            database,
            store,
            demo_provider,
            live_coordinator,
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
