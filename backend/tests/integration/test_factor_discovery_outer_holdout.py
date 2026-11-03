from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from us_stock_quant.application.factor_discovery import FactorDiscoveryService
from us_stock_quant.application.factor_research import AgentTrialLedger, FactorResearchService
from us_stock_quant.application.point_in_time import (
    CoverageReport,
    PanelView,
    ResearchPanel,
    _agent_policy,
    _coverage_identity,
    _frame_checksum,
    _frame_schema,
)
from us_stock_quant.application.strategy_backtests import (
    DatabaseStrategyBacktestInputAuthority,
)
from us_stock_quant.application.strategy_compiler import StrategyCompiler
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.factor_discovery import public_evidence_ten_v1
from us_stock_quant.domain.research_protocol import FACTOR_PROMOTION_V1, FactorRecipe, FactorSource
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore

NOW = datetime(2026, 9, 3, 15, tzinfo=UTC)


def _next_sessions(start: date, count: int) -> tuple[date, ...]:
    calendar = TradingCalendar()
    values = []
    cursor = start
    for _ in range(count):
        cursor = calendar.next_session(cursor)
        values.append(cursor)
    return tuple(values)


class _ThreeLayerPanelBuilder:
    def __init__(self, database: Database, context_id: str, context_checksum: str) -> None:
        self.database = database
        self.context_id = context_id
        self.context_checksum = context_checksum
        fixture = pd.read_parquet(
            Path(__file__).parents[1] / "fixtures" / "factor_judge_panel.parquet"
        )
        source_sessions = tuple(sorted(fixture["session"].unique()))
        self.development = source_sessions[: FACTOR_PROMOTION_V1.minimum_price_market_sessions]
        factor_end = len(self.development) + FACTOR_PROMOTION_V1.holdout_sessions
        self.factor_holdout = source_sessions[len(self.development) : factor_end]
        remaining = source_sessions[factor_end:]
        self.embargo = remaining + _next_sessions(
            remaining[-1], FACTOR_PROMOTION_V1.purge_sessions - len(remaining)
        )
        self.strategy_holdout = _next_sessions(
            self.embargo[-1], FACTOR_PROMOTION_V1.strategy_holdout_sessions
        )

        usable = fixture.loc[
            fixture["session"].isin(self.development + self.factor_holdout),
            [
                "session",
                "ticker",
                "adjusted_close",
                "signal",
                "industry",
                "market_cap",
                "beta_252d",
            ],
        ].copy()
        rng = np.random.default_rng(20260903)
        latent = usable["signal"].to_numpy(dtype=float)
        # Each synthetic candidate is independently noisy but is based only on
        # the fixture's decision-time momentum signal.  The noise is scaled to
        # keep candidates useful without making their cross-sectional ranks
        # redundant under the Judge's 0.85 correlation ceiling.
        signals = [latent + rng.normal(0.0, 0.006, size=len(usable)) for _ in range(10)]
        # Exercise the frozen short-reversal recipe with an independently noisy
        # positive synthetic signal instead of letting one intentionally extreme
        # losing path dominate the batch-wide deflated-Sharpe dispersion.  The
        # recurrence makes ``-return(adjusted_close, 20)`` equal the target at
        # every evaluable row; forward returns remain independent Judge outcomes.
        reversal_target = latent + rng.normal(0.0, 0.015, size=len(usable))
        synthetic_prices = pd.Series(index=usable.index, dtype=float)
        for _, group in usable.groupby("ticker", sort=False):
            ordered = group.sort_values("session").index.to_list()
            prices = [100.0] * len(ordered)
            for position in range(20, len(ordered)):
                prices[position] = prices[position - 20] * (
                    1.0 - reversal_target[ordered[position]]
                )
            synthetic_prices.loc[ordered] = prices
        usable["adjusted_close"] = synthetic_prices
        usable["momentum_12_1"] = signals[0]
        usable["momentum_6_1"] = signals[1]
        usable["momentum_20d"] = signals[2]
        usable["volatility_63d"] = 10.0 - signals[3]
        usable["volatility_63d_score"] = signals[3]
        usable["max_drawdown_252d_score"] = signals[5]
        usable["beta_252d_score"] = signals[4]
        usable["sec_quality"] = signals[6]
        usable["sec_balance_quality"] = signals[7]
        usable["sec_earnings_yield"] = signals[8]
        usable["sec_fcf_yield"] = signals[9]
        calendar = TradingCalendar()
        usable["decision_at"] = usable["session"].map(calendar.session_close)

        outer_source = usable.loc[usable["session"].isin(self.factor_holdout)].copy()
        replacements = dict(zip(self.factor_holdout, self.strategy_holdout, strict=True))
        outer_source["session"] = outer_source["session"].map(replacements)
        outer_source["decision_at"] = outer_source["session"].map(calendar.session_close)
        self.features = (
            pd.concat([usable, outer_source], ignore_index=True)
            .sort_values(["session", "ticker"])
            .reset_index(drop=True)
        )
        self.forward_returns = fixture.loc[
            fixture["session"].isin(self.development + self.factor_holdout),
            [
                "session",
                "ticker",
                *[
                    name
                    for horizon in (1, 5, 20, 60)
                    for name in (
                        f"forward_return_{horizon}d",
                        f"outcome_session_{horizon}d",
                    )
                ],
            ],
        ].copy()

    def _coverage(self, recipe: FactorRecipe) -> CoverageReport:
        sources = tuple(item.value for item in recipe.source_dependencies)
        return CoverageReport(
            applicable_sources=sources,
            price_market_sessions=(
                len(self.development)
                if FactorSource.PRICE_VOLUME in recipe.source_dependencies
                or FactorSource.MARKET in recipe.source_dependencies
                else None
            ),
            sec_quarters=(24 if FactorSource.SEC in recipe.source_dependencies else None),
            news_sessions=None,
            news_clusters=None,
            median_coverage=1.0,
            fold_coverages=(1.0, 1.0, 1.0, 1.0, 1.0),
            minimum_fold_coverage=1.0,
            source_qualified={item: True for item in sources},
            missing_by_feature={},
            qualified=True,
        )

    def build(
        self,
        factor_version_id: str,
        context_snapshot_id: str,
        *,
        view: PanelView,
    ) -> ResearchPanel:
        assert context_snapshot_id == self.context_id
        with self.database.session_factory() as session:
            row = session.get(FactorVersionORM, factor_version_id)
            assert row is not None
            recipe = FactorRecipe.from_json(
                {
                    "name": row.name,
                    "family": row.family,
                    "source_dependencies": row.source_dependencies_json,
                    "expression": row.expression_json,
                    "observation_policy": row.observation_policy_json,
                    "expected_direction": row.expected_direction,
                    "primary_horizon": row.primary_horizon,
                    "parent_factor_version_id": row.parent_factor_version_id,
                }
            )
            code_checksum = row.code_checksum
        coverage = self._coverage(recipe)
        agent_visible = view is PanelView.AGENT
        sessions = {
            PanelView.AGENT: self.development,
            PanelView.FACTOR_JUDGE: self.development + self.factor_holdout,
            PanelView.STRATEGY_BACKTEST: (
                self.development + self.factor_holdout + self.strategy_holdout
            ),
        }[view]
        features = self.features.loc[self.features["session"].isin(sessions)].reset_index(drop=True)
        universe = features[["session", "ticker"]].copy()
        forward = self.forward_returns.copy()
        if agent_visible:
            first_holdout = self.factor_holdout[0]
            forward = forward.loc[
                forward["session"].isin(self.development)
                & forward["outcome_session_60d"].lt(first_holdout)
            ].reset_index(drop=True)
        partitions: dict[str, object] = {
            "development_sessions": [item.isoformat() for item in self.development]
        }
        holdout: tuple[date, ...] = ()
        embargo: tuple[date, ...] = ()
        outer: tuple[date, ...] = ()
        if not agent_visible:
            holdout = self.factor_holdout
            embargo = self.embargo
            partitions["holdout_sessions"] = [item.isoformat() for item in holdout]
            partitions["factor_to_strategy_embargo_sessions"] = [
                item.isoformat() for item in embargo
            ]
            if view is PanelView.STRATEGY_BACKTEST:
                outer = self.strategy_holdout
                partitions["strategy_holdout_sessions"] = [item.isoformat() for item in outer]
        manifest = {
            "schema_version": 2,
            "factor_version_id": factor_version_id,
            "factor_code_checksum": code_checksum,
            "context_snapshot_id": context_snapshot_id,
            "mode": "live",
            "agent_visible": agent_visible,
            "view": view.value,
            "policy": _agent_policy() if agent_visible else asdict(FACTOR_PROMOTION_V1),
            "partitions": partitions,
            "coverage": _coverage_identity(coverage),
            "outputs": {
                "features": {
                    "sha256": _frame_checksum(features),
                    "schema": _frame_schema(features),
                },
                "forward_returns": {
                    "sha256": _frame_checksum(forward),
                    "schema": _frame_schema(forward),
                },
                "universe": {
                    "sha256": _frame_checksum(universe),
                    "schema": _frame_schema(universe),
                },
            },
        }
        if not agent_visible:
            manifest["context_checksum"] = self.context_checksum
            manifest["inputs"] = {}
        return ResearchPanel(
            factor_version_id=factor_version_id,
            context_snapshot_id=context_snapshot_id,
            features=features,
            forward_returns=forward,
            universe=universe,
            coverage=coverage,
            manifest_checksum=canonical_checksum(manifest),
            development_sessions=self.development,
            holdout_sessions=holdout,
            factor_to_strategy_embargo_sessions=embargo,
            strategy_holdout_sessions=outer,
            manifest=manifest,
        )


def test_qualified_discovery_blend_loads_exact_independent_outer_holdout(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    artifacts = ResearchArtifactStore(tmp_path / "artifacts")
    run_id = "ten-factor-integration-run"
    context_id = "ten-factor-integration-context"
    context_identity = {
        "schema_version": 3,
        "mode": "live",
        "strategy_id": BASELINE_ID,
        "snapshot_id": "ten-factor-integration-snapshot",
    }
    context_checksum = canonical_checksum(context_identity)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question="Run fixed ten-factor public evidence discovery.",
                max_rounds=15,
                include_trading_reports=False,
                state="running",
                current_node="factor_discovery",
                completed_rounds=0,
                runtime_round_offset=0,
                formal_state="pending",
                context_id=context_id,
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id=context_id,
                run_id=run_id,
                checksum=context_checksum,
                relative_path="authorities/ten-factor-integration/context/manifest.json",
                manifest_json={**context_identity, "context_checksum": context_checksum},
                created_at=NOW,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: NOW)
    builder = _ThreeLayerPanelBuilder(database, context_id, context_checksum)
    research = FactorResearchService(
        database,
        panel_builder=builder,
        artifact_store=artifacts,
        trial_ledger=ledger,
        clock=lambda: NOW,
    )
    service = FactorDiscoveryService(
        database,
        factor_research=research,
        trial_ledger=ledger,
        context_factory=lambda: (run_id, context_id),
        strategy_compiler=StrategyCompiler(database, artifact_store=artifacts, clock=lambda: NOW),
        lifecycle=None,
        clock=lambda: NOW,
    )
    try:
        with database.session_factory() as session:
            active = session.get(ActiveStrategyORM, "live")
            assert active is not None
            active_before = (active.strategy_version_id, active.lock_version)
        batch = service.create(
            public_evidence_ten_v1().id,
            idempotency_key="ten-factor-integration-request",
        )
        completed = service.run(batch.id)

        assert completed.state == "completed"
        assert completed.counts["failed"] == 0
        assert completed.blend is not None
        assert completed.blend["state"] == "created"
        assert completed.challenger_strategy_version_id is not None
        authority = DatabaseStrategyBacktestInputAuthority(database, builder, artifacts)
        reservation = authority.reserve_inputs(
            completed.challenger_strategy_version_id,
            completed.context_snapshot_id,
        )
        inputs = authority.load(
            completed.challenger_strategy_version_id,
            completed.context_snapshot_id,
        )

        assert reservation.strategy_version_id == inputs.strategy_version_id
        assert len(inputs.development_sessions) == (
            FACTOR_PROMOTION_V1.minimum_price_market_sessions + FACTOR_PROMOTION_V1.holdout_sessions
        )
        assert len(inputs.holdout_sessions) == FACTOR_PROMOTION_V1.strategy_holdout_sessions
        assert set(inputs.development_sessions).isdisjoint(inputs.holdout_sessions)
        with database.session_factory() as session:
            active_after = session.get(ActiveStrategyORM, "live")
            assert active_after is not None
            assert (active_after.strategy_version_id, active_after.lock_version) == active_before
    finally:
        database.engine.dispose()
