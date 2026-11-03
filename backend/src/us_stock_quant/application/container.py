from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from us_stock_quant.application.active_strategy import ActiveStrategyResolver
from us_stock_quant.application.ai_research import TradingAgentsService
from us_stock_quant.application.alerts import RiskAlertService
from us_stock_quant.application.authoritative_market_data import (
    AuthoritativeMarketDataService,
)
from us_stock_quant.application.capital_reference import CapitalReferenceService
from us_stock_quant.application.company_decisions import CompanyDecisionService
from us_stock_quant.application.corporate_action_evidence import CorporateActionEvidenceService
from us_stock_quant.application.data_authority_onboarding import DataAuthorityOnboardingService
from us_stock_quant.application.data_bootstrap import DataBootstrapService
from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.application.desktop_agent_launcher import DesktopAgentLauncher
from us_stock_quant.application.desktop_onboarding import DesktopOnboardingService
from us_stock_quant.application.factor_discovery import FactorDiscoveryService
from us_stock_quant.application.factor_evidence import FactorEvidenceService
from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.application.factor_research import AgentTrialLedger, FactorResearchService
from us_stock_quant.application.holding_sync import HoldingSyncService
from us_stock_quant.application.live_publication import LivePublicationService
from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler
from us_stock_quant.application.monitoring import MonitoringUniverseService
from us_stock_quant.application.news_ai import (
    AIEnrichmentService,
    DisabledNewsAnalyzer,
    OpenAICompatibleNewsAnalyzer,
)
from us_stock_quant.application.news_ingestion import NewsRunCoordinator
from us_stock_quant.application.news_scheduler import NewsIncrementalScheduler, NewsSchedulePolicy
from us_stock_quant.application.news_service import NewsService
from us_stock_quant.application.news_universe import NewsUniverseService
from us_stock_quant.application.operations import (
    LocalResearchOperationHandlers,
    OperationsOrchestrator,
    OperationsSchedule,
)
from us_stock_quant.application.personal_accounts import PersonalAccountService
from us_stock_quant.application.point_in_time import PointInTimePanelBuilder
from us_stock_quant.application.portfolio_backtests import PortfolioBacktestApplication
from us_stock_quant.application.provider_configuration import ProviderConfigurationService
from us_stock_quant.application.provider_health import (
    LiveProviderCapabilityTester,
    ProviderHealthService,
)
from us_stock_quant.application.quant_research import QuantResearchService
from us_stock_quant.application.quant_research_adapters import (
    AutoQuantHarness,
    NorthstarResearchContextExporter,
)
from us_stock_quant.application.quote_hub import QuoteHub
from us_stock_quant.application.risk_budget_research import RiskBudgetResearchService
from us_stock_quant.application.run_manager import RunManager
from us_stock_quant.application.sec_factor_research import SecFourFactorCandidateService
from us_stock_quant.application.services import (
    BacktestService,
    DataAuthorityStatusService,
    DataService,
    MarketService,
    PortfolioService,
    ResearchService,
    ScreeningService,
    StockService,
    TodayDecisionService,
)
from us_stock_quant.application.signal_observation import SignalObservationService
from us_stock_quant.application.strategy_backtests import (
    DatabaseStrategyBacktestInputAuthority,
    StrategyBacktestService,
)
from us_stock_quant.application.strategy_compiler import StrategyCompiler
from us_stock_quant.application.strategy_promotion import PromotionService
from us_stock_quant.domain.market_data import MonitoringPlan
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import (
    AlpacaCorporateActionsProvider,
)
from us_stock_quant.infrastructure.alpaca_news_provider import AlpacaNewsProvider
from us_stock_quant.infrastructure.alpaca_provider import AlpacaQuoteProvider
from us_stock_quant.infrastructure.alpaca_sip_provider import AlpacaSipEvidenceProvider
from us_stock_quant.infrastructure.alpha_vantage_news_provider import AlphaVantageNewsProvider
from us_stock_quant.infrastructure.backtest_evidence import (
    ResearchContextBacktestEvidenceRepository,
)
from us_stock_quant.infrastructure.data_bootstrap_evidence_store import DataBootstrapEvidenceStore
from us_stock_quant.infrastructure.data_bootstrap_repositories import DataBootstrapRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_news_provider import DemoNewsProvider
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.e2e_quote_provider import E2EQuoteProvider
from us_stock_quant.infrastructure.federal_reserve_news_provider import FederalReserveNewsProvider
from us_stock_quant.infrastructure.ffiec_token_store import FfiecTokenStore
from us_stock_quant.infrastructure.finnhub_news_provider import FinnhubNewsProvider
from us_stock_quant.infrastructure.finnhub_quote_provider import FinnhubQuoteProvider
from us_stock_quant.infrastructure.gdelt_news_provider import GdeltNewsProvider
from us_stock_quant.infrastructure.holding_data_provider import (
    HoldingDataProvider,
    PublishedHoldingHistoryProvider,
    PublishedListingProvider,
)
from us_stock_quant.infrastructure.holding_repositories import HoldingRepository
from us_stock_quant.infrastructure.macos_notifications import MacOSNotificationService
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.marketaux_news_provider import MarketauxNewsProvider
from us_stock_quant.infrastructure.massive_corporate_actions_provider import (
    MassiveCorporateActionsProvider,
)
from us_stock_quant.infrastructure.massive_evidence_provider import MassiveBarsEvidenceProvider
from us_stock_quant.infrastructure.nasdaq_provider import NasdaqUniverseProvider
from us_stock_quant.infrastructure.news_provider_base import NewsProviderRegistry
from us_stock_quant.infrastructure.news_repositories import NewsRepository
from us_stock_quant.infrastructure.news_state_exchange import NewsStateExchange
from us_stock_quant.infrastructure.openfda_news_provider import OpenFdaNewsProvider
from us_stock_quant.infrastructure.operations_repository import OperationsRepository
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    DataSnapshotORM,
    ScreeningORM,
    TodayDecisionORM,
)
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.qlib_adapter import QlibAdapter
from us_stock_quant.infrastructure.repositories import (
    LatestQuoteRepository,
    MarketAlertRepository,
    UnitOfWork,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_universe_provider import (
    ResearchUniverseProvider,
)
from us_stock_quant.infrastructure.runtime_backup import RuntimeBackupService
from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore
from us_stock_quant.infrastructure.sec_news_provider import SecNewsProvider
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore
from us_stock_quant.infrastructure.treasury_provider import TreasuryRateProvider
from us_stock_quant.infrastructure.twelve_data_history_provider import TwelveDataHistoryProvider
from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    HttpWikimediaRevisionClient,
    WikimediaSp500Provider,
)
from us_stock_quant.infrastructure.yahoo_news_provider import YahooNewsProvider
from us_stock_quant.testing.e2e_holding_provider import (
    E2EHoldingDataProvider,
    E2EHoldingNewsProvider,
)


class _UnavailableFormalMarketData:
    def build(self, **_kwargs: object) -> None:
        raise ProviderError(
            "Formal market data requires Alpaca SIP and Massive configuration",
            category="configuration",
            retryable=False,
        )


class _UnavailableSecEvidenceProvider:
    def fundamentals_with_evidence(self, *_args: object, **_kwargs: object) -> None:
        raise ProviderError(
            "Formal fundamentals require SEC configuration",
            category="configuration",
            retryable=False,
        )


class Container:
    def __init__(
        self,
        *,
        database: Database,
        personal_accounts: PersonalAccountService,
        data: DataService,
        data_authorities: DataAuthorityStatusService,
        usage_authority: DataUsageAuthorityService,
        data_authority_onboarding: DataAuthorityOnboardingService,
        data_bootstrap: DataBootstrapService | None,
        market: MarketService,
        today: TodayDecisionService,
        company_decisions: CompanyDecisionService,
        screenings: ScreeningService,
        stocks: StockService,
        portfolios: PortfolioService,
        backtests: BacktestService,
        portfolio_backtests: PortfolioBacktestApplication,
        strategy_backtests: StrategyBacktestService,
        promotion: PromotionService,
        research: ResearchService,
        quant_research: QuantResearchService,
        factor_research: FactorResearchService,
        factor_lifecycle: FactorLifecycleService,
        factor_evidence: FactorEvidenceService,
        capital_reference: CapitalReferenceService,
        ai_research: TradingAgentsService,
        runs: RunManager,
        settings: ProviderSettings,
        quote_hub: QuoteHub,
        provider_health: ProviderHealthService,
        provider_configuration: ProviderConfigurationService,
        desktop_onboarding: DesktopOnboardingService,
        monitoring: MonitoringUniverseService,
        alert_repository: MarketAlertRepository,
        realtime_enabled: bool,
        news: NewsService,
        news_scheduler: NewsIncrementalScheduler,
        news_repository: NewsRepository,
        news_resources: tuple[object, ...],
        signal_observations: SignalObservationService,
        live_publication: LivePublicationService,
        holding_sync: HoldingSyncService,
        holding_repository: HoldingRepository,
        market_evidence: MarketEvidenceRepository | None,
        corporate_actions: CorporateActionEvidenceService | None,
        sec_factor_candidates: SecFourFactorCandidateService | None = None,
        risk_budget_research: RiskBudgetResearchService | None = None,
        operations: OperationsOrchestrator | None = None,
        backups: RuntimeBackupService | None = None,
        factor_discovery: FactorDiscoveryService | None = None,
    ) -> None:
        self.database = database
        self.personal_accounts = personal_accounts
        self.data = data
        self.data_authorities = data_authorities
        self.usage_authority = usage_authority
        self.data_authority_onboarding = data_authority_onboarding
        self.data_bootstrap = data_bootstrap
        self.market = market
        self.today = today
        self.company_decisions = company_decisions
        self.screenings = screenings
        self.stocks = stocks
        self.portfolios = portfolios
        self.backtests = backtests
        self.portfolio_backtests = portfolio_backtests
        self.strategy_backtests = strategy_backtests
        self.promotion = promotion
        self.research = research
        self.quant_research = quant_research
        self.factor_research = factor_research
        self.factor_lifecycle = factor_lifecycle
        self.factor_evidence = factor_evidence
        self.factor_discovery = factor_discovery
        self.sec_factor_candidates = sec_factor_candidates
        self.risk_budget_research = risk_budget_research
        self.operations = operations
        self.backups = backups
        self.capital_reference = capital_reference
        self.ai_research = ai_research
        self.runs = runs
        self.settings = settings
        self.quote_hub = quote_hub
        self.provider_health = provider_health
        self.provider_configuration = provider_configuration
        self.desktop_onboarding = desktop_onboarding
        self.monitoring = monitoring
        self.alert_repository = alert_repository
        self.realtime_enabled = realtime_enabled
        self.news = news
        self.news_scheduler = news_scheduler
        self.news_repository = news_repository
        self.news_resources = news_resources
        self.signal_observations = signal_observations
        self.live_publication = live_publication
        self.holding_sync = holding_sync
        self.holding_repository = holding_repository
        self.market_evidence = market_evidence
        self.corporate_actions = corporate_actions
        self.live_consistency_error = False

    @classmethod
    def for_demo(
        cls,
        runtime_path: Path,
        *,
        project_root: Path | None = None,
        inline_runs: bool = True,
        provider_settings: ProviderSettings | None = None,
        ffiec_token_store: FfiecTokenStore | None = None,
        ai_research_service: TradingAgentsService | None = None,
        desktop_agent_launcher: DesktopAgentLauncher | None = None,
    ) -> Container:
        root = project_root or Path(__file__).resolve().parents[4]
        runtime_path.mkdir(parents=True, exist_ok=True)
        database = Database.from_path(runtime_path / "quant.sqlite3")
        database.initialize()
        backups = RuntimeBackupService(runtime_path, database=database)
        runs = RunManager(database, inline=inline_runs)
        store = SnapshotStore(runtime_path / "snapshots")
        demo_provider = DemoProvider(root / "data" / "demo" / "universe.json")
        settings = provider_settings or ProviderSettings.load(root)
        persisted_openai = DesktopConfigurationRepository(database).get_provider(
            "openai_compatible"
        )
        if persisted_openai is not None:
            stored_base_url = persisted_openai.non_secret.get("base_url")
            stored_model = persisted_openai.non_secret.get("model")
            settings = settings.model_copy(
                update={
                    "news_ai_base_url": (
                        stored_base_url
                        if isinstance(stored_base_url, str)
                        else settings.news_ai_base_url
                    ),
                    "news_ai_model": (
                        stored_model if isinstance(stored_model, str) else settings.news_ai_model
                    ),
                }
            )
        if desktop_agent_launcher is not None:
            desktop_agent_launcher.model_configuration.update(
                {
                    "TRADINGAGENTS_LLM_PROVIDER": "openai-compatible",
                    "TRADINGAGENTS_OUTPUT_LANGUAGE": "zh-CN",
                    **(
                        {
                            "TRADINGAGENTS_LLM_BACKEND_URL": settings.news_ai_base_url,
                        }
                        if settings.news_ai_base_url is not None
                        else {}
                    ),
                    **(
                        {
                            "TRADINGAGENTS_QUICK_THINK_LLM": settings.news_ai_model,
                            "TRADINGAGENTS_DEEP_THINK_LLM": settings.news_ai_model,
                        }
                        if settings.news_ai_model is not None
                        else {}
                    ),
                }
            )
        market_evidence = None
        if settings.alpaca_api_key is not None and settings.alpaca_secret_key is not None:
            market_evidence = MarketEvidenceRepository(
                database,
                MarketEvidenceStore(runtime_path),
                provider=AlpacaSipEvidenceProvider(
                    settings.alpaca_api_key,
                    settings.alpaca_secret_key,
                ),
            )
        corporate_actions = None
        if market_evidence is not None:
            assert settings.alpaca_api_key is not None
            assert settings.alpaca_secret_key is not None
            corporate_actions = CorporateActionEvidenceService(
                database,
                receipt_repository=market_evidence,
                alpaca_provider=AlpacaCorporateActionsProvider(
                    settings.alpaca_api_key,
                    settings.alpaca_secret_key,
                ),
                massive_provider=(
                    MassiveCorporateActionsProvider(settings.massive_api_key)
                    if settings.massive_api_key is not None
                    else None
                ),
            )
        sec_provider = (
            SecFundamentalProvider(settings.sec_user_agent.get_secret_value())
            if settings.sec_user_agent is not None
            else None
        )
        research_universe = ResearchUniverseProvider(
            root / "data" / "reference" / "research-universe.json"
        )
        usage_authority = DataUsageAuthorityService(
            database,
            clock=lambda: datetime.now(UTC),
        )
        data_authority_onboarding = DataAuthorityOnboardingService(
            usage_authority,
            TermsDocumentStore(
                runtime_path,
                clock=lambda: datetime.now(UTC),
                user_agent=(
                    settings.sec_user_agent.get_secret_value()
                    if settings.sec_user_agent is not None
                    else "us-stock-quant/1.0 private-research"
                ),
            ),
        )
        bootstrap_repository = DataBootstrapRepository(database)
        bootstrap_evidence_store = DataBootstrapEvidenceStore(runtime_path)
        data_bootstrap = (
            DataBootstrapService(
                bootstrap_repository,
                TwelveDataHistoryProvider(settings.twelve_data_api_key),
                usage_authority,
                bootstrap_evidence_store,
                clock=lambda: datetime.now(UTC),
            )
            if settings.twelve_data_api_key is not None
            else None
        )
        if (
            market_evidence is not None
            and corporate_actions is not None
            and settings.massive_api_key is not None
        ):
            formal_market_data: object = AuthoritativeMarketDataService(
                usage_authority=usage_authority,
                market_evidence=market_evidence,
                corporate_actions=corporate_actions,
                reconciler=MarketEvidenceReconciler(),
                bootstrap_repository=bootstrap_repository,
                bootstrap_evidence_store=bootstrap_evidence_store,
                data_bootstrap=data_bootstrap,
                massive_provider=MassiveBarsEvidenceProvider(settings.massive_api_key),
            )
        else:
            formal_market_data = _UnavailableFormalMarketData()
        formal_sec_provider: object = sec_provider or _UnavailableSecEvidenceProvider()
        live_coordinator = DailySnapshotCoordinator(
            database,
            store,
            research_universe=research_universe,
            market_data=formal_market_data,
            listing_provider=NasdaqUniverseProvider(),
            sec_provider=formal_sec_provider,
            treasury_provider=TreasuryRateProvider(),
            historical_universe_provider=WikimediaSp500Provider(
                revision_client=HttpWikimediaRevisionClient(
                    cache_directory=runtime_path / "cache" / "wikimedia",
                )
            ),
            usage_authority=usage_authority,
            sec_evidence_store=SecEvidenceStore(runtime_path),
            receipt_repository=bootstrap_repository,
        )
        data = DataService(
            database,
            store,
            demo_provider,
        )
        data_authorities = DataAuthorityStatusService(
            database,
            data,
            bootstrap_repository=bootstrap_repository,
            onboarding=data_authority_onboarding,
            usage_authority=usage_authority,
        )
        active_strategies = ActiveStrategyResolver(database)
        screenings = ScreeningService(
            database,
            data,
            active_strategies=active_strategies,
        )
        backtests = BacktestService(database, data)
        signal_observations = SignalObservationService(
            database,
            data,
            active_strategies=active_strategies,
            screenings=screenings,
        )
        holding_repository = HoldingRepository(database)
        e2e_holdings = os.environ.get("NORTHSTAR_E2E_HOLDINGS") == "1"
        holding_provider = (
            E2EHoldingDataProvider(
                data,
                fail_first=os.environ.get("NORTHSTAR_E2E_HOLDING_FAIL_ONCE") == "1",
            )
            if e2e_holdings
            else HoldingDataProvider(
                PublishedListingProvider(data),
                PublishedHoldingHistoryProvider(data, data_authorities),
                secondary_history=bootstrap_repository,
                fundamental_provider=sec_provider,
            )
        )
        portfolios = PortfolioService(
            database,
            data,
            screenings,
            holding_repository=holding_repository,
            active_strategies=active_strategies,
        )
        market = MarketService(data)
        stocks = StockService(
            data,
            screenings,
            portfolios=portfolios,
            holding_repository=holding_repository,
        )
        holding_sync = HoldingSyncService(
            holding_repository,
            holding_provider,
            data,
            screenings,
            portfolios,
            runs=runs,
            bootstrap=data_bootstrap,
        )
        portfolios.holding_sync_submit = holding_sync.submit
        latest_quotes = LatestQuoteRepository(database)
        alert_repository = MarketAlertRepository(database)
        e2e_quotes = os.environ.get("NORTHSTAR_E2E_QUOTES") == "1"
        if e2e_quotes:
            alpaca = E2EQuoteProvider()
        elif settings.alpaca_api_key is not None and settings.alpaca_secret_key is not None:
            alpaca = AlpacaQuoteProvider(settings.alpaca_api_key, settings.alpaca_secret_key)
        else:
            alpaca = None
        finnhub_quotes = (
            FinnhubQuoteProvider(settings.finnhub_api_key)
            if settings.finnhub_api_key is not None
            else None
        )
        quote_hub = QuoteHub(
            alpaca,
            None,
            latest_quotes,
            RiskAlertService(alert_repository),
            secondary=finnhub_quotes,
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
        news_repository = NewsRepository(database)
        demo_news = DemoNewsProvider(root / "data" / "demo" / "news.json")
        live_news_providers: list[object] = []
        alpaca_news = None
        if e2e_holdings:
            live_news_providers.append(E2EHoldingNewsProvider())
        elif settings.alpaca_api_key is not None and settings.alpaca_secret_key is not None:
            alpaca_news = AlpacaNewsProvider(settings.alpaca_api_key, settings.alpaca_secret_key)
            live_news_providers.append(alpaca_news)
        if not e2e_holdings and settings.sec_user_agent is not None:
            live_news_providers.append(SecNewsProvider(settings.sec_user_agent))
        if not e2e_holdings and settings.finnhub_api_key is not None:
            live_news_providers.append(FinnhubNewsProvider(settings.finnhub_api_key))
        if not e2e_holdings and settings.marketaux_api_token is not None:
            live_news_providers.append(MarketauxNewsProvider(settings.marketaux_api_token))
        if not e2e_holdings and settings.alpha_vantage_api_key is not None:
            live_news_providers.append(AlphaVantageNewsProvider(settings.alpha_vantage_api_key))
        if not e2e_holdings:
            live_news_providers.extend(
                (
                    GdeltNewsProvider(),
                    YahooNewsProvider(),
                    FederalReserveNewsProvider(),
                    OpenFdaNewsProvider(),
                )
            )
        news_registry = NewsProviderRegistry(live_news_providers)  # type: ignore[arg-type]
        provider_configuration = ProviderConfigurationService(
            DesktopConfigurationRepository(database),
            settings,
            LiveProviderCapabilityTester(settings, news_registry, ffiec_tokens=ffiec_token_store),
            ffiec_tokens=ffiec_token_store,
        )
        desktop_onboarding = DesktopOnboardingService(
            DesktopConfigurationRepository(database),
            PersonalAccountService(database),
            data_authority_onboarding,
            usage_authority,
            data_bootstrap,
        )
        news_universes = NewsUniverseService(
            screenings,
            data,
            news_repository,
            portfolio=portfolios,
            holding_repository=holding_repository,
        )
        news_coordinator = NewsRunCoordinator(
            news_universes,
            news_repository,
            news_registry,
            demo_provider=demo_news,
        )
        analyzer: object
        if (
            settings.news_ai_base_url is not None
            and settings.news_ai_api_key is not None
            and settings.news_ai_model is not None
        ):
            analyzer = OpenAICompatibleNewsAnalyzer(
                settings.news_ai_base_url,
                settings.news_ai_api_key,
                settings.news_ai_model,
            )
        else:
            analyzer = DisabledNewsAnalyzer()
        news_ai = AIEnrichmentService(analyzer, news_repository)  # type: ignore[arg-type]
        news_schedule = NewsSchedulePolicy("XNYS")
        news = NewsService(
            news_repository,
            news_coordinator,
            news_universes,
            news_registry,
            news_schedule,
            news_ai,
            NewsStateExchange(database),
            data=data,
            screenings=screenings,
        )
        holding_sync.on_portfolio_ready = lambda portfolio_id: news.refresh_holdings(portfolio_id)
        today = TodayDecisionService(
            data,
            market,
            screenings,
            portfolios,
            news_repository=news_repository,
            database=database,
            active_strategies=active_strategies,
        )
        live_publication = LivePublicationService(
            database,
            store,
            live_coordinator,
            screenings,
            signal_observations,
            portfolios,
            today,
            active_strategies,
        )
        news_scheduler = NewsIncrementalScheduler(
            news_schedule,
            news_coordinator,
            news_repository,
            news_universes,
            background_enabled=settings.news_background_enabled,
            stream_provider=None if alpaca is not None else alpaca_news,
        )
        research = ResearchService(database, data, screenings, backtests)
        ai_research = ai_research_service or TradingAgentsService(
            root,
            runtime_root=runtime_path / "tradingagents",
            database=database,
            desktop_agent_launcher=desktop_agent_launcher,
        )
        trading_reports = getattr(ai_research, "research_context_reports", None)
        model_environment = getattr(ai_research, "isolated_model_environment", lambda: {})
        quant_research_root = runtime_path / "quant-research"
        trial_ledger = AgentTrialLedger(database)
        factor_artifacts = ResearchArtifactStore(runtime_path / "factor-research")
        panel_builder = PointInTimePanelBuilder(database, store, quant_research_root)
        factor_research = FactorResearchService(
            database,
            panel_builder=panel_builder,
            artifact_store=factor_artifacts,
            trial_ledger=trial_ledger,
        )
        sec_factor_candidates = SecFourFactorCandidateService(database, factor_research)
        strategy_compiler = StrategyCompiler(
            database,
            artifact_store=factor_artifacts,
        )
        backtest_evidence = ResearchContextBacktestEvidenceRepository(
            database,
            store,
            quant_research_root,
            market_evidence=market_evidence,
        )
        strategy_backtests = StrategyBacktestService(
            database,
            DatabaseStrategyBacktestInputAuthority(
                database,
                panel_builder,
                factor_artifacts,
            ),
            backtest_evidence,
        )
        factor_lifecycle = FactorLifecycleService(database, strategy_backtests)
        factor_evidence = FactorEvidenceService(database, factor_artifacts, trial_ledger)
        quant_research = QuantResearchService(
            database,
            quant_research_root,
            exporter=NorthstarResearchContextExporter(
                quant_research_root,
                data=data,
                research=research,
                screenings=screenings,
                portfolios=portfolios,
                trading_reports=trading_reports,
                database=database,
                market_evidence=market_evidence,
                sip_provider=None if market_evidence is None else market_evidence.provider,
                corporate_actions=corporate_actions,
            ),
            harness=AutoQuantHarness(
                root,
                quant_research_root,
                child_environment=model_environment,
                trial_ledger=trial_ledger,
                database_path=runtime_path / "quant.sqlite3",
                desktop_agent_launcher=desktop_agent_launcher,
            ),
            factor_research=factor_research,
            strategy_compiler=strategy_compiler,
            trial_ledger=trial_ledger,
            lifecycle=factor_lifecycle,
            inline=inline_runs,
        )
        factor_discovery = FactorDiscoveryService(
            database,
            factor_research=factor_research,
            trial_ledger=trial_ledger,
            context_factory=quant_research.create_factor_discovery_context,
            strategy_compiler=strategy_compiler,
            lifecycle=factor_lifecycle,
        )
        risk_budget_research = RiskBudgetResearchService(
            runtime_path / "research-artifacts",
            data=data,
            screenings=screenings,
        )
        capital_reference = CapitalReferenceService(
            database,
            backtest_evidence,
            runtime_path / "capital-reference",
            qlib=QlibAdapter(),
            factor_lifecycle=factor_lifecycle,
        )
        today.bind_capital_reference(capital_reference)
        company_decisions = CompanyDecisionService(database, portfolios, stocks)
        backtests.bind_versioned_runner(strategy_backtests)
        promotion = PromotionService(database)
        container = cls(
            database=database,
            personal_accounts=PersonalAccountService(database),
            data=data,
            data_authorities=data_authorities,
            usage_authority=usage_authority,
            data_authority_onboarding=data_authority_onboarding,
            data_bootstrap=data_bootstrap,
            market=market,
            today=today,
            company_decisions=company_decisions,
            screenings=screenings,
            stocks=stocks,
            portfolios=portfolios,
            backtests=backtests,
            portfolio_backtests=PortfolioBacktestApplication(backtest_evidence),
            strategy_backtests=strategy_backtests,
            promotion=promotion,
            research=research,
            quant_research=quant_research,
            factor_research=factor_research,
            factor_lifecycle=factor_lifecycle,
            factor_evidence=factor_evidence,
            factor_discovery=factor_discovery,
            capital_reference=capital_reference,
            ai_research=ai_research,
            runs=runs,
            settings=settings,
            quote_hub=quote_hub,
            provider_health=provider_health,
            provider_configuration=provider_configuration,
            desktop_onboarding=desktop_onboarding,
            monitoring=monitoring,
            alert_repository=alert_repository,
            realtime_enabled=alpaca is not None or finnhub_quotes is not None,
            news=news,
            news_scheduler=news_scheduler,
            news_repository=news_repository,
            news_resources=tuple((*live_news_providers, analyzer)),
            signal_observations=signal_observations,
            live_publication=live_publication,
            holding_sync=holding_sync,
            holding_repository=holding_repository,
            market_evidence=market_evidence,
            corporate_actions=corporate_actions,
            sec_factor_candidates=sec_factor_candidates,
            risk_budget_research=risk_budget_research,
            backups=backups,
        )
        operation_handlers = LocalResearchOperationHandlers(
            database=database,
            live_publication=live_publication,
            portfolios=portfolios,
            holding_sync=holding_sync,
            news=news,
            data=data,
            market_evidence=market_evidence,
            corporate_actions=corporate_actions,
            capital_reference=capital_reference,
            health=container.check_live_consistency,
            backup=backups,
            backtests=backtests,
            data_bootstrap=data_bootstrap,
            research_universe=research_universe,
            data_authorities=data_authorities,
        )
        container.operations = OperationsOrchestrator(
            OperationsRepository(database),
            schedule=OperationsSchedule(),
            handlers=operation_handlers.mapping(),
            owner=f"local-{os.getpid()}",
            evidence_refresher=operation_handlers.refresh_evidence,
            notifier=MacOSNotificationService(
                state_directory=runtime_path / "operations-notifications",
            ).notify,
        )
        return container

    def recover_startup(self) -> int:
        recovered = (
            self.runs.recover_abandoned()
            + self.holding_sync.recover_interrupted()
            + (0 if self.factor_discovery is None else self.factor_discovery.recover_interrupted())
            + self.quant_research.recover_interrupted()
            + self.factor_lifecycle.recover_interrupted()
        )
        self.live_consistency_error = not self.check_live_consistency()
        return recovered

    def check_live_consistency(self) -> bool:
        """Fail closed when the visible LIVE products do not share one publication identity."""
        with self.database.session_factory() as session:
            active_strategy = session.get(ActiveStrategyORM, DataMode.LIVE.value)
            active_snapshots = tuple(
                session.scalars(
                    select(DataSnapshotORM).where(
                        DataSnapshotORM.mode == DataMode.LIVE.value,
                        DataSnapshotORM.active.is_(True),
                    )
                )
            )
            latest_screening = session.scalar(
                select(ScreeningORM)
                .where(ScreeningORM.mode == DataMode.LIVE.value)
                .order_by(ScreeningORM.created_at.desc(), ScreeningORM.id.desc())
                .limit(1)
            )
            latest_today = session.scalar(
                select(TodayDecisionORM)
                .where(TodayDecisionORM.mode == DataMode.LIVE.value)
                .order_by(TodayDecisionORM.created_at.desc(), TodayDecisionORM.id.desc())
                .limit(1)
            )
        if active_strategy is None:
            consistent = False
        elif not active_snapshots:
            consistent = latest_screening is None and latest_today is None
        elif len(active_snapshots) != 1 or latest_screening is None or latest_today is None:
            consistent = False
        else:
            snapshot = active_snapshots[0]
            consistent = (
                latest_screening.snapshot_id == snapshot.id
                and latest_today.snapshot_id == snapshot.id
                and latest_screening.session == snapshot.latest_session
                and latest_today.session == snapshot.latest_session
                and latest_screening.strategy_version_id == active_strategy.strategy_version_id
                and latest_today.strategy_version_id == active_strategy.strategy_version_id
            )
        self.live_consistency_error = not consistent
        return consistent

    def unit_of_work(self) -> UnitOfWork:
        return UnitOfWork(self.database)

    def close(self) -> None:
        failures: list[BaseException] = []
        for resource in reversed(self.news_resources):
            close = getattr(resource, "close", None)
            if not callable(close):
                close = getattr(getattr(resource, "_client", None), "close", None)
            if callable(close):
                try:
                    close()
                except BaseException as error:
                    failures.append(error)
        try:
            self.runs.shutdown()
        except BaseException as error:
            failures.append(error)
        try:
            self.quant_research.close()
        except BaseException as error:
            failures.append(error)
        try:
            self.database.engine.dispose()
        except BaseException as error:
            failures.append(error)
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise BaseExceptionGroup("container shutdown failures", failures)
