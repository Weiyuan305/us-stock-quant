from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Protocol

import pandas as pd
from sqlalchemy import select

from us_stock_quant.domain.factor_judge import FactorJudge
from us_stock_quant.domain.research_protocol import (
    FactorEvaluation,
    FactorRecipe,
    FactorVersion,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import FactorVersionORM, QuantResearchRunORM
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_repositories import (
    FactorEvaluationRecord,
    FactorVersionRecord,
    ResearchUnitOfWork,
)


class PanelBuilder(Protocol):
    def build(
        self,
        factor_version_id: str,
        context_snapshot_id: str,
        *,
        agent_visible: bool,
    ): ...  # type: ignore[no-untyped-def]


class FactorResearchService:
    """Application boundary for immutable factor generations and fixed-Judge evaluation."""

    def __init__(
        self,
        database: Database,
        *,
        panel_builder: PanelBuilder | None,
        artifact_store: ResearchArtifactStore | None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.database = database
        self.panel_builder = panel_builder
        self.artifact_store = artifact_store
        self.clock = clock

    def register(self, recipe: FactorRecipe, run_id: str) -> FactorVersion:
        if not isinstance(recipe, FactorRecipe):
            raise ValueError("factor recipe is required")
        if type(run_id) is not str or not run_id.strip():
            raise ValueError("research run id is required")
        with self.database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            if run is None:
                raise KeyError(run_id)
            if run.mode != "live":
                raise ValueError("factor creator must be a LIVE research run")
        if recipe.parent_factor_version_id is not None:
            with ResearchUnitOfWork(self.database) as unit:
                if unit.factors.get_version(recipe.parent_factor_version_id) is None:
                    raise ValueError("parent factor generation is unavailable")
        factor_id = canonical_factor_id(recipe)
        code_checksum = canonical_checksum(
            {"compiler": "bounded-factor-expression-v1", "recipe": recipe.to_json()}
        )
        created_at = self.clock()
        record = FactorVersionRecord(
            id=factor_id,
            name=recipe.name,
            family=recipe.family,
            source_dependencies_json=tuple(source.value for source in recipe.source_dependencies),
            expression_json=recipe.to_json()["expression"],  # type: ignore[arg-type]
            observation_policy_json=recipe.to_json()["observation_policy"],  # type: ignore[arg-type]
            expected_direction=recipe.expected_direction,
            primary_horizon=recipe.primary_horizon,
            code_checksum=code_checksum,
            parent_factor_version_id=recipe.parent_factor_version_id,
            created_by_run_id=run_id,
            created_at=created_at,
        )
        with ResearchUnitOfWork(self.database) as unit:
            existing = unit.factors.get_version(factor_id)
            unit.factors.add_version(record)
            unit.commit()
        return record.to_domain() if existing is None else existing.to_domain()

    def evaluate(self, version_id: str, context_id: str) -> FactorEvaluation:
        """Execute the repository-authorized final Judge boundary idempotently."""

        if self.panel_builder is None or self.artifact_store is None:
            raise RuntimeError("factor evaluation services are unavailable")
        with self.artifact_store.evaluation_lock():
            return self._evaluate_locked(version_id, context_id)

    def _evaluate_locked(self, version_id: str, context_id: str) -> FactorEvaluation:
        assert self.panel_builder is not None
        assert self.artifact_store is not None
        with ResearchUnitOfWork(self.database) as unit:
            detail = unit.factors.get_detail(version_id)
        if detail is None:
            raise KeyError(version_id)
        existing = next(
            (
                item.to_domain()
                for item in detail.evaluations
                if item.context_snapshot_id == context_id
            ),
            None,
        )
        if existing is not None:
            self.artifact_store.read_evaluation(existing.id, expected_manifest=existing.artifacts)
            return existing

        panel = self.panel_builder.build(version_id, context_id, agent_visible=False)
        with ResearchUnitOfWork(self.database) as unit:
            provider = unit.factors.judge_evidence_provider()
            judged = FactorJudge(provider).evaluate(detail.domain.recipe, panel)
            artifacts = self.artifact_store.write_evaluation(
                judged.id, self._artifact_frames(judged)
            )
            evaluation = FactorEvaluation.create(
                recipe=judged.recipe,
                id=judged.id,
                factor_version_id=judged.factor_version_id,
                context_snapshot_id=judged.context_snapshot_id,
                data_manifest_checksum=judged.data_manifest_checksum,
                judge_policy_version=judged.judge_policy_version,
                metrics=judged.metrics,
                gates=judged.gates,
                artifacts=artifacts,
                verdict=judged.verdict,
                created_at=judged.created_at,
            )
            unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(evaluation))
            unit.commit()
        return evaluation

    def lock_candidate(self, run_id: str) -> FactorEvaluation:
        """Lock one leaf generation for a run and reveal its holdout exactly once."""

        with self.database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            if run is None:
                raise KeyError(run_id)
            if run.mode != "live" or run.context_id is None:
                raise ValueError("candidate lock requires a frozen LIVE context")
            candidates = tuple(
                session.scalars(
                    select(FactorVersionORM)
                    .where(FactorVersionORM.created_by_run_id == run_id)
                    .order_by(FactorVersionORM.created_at, FactorVersionORM.id)
                ).all()
            )
            if not candidates:
                raise ValueError("research run has no registered factor candidate")
            parents = {
                item.parent_factor_version_id
                for item in candidates
                if item.parent_factor_version_id is not None
            }
            leaves = tuple(item for item in candidates if item.id not in parents)
            if len(leaves) != 1:
                raise ValueError("research run must lock one unambiguous factor generation")
            version_id = leaves[0].id
            context_id = run.context_id
        return self.evaluate(version_id, context_id)

    @staticmethod
    def _artifact_frames(evaluation: FactorEvaluation) -> dict[str, object]:
        judge = evaluation.metrics["judge_evidence"]
        assert isinstance(judge, Mapping)
        holdout = judge["holdout"]
        ablation = judge["ablation"]
        assert isinstance(holdout, Mapping)
        assert isinstance(ablation, Mapping)
        rolling_rows = []
        quintile_rows = []
        for horizon in (1, 5, 20, 60):
            rolling_rows.append(
                {
                    "horizon": horizon,
                    "pearson_ic": holdout[f"pearson_ic_{horizon}d"],
                    "rank_ic": holdout[f"rank_ic_{horizon}d"],
                    "icir": holdout[f"icir_{horizon}d"],
                    "direction_hit_rate": holdout[f"direction_hit_rate_{horizon}d"],
                }
            )
            quintile_rows.append(
                {
                    "horizon": horizon,
                    "quintile_spread": holdout[f"quintile_spread_{horizon}d"],
                }
            )
        return {
            "rolling_metrics": pd.DataFrame(rolling_rows),
            "quintile_returns": pd.DataFrame(quintile_rows),
            "neutralization_residuals": pd.DataFrame(
                [
                    {
                        "neutralized_rank_ic": holdout["neutralized_rank_ic"],
                        "turnover": holdout["turnover"],
                    }
                ]
            ),
            "gate_evidence": {
                "gates": [
                    {
                        "code": gate.code,
                        "state": gate.state,
                        "actual": gate.actual,
                        "threshold": gate.threshold,
                        "hard": gate.hard,
                        "reason": gate.reason,
                    }
                    for gate in evaluation.gates
                ],
                "ablation": dict(ablation),
            },
            "evaluation_metadata": {
                "schema_version": 1,
                "mode": "live",
                "evaluation_id": evaluation.id,
                "factor_version_id": evaluation.factor_version_id,
                "context_snapshot_id": evaluation.context_snapshot_id,
                "data_manifest_checksum": evaluation.data_manifest_checksum,
                "judge_policy_version": evaluation.judge_policy_version,
                "verdict": evaluation.verdict,
                "created_at": evaluation.created_at,
            },
        }


__all__ = ["FactorResearchService"]
