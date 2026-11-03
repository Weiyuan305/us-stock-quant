from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import SecretStr

from us_stock_quant.application.container import Container
from us_stock_quant.application.corporate_action_evidence import CorporateActionEvidenceService
from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.application.portfolio_backtests import PortfolioBacktestApplication
from us_stock_quant.application.quant_research import HarnessResult, ResearchContextArtifact
from us_stock_quant.application.strategy_backtests import (
    DatabaseStrategyBacktestInputAuthority,
    StrategyBacktestService,
)
from us_stock_quant.domain.holding_overlay import HoldingSyncState
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.backtest_evidence import (
    ResearchContextBacktestEvidenceRepository,
)
from us_stock_quant.infrastructure.data_bootstrap_repositories import DataBootstrapRepository
from us_stock_quant.infrastructure.holding_data_provider import PublishedHoldingHistoryProvider
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.massive_corporate_actions_provider import (
    MassiveCorporateActionsProvider,
)
from us_stock_quant.infrastructure.orm import (
    FactorEvaluationORM,
    FactorVersionORM,
    PortfolioORM,
    PositionORM,
    RunORM,
    StrategyVersionORM,
)
from us_stock_quant.infrastructure.settings import ProviderSettings


def test_container_wires_sip_evidence_only_with_complete_credentials(tmp_path: Path) -> None:
    configured = Container.for_demo(
        tmp_path / "configured",
        inline_runs=True,
        provider_settings=ProviderSettings(
            alpaca_api_key=SecretStr("test-key"),
            alpaca_secret_key=SecretStr("test-secret"),
            news_background_enabled=False,
        ),
    )
    unconfigured = Container.for_demo(
        tmp_path / "unconfigured",
        inline_runs=True,
        provider_settings=ProviderSettings(
            alpaca_api_key=SecretStr("test-key-only"),
            news_background_enabled=False,
        ),
    )
    try:
        assert isinstance(configured.market_evidence, MarketEvidenceRepository)
        assert configured.settings.configuration_status()["alpaca_sip"] is True
        assert unconfigured.market_evidence is None
        assert unconfigured.settings.configuration_status()["alpaca_sip"] is False
        assert "test-secret" not in repr(configured.market_evidence)
    finally:
        configured.close()
        unconfigured.close()


def test_container_wires_declared_sec_identity_into_terms_capture(tmp_path: Path) -> None:
    declared_identity = "Northstar contact@example.com"
    container = Container.for_demo(
        tmp_path / "terms-identity",
        inline_runs=True,
        provider_settings=ProviderSettings(
            sec_user_agent=SecretStr(declared_identity),
            news_background_enabled=False,
        ),
    )
    try:
        assert container.data_authority_onboarding.terms_store._user_agent == declared_identity
        assert declared_identity not in repr(container.data_authority_onboarding.terms_store)
    finally:
        container.close()


def test_container_wires_alpaca_primary_corporate_action_authority(tmp_path: Path) -> None:
    configured = Container.for_demo(
        tmp_path / "configured-actions",
        inline_runs=True,
        provider_settings=ProviderSettings(
            alpaca_api_key=SecretStr("test-key"),
            alpaca_secret_key=SecretStr("test-secret"),
            massive_api_key=SecretStr("test-massive"),
            news_background_enabled=False,
        ),
    )
    alpaca_only = Container.for_demo(
        tmp_path / "missing-actions",
        inline_runs=True,
        provider_settings=ProviderSettings(
            alpaca_api_key=SecretStr("test-key"),
            alpaca_secret_key=SecretStr("test-secret"),
            news_background_enabled=False,
        ),
    )
    try:
        assert isinstance(configured.corporate_actions, CorporateActionEvidenceService)
        assert configured.corporate_actions.alpaca_provider is not None
        assert isinstance(
            configured.corporate_actions.massive_provider,
            MassiveCorporateActionsProvider,
        )
        assert isinstance(alpaca_only.corporate_actions, CorporateActionEvidenceService)
        assert alpaca_only.corporate_actions.alpaca_provider is not None
        assert alpaca_only.corporate_actions.massive_provider is None
    finally:
        configured.close()
        alpaca_only.close()


def test_container_wires_massive_formal_holding_provider_and_recovers_interrupted_sync(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(
        tmp_path / "runtime",
        inline_runs=True,
        provider_settings=ProviderSettings(
            alpaca_api_key=SecretStr("test-alpaca-key"),
            alpaca_secret_key=SecretStr("test-alpaca-secret"),
            massive_api_key=SecretStr("test-massive-key"),
            news_background_enabled=False,
        ),
    )
    now = datetime(2026, 8, 14, 12, tzinfo=UTC)
    try:
        assert isinstance(
            container.holding_sync.provider.authoritative_history,
            PublishedHoldingHistoryProvider,
        )
        assert isinstance(
            container.holding_sync.provider.secondary_history,
            DataBootstrapRepository,
        )
        assert container.holding_sync.provider.massive_history is None
        assert isinstance(container.portfolio_backtests, PortfolioBacktestApplication)
        assert isinstance(
            container.portfolio_backtests.evidence_repository,
            ResearchContextBacktestEvidenceRepository,
        )
        assert isinstance(container.strategy_backtests, StrategyBacktestService)
        assert isinstance(container.factor_lifecycle, FactorLifecycleService)
        assert isinstance(
            container.strategy_backtests.input_authority,
            DatabaseStrategyBacktestInputAuthority,
        )
        with container.database.session_factory.begin() as session:
            session.add(
                RunORM(
                    id="run-api-abandoned",
                    kind="data_refresh",
                    state="running",
                    progress=0.55,
                    result_id=None,
                    error_json=None,
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                PortfolioORM(
                    id="portfolio-interrupted",
                    name="Interrupted",
                    mode="live",
                    cash_balance_cents=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                PositionORM(
                    portfolio_id="portfolio-interrupted",
                    ticker="INTC",
                    shares=1,
                    cost_basis=20,
                )
            )
        container.holding_repository.queue_portfolio(
            "portfolio-interrupted",
            ("INTC",),
            run_id="run-dead",
            now=now,
        )
        container.holding_repository.mark_stage(
            "portfolio-interrupted",
            "INTC",
            stage=container.holding_repository.sync_item("portfolio-interrupted", "INTC").stage,
            state=HoldingSyncState.RUNNING,
            now=now,
        )

        assert container.recover_startup() == 2
        recovered_run = container.runs.get("run-api-abandoned")
        assert recovered_run is not None
        assert recovered_run["state"] == "failed"
        assert recovered_run["error"]["code"] == "run_interrupted_by_restart"  # type: ignore[index]
        item = container.holding_repository.sync_item("portfolio-interrupted", "INTC")
        assert item is not None
        assert item.state is HoldingSyncState.FAILED
        assert item.safe_error is not None
        assert item.safe_error.code == "sync_interrupted"
    finally:
        container.close()


def test_container_startup_removes_non_authoritative_discard_journal_temporary(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    journal_root = runtime / "quant-research" / ".research-context-discard"
    journal_root.mkdir(parents=True)
    temporary = journal_root / f".quant-run-crash-context-{'a' * 24}.json.creating"
    temporary.write_bytes(b'{"truncated"')

    container = Container.for_demo(
        runtime,
        project_root=Path(__file__).parents[3],
        inline_runs=True,
    )
    try:
        assert not temporary.exists()
    finally:
        container.close()


def test_container_quant_research_run_reaches_formal_factor_and_strategy_rows(
    tmp_path: Path,
) -> None:
    from tests.application.test_factor_research import (
        development_panel,
        judge_panel,
        judge_recipe,
        proposal,
    )

    container = Container.for_demo(
        tmp_path / "runtime",
        project_root=Path(__file__).parents[3],
        inline_runs=True,
    )
    candidate = judge_recipe()
    exact = proposal(candidate)
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )
    ledger = container.quant_research.trial_ledger
    assert ledger is not None

    class Exporter:
        def freeze(self, run_id: str, **_kwargs: object) -> ResearchContextArtifact:
            return ResearchContextArtifact(
                id="golden-context",
                checksum="b" * 64,
                relative_path="authorities/container/context/manifest.json",
                manifest={
                    "mode": "live",
                    "created_at": datetime.now(UTC).isoformat(),
                    "strategy_id": "strategy-price-baseline-v2",
                },
                agent_manifest={
                    "schema_version": 1,
                    "mode": "live",
                    "strategy": {
                        "id": "strategy-price-baseline-v2",
                    },
                    "development": {
                        "sources": ["price_volume"],
                        "coverage": {"median": 1.0, "minimum_fold": 1.0},
                    },
                    "trading_reports": [],
                },
            )

    class Harness:
        def run(
            self,
            context: ResearchContextArtifact,
            *,
            question: str,
            max_rounds: int,
            run_id: str,
        ) -> HarnessResult:
            attempt = ledger.reserve(run_id, context.id, 1)
            ledger.record_proposal(attempt.id, exact)
            ledger.complete(attempt.id, verdict="KEEP")
            return HarnessResult(
                campaign_id="campaign-container",
                status="stopped",
                reason="Formal candidate ready",
                rounds_completed=1,
                verdicts={"KEEP": 1, "REVERT": 0, "CRASH": 0},
                report={"conclusion": exact["conclusion"]},
                trials=(
                    {
                        "round": 1,
                        "verdict": "KEEP",
                        "experiment_id": "experiment-container",
                        "attempt_id": attempt.id,
                        "proposal": exact,
                    },
                ),
            )

    class Builder:
        def build(self, *_args: object, agent_visible: bool):  # type: ignore[no-untyped-def]
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    container.quant_research.exporter = Exporter()
    container.quant_research.harness = Harness()
    container.factor_research.panel_builder = Builder()
    try:
        run_id = container.quant_research.create(
            question="Promote the exact Container factor candidate.",
            max_rounds=3,
        )
        container.quant_research.approve(run_id)
        run = container.quant_research.get(run_id)
        assert run is not None and run["state"] == "succeeded"
        assert run["formal_strategy_version_id"] == run["report"]["strategy_version_id"]
        with container.database.session_factory() as session:
            assert session.query(FactorVersionORM).filter_by(created_by_run_id=run_id).count() == 1
            assert session.query(FactorEvaluationORM).count() == 1
            assert (
                session.query(StrategyVersionORM).filter_by(created_by_run_id=run_id).count() == 1
            )
    finally:
        container.close()


def test_container_binds_real_tradingagents_cutoff_query_for_opt_in_context(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    container = Container.for_demo(
        runtime,
        project_root=Path(__file__).parents[3],
        inline_runs=True,
    )
    try:
        eligible = "ai-" + "6" * 32
        future = "ai-" + "7" * 32
        for result_id, ticker in ((eligible, "AAPL"), (future, "NVDA")):
            result_file = runtime / "tradingagents" / "runs" / result_id / "result.json"
            result_file.parent.mkdir(parents=True)
            result_file.write_text(
                json.dumps(
                    {
                        "result_id": result_id,
                        "ticker": ticker,
                        "analysis_date": "2024-01-02",
                        "signal": "Hold",
                        "final_decision": "Development-safe decision",
                        "sections": {},
                        "complete_report": "Development-safe report",
                    }
                )
            )
        with container.database.session_factory.begin() as session:
            for run_id, result_id, completed_at in (
                ("run-eligible", eligible, datetime(2024, 1, 3, 12, tzinfo=UTC)),
                ("run-future", future, datetime(2024, 1, 5, 12, tzinfo=UTC)),
            ):
                session.add(
                    RunORM(
                        id=run_id,
                        kind="ai_single_stock",
                        state="succeeded",
                        progress=1.0,
                        result_id=result_id,
                        error_json=None,
                        completed_at=completed_at,
                        created_at=completed_at,
                        updated_at=completed_at,
                    )
                )

        reports = container.quant_research.exporter.trading_reports(  # type: ignore[attr-defined]
            cutoff=date(2024, 1, 4)
        )

        assert reports == [
            {
                "result_id": eligible,
                "ticker": "AAPL",
                "analysis_date": "2024-01-02",
                "signal": "Hold",
            }
        ]
    finally:
        container.close()
