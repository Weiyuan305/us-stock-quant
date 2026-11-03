from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    FactorSource,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum


class FactorDiscoveryState(StrEnum):
    REGISTERED = "registered"
    DEVELOPMENT_RUNNING = "development_running"
    DEVELOPMENT_COMPLETED = "development_completed"
    JUDGE_LOCKED = "judge_locked"
    QUALIFIED = "qualified"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    FAILED = "failed"


_OBSERVATION_POLICY = {"as_of": "session_close", "lag_sessions": 1, "missing": None}


def _column(name: str) -> dict[str, object]:
    return {"operator": "column", "name": name}


def _winsorized(input_: dict[str, object]) -> dict[str, object]:
    return {"operator": "winsorize", "input": input_, "lower": 0.01, "upper": 0.99}


def _zscore(input_: dict[str, object]) -> dict[str, object]:
    return {"operator": "zscore", "input": input_}


def _standardized(input_: dict[str, object]) -> dict[str, object]:
    return _zscore(_winsorized(input_))


def _recipe(
    name: str,
    family: str,
    sources: tuple[FactorSource, ...],
    expression: dict[str, object],
    *,
    horizon: int = 20,
) -> FactorRecipe:
    return FactorRecipe.create(
        name=name,
        family=family,
        source_dependencies=sources,
        expression=expression,
        observation_policy=_OBSERVATION_POLICY,
        expected_direction=1,
        primary_horizon=horizon,
        parent_factor_version_id=None,
    )


@dataclass(frozen=True, slots=True)
class DiscoveryCandidateTemplate:
    order: int
    recipe: FactorRecipe
    factor_id: str

    @classmethod
    def create(cls, order: int, recipe: FactorRecipe) -> DiscoveryCandidateTemplate:
        if type(order) is not int or not 1 <= order <= 10:
            raise ValueError("discovery candidate order is invalid")
        if not isinstance(recipe, FactorRecipe):
            raise ValueError("discovery candidate recipe is invalid")
        return cls(order, recipe, canonical_factor_id(recipe))

    def to_json(self) -> dict[str, object]:
        return {"order": self.order, "factor_id": self.factor_id, "recipe": self.recipe.to_json()}


@dataclass(frozen=True, slots=True)
class FactorDiscoveryTemplate:
    id: str
    version: int
    candidates: tuple[DiscoveryCandidateTemplate, ...]
    checksum: str

    @classmethod
    def create(
        cls,
        template_id: str,
        version: int,
        candidates: tuple[DiscoveryCandidateTemplate, ...],
    ) -> FactorDiscoveryTemplate:
        if template_id != "northstar-public-evidence-ten-v1" or version != 1:
            raise ValueError("factor discovery template identity is invalid")
        if (
            len(candidates) != 10
            or tuple(item.order for item in candidates) != tuple(range(1, 11))
            or len({item.factor_id for item in candidates}) != 10
        ):
            raise ValueError("factor discovery template candidates are invalid")
        provisional = cls(template_id, version, candidates, "")
        return cls(
            template_id,
            version,
            candidates,
            canonical_checksum(provisional.to_json(include_checksum=False)),
        )

    def to_json(self, *, include_checksum: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "id": self.id,
            "version": self.version,
            "candidates": [candidate.to_json() for candidate in self.candidates],
        }
        if include_checksum:
            value["checksum"] = self.checksum
        return value


def _candidates() -> tuple[DiscoveryCandidateTemplate, ...]:
    recipes = (
        _recipe(
            "12-1 月动量",
            "momentum",
            (FactorSource.PRICE_VOLUME,),
            _standardized(_column("momentum_12_1")),
        ),
        _recipe(
            "6-1 月动量",
            "momentum",
            (FactorSource.PRICE_VOLUME,),
            _standardized(_column("momentum_6_1")),
        ),
        _recipe(
            "20 日短期反转",
            "reversal",
            (FactorSource.PRICE_VOLUME,),
            {
                "operator": "negate",
                "input": _standardized(
                    {
                        "operator": "return",
                        "input": _column("adjusted_close"),
                        "period": 20,
                    }
                ),
            },
            horizon=5,
        ),
        _recipe(
            "63 日低波动",
            "defensive",
            (FactorSource.PRICE_VOLUME,),
            {"operator": "negate", "input": _standardized(_column("volatility_63d"))},
        ),
        _recipe(
            "252 日低绝对 Beta",
            "defensive",
            (FactorSource.PRICE_VOLUME, FactorSource.MARKET),
            _standardized(_column("beta_252d_score")),
        ),
        _recipe(
            "波动调整 12-1 动量",
            "momentum",
            (FactorSource.PRICE_VOLUME,),
            _standardized(
                {
                    "operator": "ratio",
                    "left": _column("momentum_12_1"),
                    "right": _column("volatility_63d"),
                }
            ),
        ),
        _recipe(
            "盈利质量",
            "quality",
            (FactorSource.SEC,),
            _standardized(_column("sec_quality")),
        ),
        _recipe(
            "资产负债质量",
            "quality",
            (FactorSource.SEC,),
            _standardized(_column("sec_balance_quality")),
        ),
        _recipe(
            "盈利收益率",
            "value",
            (FactorSource.SEC, FactorSource.PRICE_VOLUME),
            _standardized(_column("sec_earnings_yield")),
        ),
        _recipe(
            "自由现金流收益率",
            "value",
            (FactorSource.SEC, FactorSource.PRICE_VOLUME),
            _standardized(_column("sec_fcf_yield")),
        ),
    )
    return tuple(
        DiscoveryCandidateTemplate.create(index, recipe)
        for index, recipe in enumerate(recipes, start=1)
    )


PUBLIC_EVIDENCE_TEN_V1 = FactorDiscoveryTemplate.create(
    "northstar-public-evidence-ten-v1",
    1,
    _candidates(),
)


def public_evidence_ten_v1() -> FactorDiscoveryTemplate:
    return PUBLIC_EVIDENCE_TEN_V1


__all__ = [
    "DiscoveryCandidateTemplate",
    "FactorDiscoveryState",
    "FactorDiscoveryTemplate",
    "PUBLIC_EVIDENCE_TEN_V1",
    "public_evidence_ten_v1",
]
