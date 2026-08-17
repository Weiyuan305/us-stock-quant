from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Protocol

from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    StrategyFactor,
    StrategyRecipe,
    StrategyVersion,
    canonical_factor_id,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import QuantResearchRunORM
from us_stock_quant.infrastructure.research_repositories import (
    ResearchUnitOfWork,
    StrategyVersionFactorRecord,
    StrategyVersionRecord,
)

ALLOWED_PROPOSAL_KEYS = frozenset(
    {"factor_recipes", "factor_weights", "target_size", "rebalance_rule", "conclusion"}
)
_FACTOR_RECIPE_KEYS = frozenset(
    {
        "name",
        "family",
        "source_dependencies",
        "expression",
        "observation_policy",
        "expected_direction",
        "primary_horizon",
        "parent_factor_version_id",
    }
)
_REBALANCE_RULES = frozenset({"weekly", "biweekly", "monthly"})


def _invalid() -> ValueError:
    return ValueError("invalid Agent strategy proposal")


def _strict_text(value: object, *, maximum: int) -> str:
    if type(value) is not str:
        raise _invalid()
    normalized = " ".join(value.split())
    if not normalized or len(normalized) > maximum:
        raise _invalid()
    return normalized


@dataclass(frozen=True, slots=True)
class AgentStrategyProposal:
    factor_recipes: tuple[FactorRecipe, ...]
    factor_weights: Mapping[str, float]
    target_size: int
    rebalance_rule: str
    conclusion: str

    def __post_init__(self) -> None:
        recipes = tuple(self.factor_recipes)
        if not recipes or any(not isinstance(item, FactorRecipe) for item in recipes):
            raise _invalid()
        ids = tuple(canonical_factor_id(item) for item in recipes)
        if len(ids) != len(set(ids)):
            raise _invalid()
        weights = dict(self.factor_weights)
        if set(weights) != set(ids):
            raise _invalid()
        normalized: dict[str, float] = {}
        for factor_id, weight in weights.items():
            if (
                type(factor_id) is not str
                or type(weight) not in {int, float}
                or not math.isfinite(float(weight))
                or not 0 < float(weight) <= 1
            ):
                raise _invalid()
            normalized[factor_id] = float(weight)
        if not math.isclose(sum(normalized.values()), 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise _invalid()
        if type(self.target_size) is not int or not 5 <= self.target_size <= 40:
            raise _invalid()
        if self.rebalance_rule not in _REBALANCE_RULES:
            raise _invalid()
        conclusion = _strict_text(self.conclusion, maximum=4000)
        object.__setattr__(self, "factor_recipes", recipes)
        object.__setattr__(self, "factor_weights", MappingProxyType(normalized))
        object.__setattr__(self, "conclusion", conclusion)

    def to_json(self) -> dict[str, object]:
        return {
            "factor_recipes": [item.to_json() for item in self.factor_recipes],
            "factor_weights": dict(self.factor_weights),
            "target_size": self.target_size,
            "rebalance_rule": self.rebalance_rule,
            "conclusion": self.conclusion,
        }


def decode_agent_proposal(value: object) -> AgentStrategyProposal:
    try:
        if not isinstance(value, Mapping) or set(value) != ALLOWED_PROPOSAL_KEYS:
            raise _invalid()
        raw_recipes = value["factor_recipes"]
        raw_weights = value["factor_weights"]
        if (
            not isinstance(raw_recipes, (tuple, list))
            or not raw_recipes
            or len(raw_recipes) > 32
            or not isinstance(raw_weights, Mapping)
        ):
            raise _invalid()
        recipes: list[FactorRecipe] = []
        for item in raw_recipes:
            if not isinstance(item, Mapping) or set(item) != _FACTOR_RECIPE_KEYS:
                raise _invalid()
            recipes.append(FactorRecipe.from_json(item))
        return AgentStrategyProposal(
            factor_recipes=tuple(recipes),
            factor_weights=raw_weights,  # type: ignore[arg-type]
            target_size=value["target_size"],  # type: ignore[arg-type]
            rebalance_rule=value["rebalance_rule"],  # type: ignore[arg-type]
            conclusion=value["conclusion"],  # type: ignore[arg-type]
        )
    except (KeyError, TypeError, ValueError):
        raise _invalid() from None


class StrategyCatalog(Protocol):
    def require_parent(self, version_id: str) -> None: ...

    def require_qualified_factor(self, version_id: str): ...  # type: ignore[no-untyped-def]

    def save(
        self,
        version: StrategyVersion,
        factors: Sequence[StrategyVersionFactorRecord],
    ) -> None: ...


class _DatabaseStrategyCatalog:
    def __init__(self, database: Database) -> None:
        self.database = database

    def require_parent(self, version_id: str) -> None:
        with ResearchUnitOfWork(self.database) as unit:
            if unit.strategies.get_detail(version_id) is None:
                raise ValueError("parent strategy version is unavailable")

    def require_qualified_factor(self, version_id: str):  # type: ignore[no-untyped-def]
        with ResearchUnitOfWork(self.database) as unit:
            detail = unit.factors.get_detail(version_id)
        if detail is None or not any(item.verdict == "qualified" for item in detail.evaluations):
            raise ValueError("strategy factors must be formally qualified")
        return detail.domain

    def save(
        self,
        version: StrategyVersion,
        factors: Sequence[StrategyVersionFactorRecord],
    ) -> None:
        with self.database.session_factory() as session:
            run = (
                None
                if version.created_by_run_id is None
                else session.get(QuantResearchRunORM, version.created_by_run_id)
            )
            if run is None or run.mode != "live":
                raise ValueError("strategy creator must be a LIVE research run")
        record = StrategyVersionRecord(
            id=version.id,
            parent_version_id=version.parent_version_id,
            target_size=version.recipe.target_size,
            rebalance_rule=version.recipe.rebalance_rule,
            hard_risk_policy_id=version.recipe.hard_risk_policy_id,
            created_by_run_id=version.created_by_run_id,
            content_checksum=version.content_checksum,
            created_at=version.created_at,
        )
        with ResearchUnitOfWork(self.database) as unit:
            unit.strategies.add_version(record, factors)
            unit.commit()


class StrategyCompiler:
    def __init__(
        self,
        catalog: StrategyCatalog | Database,
        *,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.catalog: StrategyCatalog = (
            _DatabaseStrategyCatalog(catalog) if isinstance(catalog, Database) else catalog
        )
        self.clock = clock

    def compile(
        self,
        parent_version_id: str,
        proposal: object,
        run_id: str,
    ) -> StrategyVersion:
        if type(parent_version_id) is not str or not parent_version_id.strip():
            raise ValueError("parent strategy version is required")
        if type(run_id) is not str or not run_id.strip():
            raise ValueError("research run id is required")
        decoded = decode_agent_proposal(proposal)
        self.catalog.require_parent(parent_version_id)
        factors: list[StrategyFactor] = []
        for proposed_recipe in decoded.factor_recipes:
            factor_id = canonical_factor_id(proposed_recipe)
            qualified = self.catalog.require_qualified_factor(factor_id)
            if qualified.recipe != proposed_recipe:
                raise ValueError("qualified factor recipe identity changed")
            factors.append(
                StrategyFactor(
                    factor_id,
                    decoded.factor_weights[factor_id],
                    proposed_recipe.expected_direction,
                )
            )
        recipe = StrategyRecipe.create(
            factors=tuple(factors),
            target_size=decoded.target_size,
            rebalance_rule=decoded.rebalance_rule,
            hard_risk_policy_id="northstar-hard-risk-v1",
        )
        version_id = canonical_strategy_id(parent_version_id, recipe)
        version = StrategyVersion(
            id=version_id,
            parent_version_id=parent_version_id,
            recipe=recipe,
            created_by_run_id=run_id,
            content_checksum=canonical_strategy_content_checksum(recipe),
            created_at=self.clock(),
        )
        records = tuple(
            StrategyVersionFactorRecord(
                id=None,
                strategy_version_id=version_id,
                factor_version_id=item.factor_version_id,
                weight=item.weight,
                direction=item.direction,
                transform_json={"operator": "identity"},
                missing_policy_json={"missing": None},
            )
            for item in recipe.factors
        )
        self.catalog.save(version, records)
        return version


__all__ = [
    "ALLOWED_PROPOSAL_KEYS",
    "AgentStrategyProposal",
    "StrategyCompiler",
    "decode_agent_proposal",
]
