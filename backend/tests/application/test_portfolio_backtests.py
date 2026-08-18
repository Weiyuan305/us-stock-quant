from __future__ import annotations

from datetime import UTC, date, datetime
from inspect import signature

import pandas as pd

from tests.support.backtest_evidence import InMemoryPortfolioBacktestEvidenceRepository
from us_stock_quant.application.portfolio_backtests import PortfolioBacktestApplication
from us_stock_quant.domain.research_protocol import StrategyFactor, StrategyRecipe
from us_stock_quant.domain.strategy_backtest import ExecutionScenario


class RecordingEvidenceRepository:
    def __init__(self) -> None:
        sessions = (date(2026, 7, 2), date(2026, 7, 6))
        bars = pd.DataFrame(
            [
                {
                    "session": session,
                    "ticker": ticker,
                    "open": 100.0,
                    "close": 100.0,
                    "volume": 1_000_000.0,
                }
                for session in sessions
                for ticker in tuple("ABCDE")
            ]
        )
        self.bundle = InMemoryPortfolioBacktestEvidenceRepository(
            bars=bars,
            membership={session: set("ABCDE") for session in sessions},
            benchmarks={"SPY": pd.Series((100.0, 101.0), index=pd.Index(sessions, name="session"))},
            corporate_action_status="unavailable",
        ).load()
        self.requested: list[str] = []

    def load(self, context_snapshot_id: str):  # type: ignore[no-untyped-def]
        self.requested.append(context_snapshot_id)
        return self.bundle


def test_application_loads_repository_evidence_by_context_id() -> None:
    repository = RecordingEvidenceRepository()
    application = PortfolioBacktestApplication(repository)
    strategy = StrategyRecipe.create(
        factors=(StrategyFactor("quality", 1.0, 1),),
        target_size=5,
        rebalance_rule="weekly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    scores = pd.DataFrame(
        [
            {
                "session": date(2026, 7, 2),
                "ticker": ticker,
                "available_at": datetime(2026, 7, 2, 20, tzinfo=UTC),
                "quality": 1.0,
            }
            for ticker in tuple("ABCDE")
        ]
    )

    result = application.run(
        strategy=strategy,
        factor_scores=scores,
        context_snapshot_id="context-live-1",
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
    )

    assert repository.requested == ["context-live-1"]
    assert result.status == "unavailable"
    assert result.reason_code == "corporate_action_evidence_unavailable"


def test_application_public_api_cannot_accept_raw_or_prebuilt_evidence() -> None:
    parameters = signature(PortfolioBacktestApplication.run).parameters

    assert "context_snapshot_id" in parameters
    assert "evidence" not in parameters
    assert "bars" not in parameters
    assert "verify" not in parameters
