from __future__ import annotations

import os
from pathlib import Path

from us_stock_quant.application.ai_research import TradingAgentsService
from us_stock_quant.application.alerts import RiskAlertService
from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
from us_stock_quant.application.monitoring import MonitoringUniverseService
from us_stock_quant.application.provider_health import ProviderHealthService
from us_stock_quant.application.quote_hub import QuoteHub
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
from us_stock_quant.domain.market_data import MonitoringPlan
from us_stock_quant.infrastructure.alpaca_provider import AlpacaQuoteProvider
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.e2e_quote_provider import E2EQuoteProvider
from us_stock_quant.infrastructure.nasdaq_provider import NasdaqUniverseProvider
from us_stock_quant.infrastructure.repositories import (
    LatestQuoteRepository,
    MarketAlertRepository,
    UnitOfWork,
)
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
        ai_research: TradingAgentsService,
        runs: RunManager,
        settings: ProviderSettings,
        quote_hub: QuoteHub,
        provider_health: ProviderHealthService,
        monitoring: MonitoringUniverseService,
        alert_repository: MarketAlertRepository,
        realtime_enabled: bool,
    ) -> None:
        self.database = database
        self.data = data
        self.market = market
        self.screenings = screenings
        self.stocks = stocks
        self.portfolios = portfolios
        self.backtests = backtests
        self.research = research
        self.ai_research = ai_research
        self.runs = runs
        self.settings = settings
        self.quote_hub = quote_hub
        self.provider_health = provider_health
        self.monitoring = monitoring
        self.alert_repository = alert_repository
        self.realtime_enabled = realtime_enabled

    @classmethod
    def for_demo(
        cls,
        runtime_path: Path,
        *,
        project_root: Path | None = None,
        inline_runs: bool = True,
        provider_settings: ProviderSettings | None = None,
        ai_research_service: TradingAgentsService | None = None,
    ) -> Container:
        root = project_root or Path(__file__).resolve().parents[4]
        runtime_path.mkdir(parents=True, exist_ok=True)
        database = Database.from_path(runtime_path / "quant.sqlite3")
        database.initialize()
        store = SnapshotStore(runtime_path / "snapshots")
        demo_provider = DemoProvider(root / "data" / "demo" / "universe.json")
        settings = provider_settings or ProviderSettings.load(root)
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
        portfolios = PortfolioService(database, data, screenings)
        latest_quotes = LatestQuoteRepository(database)
        alert_repository = MarketAlertRepository(database)
        e2e_quotes = os.environ.get("NORTHSTAR_E2E_QUOTES") == "1"
        if e2e_quotes:
            alpaca = E2EQuoteProvider()
        elif settings.alpaca_api_key is not None and settings.alpaca_secret_key is not None:
            alpaca = AlpacaQuoteProvider(settings.alpaca_api_key, settings.alpaca_secret_key)
        else:
            alpaca = None
        quote_hub = QuoteHub(
            alpaca,
            close_validator,
            latest_quotes,
            RiskAlertService(alert_repository),
        )
        monitoring = MonitoringUniverseService(
            portfolios,
            screenings,
            quote_hub,
            fixed_plan=MonitoringPlan(("AAPL", "MSFT", "COST"), ()) if e2e_quotes else None,
        )
        provider_health = ProviderHealthService(
            settings,
            data,
            latest_quotes,
            quote_hub,
            realtime_configured=True if e2e_quotes else None,
        )
        return cls(
            database=database,
            data=data,
            market=MarketService(data),
            screenings=screenings,
            stocks=StockService(data, screenings),
            portfolios=portfolios,
            backtests=backtests,
            research=ResearchService(database, data, screenings, backtests),
            ai_research=ai_research_service or TradingAgentsService(root),
            runs=RunManager(database, inline=inline_runs),
            settings=settings,
            quote_hub=quote_hub,
            provider_health=provider_health,
            monitoring=monitoring,
            alert_repository=alert_repository,
            realtime_enabled=alpaca is not None,
        )

    def unit_of_work(self) -> UnitOfWork:
        return UnitOfWork(self.database)

    def close(self) -> None:
        self.runs.shutdown()
        self.database.engine.dispose()
