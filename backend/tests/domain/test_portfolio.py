import pytest

from us_stock_quant.domain.models import PortfolioAction
from us_stock_quant.domain.portfolio import PortfolioCandidate, build_target_portfolio


def test_target_portfolio_retains_then_fills_and_enforces_sector_cap() -> None:
    candidates = (
        [PortfolioCandidate(f"TECH{i}", "Technology", rank=i + 1, score=100 - i) for i in range(8)]
        + [
            PortfolioCandidate(f"OTHER{i}", f"Sector {i % 4}", rank=i + 9, score=90 - i)
            for i in range(20)
        ]
        + [PortfolioCandidate("LOW", "Utilities", rank=31, score=10)]
    )
    current = {"TECH0", "TECH6", "LOW", "MISSING"}

    plan = build_target_portfolio(candidates, current)
    positions = {position.ticker: position for position in plan.positions}
    actions = {(item.ticker, item.action) for item in plan.actions}

    assert positions["TECH0"].action is PortfolioAction.RETAIN
    assert positions["TECH6"].action is PortfolioAction.RETAIN
    assert sum(position.sector == "Technology" for position in plan.positions) == 5
    assert len(plan.positions) == 20
    assert all(position.weight == pytest.approx(0.05) for position in plan.positions)
    assert plan.cash_weight == pytest.approx(0.0)
    assert ("LOW", PortfolioAction.REVIEW) in actions
    assert ("MISSING", PortfolioAction.REVIEW) in actions


def test_target_portfolio_leaves_cash_when_candidates_are_insufficient() -> None:
    candidates = [
        PortfolioCandidate("A", "Energy", 1, 90),
        PortfolioCandidate("B", "Health", 2, 80),
    ]

    plan = build_target_portfolio(candidates, set())

    assert [position.action for position in plan.positions] == [
        PortfolioAction.ADD,
        PortfolioAction.ADD,
    ]
    assert plan.cash_weight == pytest.approx(0.90)
    assert sum(position.weight for position in plan.positions) + plan.cash_weight == pytest.approx(
        1.0
    )
