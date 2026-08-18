from __future__ import annotations

from typing import Protocol

import pandas as pd

from us_stock_quant.domain.research_protocol import StrategyRecipe
from us_stock_quant.domain.strategy_backtest import (
    ExecutionScenario,
    PortfolioBacktester,
    PortfolioBacktestEvidenceBundle,
    SimulationBounds,
    StrategyBacktestResult,
)


class PortfolioBacktestEvidenceRepository(Protocol):
    def load(self, context_snapshot_id: str) -> PortfolioBacktestEvidenceBundle: ...


class PortfolioBacktestApplication:
    """Application boundary that resolves evidence from repository authority."""

    def __init__(
        self,
        evidence_repository: PortfolioBacktestEvidenceRepository,
        *,
        backtester: PortfolioBacktester | None = None,
    ) -> None:
        self.evidence_repository = evidence_repository
        self.backtester = backtester or PortfolioBacktester()

    def run(
        self,
        *,
        strategy: StrategyRecipe,
        factor_scores: pd.DataFrame,
        context_snapshot_id: str,
        scenario: ExecutionScenario,
        initial_cash: float,
        simulation_bounds: SimulationBounds | None = None,
    ) -> StrategyBacktestResult:
        evidence = self.evidence_repository.load(context_snapshot_id)
        return self.backtester.run(
            strategy=strategy,
            factor_scores=factor_scores,
            evidence=evidence,
            scenario=scenario,
            initial_cash=initial_cash,
            simulation_bounds=simulation_bounds,
        )
