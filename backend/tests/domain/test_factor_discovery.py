from dataclasses import FrozenInstanceError, replace

import pytest

from us_stock_quant.domain.factor_discovery import (
    PUBLIC_EVIDENCE_TEN_V1,
    DiscoveryCandidateTemplate,
    public_evidence_ten_v1,
)
from us_stock_quant.domain.research_protocol import FactorSource
from us_stock_quant.domain.signals import canonical_checksum


def test_public_evidence_template_freezes_ten_unique_canonical_candidates() -> None:
    template = public_evidence_ten_v1()

    assert template is PUBLIC_EVIDENCE_TEN_V1
    assert template.id == "northstar-public-evidence-ten-v1"
    assert template.version == 1
    assert len(template.candidates) == 10
    assert [candidate.order for candidate in template.candidates] == list(range(1, 11))
    assert len({candidate.factor_id for candidate in template.candidates}) == 10
    assert template.checksum == canonical_checksum(template.to_json(include_checksum=False))

    expected = [
        ("12-1 月动量", "momentum", (FactorSource.PRICE_VOLUME,), 20),
        ("6-1 月动量", "momentum", (FactorSource.PRICE_VOLUME,), 20),
        ("20 日短期反转", "reversal", (FactorSource.PRICE_VOLUME,), 5),
        ("63 日低波动", "defensive", (FactorSource.PRICE_VOLUME,), 20),
        (
            "252 日低绝对 Beta",
            "defensive",
            (FactorSource.PRICE_VOLUME, FactorSource.MARKET),
            20,
        ),
        ("波动调整 12-1 动量", "momentum", (FactorSource.PRICE_VOLUME,), 20),
        ("盈利质量", "quality", (FactorSource.SEC,), 20),
        ("资产负债质量", "quality", (FactorSource.SEC,), 20),
        ("盈利收益率", "value", (FactorSource.SEC, FactorSource.PRICE_VOLUME), 20),
        ("自由现金流收益率", "value", (FactorSource.SEC, FactorSource.PRICE_VOLUME), 20),
    ]
    assert [
        (
            item.recipe.name,
            item.recipe.family,
            item.recipe.source_dependencies,
            item.recipe.primary_horizon,
        )
        for item in template.candidates
    ] == expected
    assert all(item.recipe.expected_direction == 1 for item in template.candidates)
    assert all(
        item.recipe.observation_policy
        == {"as_of": "session_close", "lag_sessions": 1, "missing": None}
        for item in template.candidates
    )


def test_public_evidence_template_applies_exact_winsorization() -> None:
    template = public_evidence_ten_v1()

    def winsor_nodes(value: object) -> list[dict[str, object]]:
        found: list[dict[str, object]] = []
        if isinstance(value, dict):
            if value.get("operator") == "winsorize":
                found.append(value)
            for child in value.values():
                found.extend(winsor_nodes(child))
        elif isinstance(value, list):
            for child in value:
                found.extend(winsor_nodes(child))
        return found

    for candidate in template.candidates:
        nodes = winsor_nodes(candidate.recipe.to_json()["expression"])
        assert nodes
        assert all(node["lower"] == 0.01 and node["upper"] == 0.99 for node in nodes)


def test_template_checksum_changes_when_a_recipe_changes() -> None:
    template = public_evidence_ten_v1()
    first = template.candidates[0]
    changed_recipe = replace(first.recipe, name="changed")
    changed_candidate = DiscoveryCandidateTemplate.create(first.order, changed_recipe)
    changed = replace(
        template,
        candidates=(changed_candidate, *template.candidates[1:]),
        checksum="0" * 64,
    )

    assert canonical_checksum(changed.to_json(include_checksum=False)) != template.checksum
    with pytest.raises(FrozenInstanceError):
        first.order = 2  # type: ignore[misc]
