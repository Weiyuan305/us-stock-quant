from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from us_stock_quant.domain.errors import DomainValidationError
from us_stock_quant.domain.models import PortfolioAction

TARGET_POSITION_COUNT = 20
TARGET_RETAIN_RANK = 30
TARGET_POSITION_WEIGHT = 0.05
TARGET_SECTOR_POSITION_LIMIT = 5


@dataclass(frozen=True, slots=True)
class PortfolioCandidate:
    ticker: str
    sector: str
    rank: int
    score: float
    eligible: bool = True


@dataclass(frozen=True, slots=True)
class TargetPosition:
    ticker: str
    sector: str
    weight: float
    action: PortfolioAction
    rank: int
    score: float


@dataclass(frozen=True, slots=True)
class PortfolioActionItem:
    ticker: str
    action: PortfolioAction
    reason: str


@dataclass(frozen=True, slots=True)
class PortfolioPlan:
    positions: tuple[TargetPosition, ...]
    actions: tuple[PortfolioActionItem, ...]
    cash_weight: float


def build_target_portfolio(
    candidates: list[PortfolioCandidate],
    current_tickers: set[str],
    *,
    target_size: int = TARGET_POSITION_COUNT,
    retain_rank: int = TARGET_RETAIN_RANK,
    position_weight: float = TARGET_POSITION_WEIGHT,
    sector_limit: int = TARGET_SECTOR_POSITION_LIMIT,
) -> PortfolioPlan:
    if target_size * position_weight > 1.0 + 1e-12:
        raise DomainValidationError("target weights would require leverage")

    ordered = sorted(
        (candidate for candidate in candidates if candidate.eligible),
        key=lambda candidate: (-candidate.score, candidate.rank, candidate.ticker),
    )
    selected: list[TargetPosition] = []
    selected_tickers: set[str] = set()
    sectors: Counter[str] = Counter()

    def add(candidate: PortfolioCandidate, action: PortfolioAction) -> None:
        selected.append(
            TargetPosition(
                ticker=candidate.ticker,
                sector=candidate.sector,
                weight=position_weight,
                action=action,
                rank=candidate.rank,
                score=candidate.score,
            )
        )
        selected_tickers.add(candidate.ticker)
        sectors[candidate.sector] += 1

    for candidate in ordered:
        if candidate.ticker not in current_tickers or candidate.rank > retain_rank:
            continue
        if len(selected) >= target_size or sectors[candidate.sector] >= sector_limit:
            continue
        add(candidate, PortfolioAction.RETAIN)

    for candidate in sorted(ordered, key=lambda item: (item.rank, -item.score, item.ticker)):
        if len(selected) >= target_size:
            break
        if candidate.ticker in selected_tickers or sectors[candidate.sector] >= sector_limit:
            continue
        action = (
            PortfolioAction.RETAIN if candidate.ticker in current_tickers else PortfolioAction.ADD
        )
        add(candidate, action)

    actions = [
        PortfolioActionItem(
            position.ticker,
            position.action,
            "rank and sector constraints satisfied",
        )
        for position in selected
    ]
    for ticker in sorted(current_tickers - selected_tickers):
        actions.append(
            PortfolioActionItem(
                ticker,
                PortfolioAction.REVIEW,
                "not included in the constrained target portfolio",
            )
        )

    cash_weight = round(1.0 - sum(position.weight for position in selected), 12)
    if cash_weight < -1e-12:
        raise DomainValidationError("target weights exceed 100%")
    if cash_weight > 1e-12:
        actions.append(
            PortfolioActionItem(
                "CASH",
                PortfolioAction.CASH,
                "candidate or sector constraints left capacity unfilled",
            )
        )
    return PortfolioPlan(tuple(selected), tuple(actions), max(0.0, cash_weight))
