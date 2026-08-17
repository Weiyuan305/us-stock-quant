from __future__ import annotations

from typing import TYPE_CHECKING

from us_stock_quant.application.point_in_time import ResearchPanel
from us_stock_quant.domain.factor_judge import (
    _REPOSITORY_JUDGE_PROVIDER_SEAL,
    JudgeEvidenceProvider,
    JudgeRegistrySnapshot,
)
from us_stock_quant.domain.research_protocol import FactorRecipe

if TYPE_CHECKING:
    from us_stock_quant.infrastructure.research_repositories import FactorRepository


class RepositoryJudgeEvidenceProvider(
    JudgeEvidenceProvider,
    _seal=_REPOSITORY_JUDGE_PROVIDER_SEAL,
):
    """Repository-owned Judge authority scoped to one active unit of work."""

    __slots__ = ("_repository",)

    def __init__(self, repository: FactorRepository) -> None:
        self._repository = repository

    def load_snapshot(self, *, recipe: FactorRecipe, panel: ResearchPanel) -> JudgeRegistrySnapshot:
        return self._repository._issue_judge_snapshot(recipe, panel)

    def verify_snapshot(self, snapshot: JudgeRegistrySnapshot) -> None:
        self._repository._verify_issued_judge_snapshot(snapshot)
