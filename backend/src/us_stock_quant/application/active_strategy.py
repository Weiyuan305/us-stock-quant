from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.errors import ModeMismatchError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    StrategyRecipe,
    canonical_factor_id,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.repositories import ResearchUnitOfWork


@dataclass(frozen=True, slots=True)
class ResolvedFactor:
    version_id: str
    recipe: FactorRecipe

    def __post_init__(self) -> None:
        if not isinstance(self.recipe, FactorRecipe):
            raise ValueError("resolved factor recipe is invalid")
        if self.version_id != canonical_factor_id(self.recipe):
            raise ValueError("resolved factor identity is not canonical")


@dataclass(frozen=True, slots=True)
class ResolvedStrategy:
    version_id: str
    recipe: StrategyRecipe
    lock_version: int
    factors: tuple[ResolvedFactor, ...]

    def __post_init__(self) -> None:
        if type(self.version_id) is not str or not self.version_id.strip():
            raise ValueError("resolved strategy version id is required")
        if not isinstance(self.recipe, StrategyRecipe):
            raise ValueError("resolved strategy recipe is invalid")
        if type(self.lock_version) is not int or self.lock_version < 1:
            raise ValueError("resolved strategy lock version is invalid")
        factors = tuple(self.factors)
        expected = tuple(item.factor_version_id for item in self.recipe.factors)
        actual = tuple(sorted(item.version_id for item in factors))
        if actual != expected or len(actual) != len(set(actual)):
            raise ValueError("resolved factors do not match the strategy recipe")
        by_id = {item.version_id: item for item in factors}
        for link in self.recipe.factors:
            if by_id[link.factor_version_id].recipe.expected_direction != link.direction:
                raise ValueError("resolved factor direction does not match the strategy recipe")
        object.__setattr__(self, "version_id", self.version_id.strip())
        object.__setattr__(self, "factors", tuple(by_id[version_id] for version_id in expected))


class ActiveStrategyResolver:
    def __init__(self, database: Database) -> None:
        self.database = database

    def resolve(self, mode: DataMode = DataMode.LIVE) -> ResolvedStrategy:
        if mode is not DataMode.LIVE:
            raise ModeMismatchError("Formal strategies exist only in LIVE mode.")
        with ResearchUnitOfWork(self.database) as unit:
            active = unit.activations.get_active(mode)
            if active is None:
                raise LookupError("active LIVE strategy is unavailable")
            return self._resolve(unit, active.strategy_version_id, active.lock_version)

    def resolve_version(self, strategy_version_id: str, *, lock_version: int) -> ResolvedStrategy:
        if type(strategy_version_id) is not str or not strategy_version_id.strip():
            raise ValueError("strategy version id is required")
        if type(lock_version) is not int or lock_version < 1:
            raise ValueError("strategy lock version is invalid")
        with ResearchUnitOfWork(self.database) as unit:
            return self._resolve(unit, strategy_version_id.strip(), lock_version)

    @staticmethod
    def _resolve(
        unit: ResearchUnitOfWork,
        strategy_version_id: str,
        lock_version: int,
    ) -> ResolvedStrategy:
        detail = unit.strategies.get_detail(strategy_version_id)
        if detail is None:
            raise LookupError("LIVE strategy version is unavailable")
        resolved_factors: list[ResolvedFactor] = []
        for link in detail.domain.factors:
            factor = unit.factors.get_detail(link.factor_version_id)
            if factor is None:
                raise LookupError("LIVE factor version is unavailable")
            resolved_factors.append(ResolvedFactor(link.factor_version_id, factor.domain.recipe))
        return ResolvedStrategy(
            version_id=detail.version.id,
            recipe=detail.domain,
            lock_version=lock_version,
            factors=tuple(resolved_factors),
        )


def rebalance_due(session: date, rule: str) -> bool:
    if type(session) is not date:
        raise ValueError("rebalance session must be a date")
    if rule not in {"weekly", "biweekly", "monthly"}:
        raise ValueError("rebalance rule is invalid")
    calendar = TradingCalendar()
    if not calendar.is_session(session):
        raise ValueError("rebalance session must be an XNYS session")
    following = calendar.next_session(session)
    if rule == "monthly":
        return following.month != session.month
    week_ends = following.isocalendar()[:2] != session.isocalendar()[:2]
    if not week_ends:
        return False
    if rule == "weekly":
        return True
    return session.isocalendar().week % 2 == 0


__all__ = [
    "ActiveStrategyResolver",
    "ResolvedFactor",
    "ResolvedStrategy",
    "rebalance_due",
]
