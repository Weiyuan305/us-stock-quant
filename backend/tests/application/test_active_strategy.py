from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.application.active_strategy import (
    ActiveStrategyResolver,
    ResolvedFactor,
    ResolvedStrategy,
    rebalance_due,
)
from us_stock_quant.domain.factors import score_price_strategy, score_strategy
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    FactorSource,
    StrategyFactor,
    StrategyRecipe,
    canonical_factor_id,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID


def _price_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": ticker,
                "sector": "Technology",
                "momentum_12_1": momentum,
                "momentum_6_1": momentum * 0.8,
                "volatility_63d": volatility,
                "max_drawdown_252d": drawdown,
                "beta_252d": beta,
            }
            for ticker, momentum, volatility, drawdown, beta in (
                ("AAPL", 0.31, 0.18, -0.15, 1.05),
                ("AMZN", 0.20, 0.25, -0.21, 1.20),
                ("JNJ", 0.08, 0.12, -0.08, 0.75),
                ("MSFT", 0.27, 0.16, -0.12, 0.95),
            )
        ]
    )


def _column_recipe(name: str) -> FactorRecipe:
    return FactorRecipe.create(
        name=name,
        family="momentum",
        source_dependencies=(FactorSource.PRICE_VOLUME,),
        expression={"operator": "column", "name": name},
        observation_policy={"as_of": "session_close", "lag_sessions": 1, "missing": None},
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=None,
    )


def _resolved(weights: tuple[float, float]) -> ResolvedStrategy:
    alpha = _column_recipe("alpha")
    beta = _column_recipe("beta")
    alpha_id = canonical_factor_id(alpha)
    beta_id = canonical_factor_id(beta)
    recipe = StrategyRecipe.create(
        factors=(
            StrategyFactor(alpha_id, weights[0], 1),
            StrategyFactor(beta_id, weights[1], 1),
        ),
        target_size=5,
        rebalance_rule="weekly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    return ResolvedStrategy(
        version_id=f"candidate-{int(weights[0] * 10)}-{int(weights[1] * 10)}",
        recipe=recipe,
        lock_version=2,
        factors=(ResolvedFactor(alpha_id, alpha), ResolvedFactor(beta_id, beta)),
    )


def test_resolver_returns_exact_seeded_live_strategy_and_rejects_demo(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    resolver = ActiveStrategyResolver(database)

    resolved = resolver.resolve(DataMode.LIVE)

    assert resolved.version_id == BASELINE_ID
    assert resolved.lock_version == 1
    assert resolved.recipe.target_size == 20
    assert resolved.recipe.rebalance_rule == "monthly"
    assert len(resolved.factors) == 2
    with pytest.raises(Exception, match="LIVE"):
        resolver.resolve(DataMode.DEMO)


def test_seeded_strategy_scoring_is_numerically_compatible_with_price_baseline(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    resolved = ActiveStrategyResolver(database).resolve(DataMode.LIVE)
    frame = _price_frame()

    legacy = score_price_strategy(frame)
    versioned = score_strategy(frame, resolved)

    assert versioned["ticker"].tolist() == legacy["ticker"].tolist()
    assert versioned["rank"].tolist() == list(range(1, len(frame) + 1))
    assert versioned["score"].tolist() == pytest.approx(legacy["score"].tolist())


def test_candidate_factor_weights_change_the_deterministic_ranking() -> None:
    frame = pd.DataFrame(
        {
            "ticker": ["AAA", "BBB", "CCC"],
            "sector": ["A", "B", "C"],
            "alpha": [10.0, 4.0, 1.0],
            "beta": [1.0, 4.0, 10.0],
        }
    )

    alpha_heavy = score_strategy(frame, _resolved((0.9, 0.1)))
    beta_heavy = score_strategy(frame, _resolved((0.1, 0.9)))

    assert alpha_heavy["ticker"].tolist() == ["AAA", "BBB", "CCC"]
    assert beta_heavy["ticker"].tolist() == ["CCC", "BBB", "AAA"]
    assert alpha_heavy["rank"].tolist() == [1, 2, 3]
    assert beta_heavy["rank"].tolist() == [1, 2, 3]


@pytest.mark.parametrize(
    ("rule", "session", "expected"),
    [
        ("weekly", date(2026, 8, 13), False),
        ("weekly", date(2026, 8, 14), True),
        ("biweekly", date(2026, 8, 14), False),
        ("biweekly", date(2026, 8, 21), True),
        ("monthly", date(2026, 8, 28), False),
        ("monthly", date(2026, 8, 31), True),
    ],
)
def test_rebalance_rules_use_exact_xnys_boundaries(
    rule: str, session: date, expected: bool
) -> None:
    assert rebalance_due(session, rule) is expected
