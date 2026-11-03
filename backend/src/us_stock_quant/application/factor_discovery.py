from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from us_stock_quant.application.factor_blend import (
    FactorBlendCandidate,
    FactorFamilyEqualCompiler,
)
from us_stock_quant.application.factor_research import AgentTrialLedger
from us_stock_quant.application.strategy_compiler import decode_agent_proposal
from us_stock_quant.domain.factor_discovery import (
    FactorDiscoveryState,
    public_evidence_ten_v1,
)
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorRecipe,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    FactorDiscoveryBatchORM,
    FactorDiscoveryCandidateORM,
    FactorDiscoveryEventORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)

_TERMINAL_STATES = frozenset(
    {
        FactorDiscoveryState.QUALIFIED.value,
        FactorDiscoveryState.REJECTED.value,
        FactorDiscoveryState.BLOCKED.value,
        FactorDiscoveryState.FAILED.value,
    }
)


class FactorDiscoveryContextUnavailableError(ValueError):
    """The fixed batch cannot freeze a complete LIVE research authority."""


class FactorResearchBoundary(Protocol):
    def register_candidates(self, recipes: tuple[FactorRecipe, ...], run_id: str): ...  # type: ignore[no-untyped-def]

    def evaluate(
        self,
        version_id: str,
        context_id: str,
        *,
        attempt_id: str,
    ): ...  # type: ignore[no-untyped-def]

    def evaluate_final_candidate(self, version_id: str, context_id: str): ...  # type: ignore[no-untyped-def]


class StrategyCompilerBoundary(Protocol):
    def compile_discovery(self, **kwargs: object): ...  # type: ignore[no-untyped-def]


class FactorLifecycleBoundary(Protocol):
    def schedule(self, **kwargs: object): ...  # type: ignore[no-untyped-def]

    def run(self, job_id: str): ...  # type: ignore[no-untyped-def]


@dataclass(frozen=True, slots=True)
class FactorDiscoveryCandidateView:
    id: str
    sequence: int
    name: str
    family: str
    factor_version_id: str
    trial_attempt_id: str
    recipe_checksum: str
    state: str
    development_evaluation_id: str | None
    evaluation_id: str | None
    safe_failure_code: str | None
    checksum: str


@dataclass(frozen=True, slots=True)
class FactorDiscoveryBatchView:
    id: str
    template_id: str
    template_checksum: str
    context_snapshot_id: str
    state: str
    counts: Mapping[str, int]
    candidates: tuple[FactorDiscoveryCandidateView, ...]
    blend: Mapping[str, object] | None
    challenger_strategy_version_id: str | None
    strategy_lifecycle_state: str | None
    backtest_id: str | None
    strategy_failure_code: str | None
    checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "counts", MappingProxyType(dict(self.counts)))
        if self.blend is not None:
            object.__setattr__(self, "blend", MappingProxyType(dict(self.blend)))


class FactorDiscoveryService:
    """Durable orchestrator around the existing fixed factor Judge."""

    def __init__(
        self,
        database: Database,
        *,
        factor_research: FactorResearchBoundary,
        trial_ledger: AgentTrialLedger,
        context_factory: Callable[[], tuple[str, str]],
        blend_compiler: FactorFamilyEqualCompiler | None = None,
        strategy_compiler: StrategyCompilerBoundary | None = None,
        lifecycle: FactorLifecycleBoundary | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.database = database
        self.factor_research = factor_research
        self.trial_ledger = trial_ledger
        self.context_factory = context_factory
        self.blend_compiler = blend_compiler or FactorFamilyEqualCompiler()
        self.strategy_compiler = strategy_compiler
        self.lifecycle = lifecycle
        self.clock = clock

    @staticmethod
    def _proposal(recipe: FactorRecipe) -> object:
        factor_id = canonical_factor_id(recipe)
        return decode_agent_proposal(
            {
                "factor_recipes": [recipe.to_json()],
                "factor_weights": {factor_id: 1.0},
                "target_size": 15,
                "rebalance_rule": "biweekly",
                "conclusion": f"Evaluate frozen public-evidence factor: {recipe.name}.",
            }
        )

    def create(self, template_id: str, *, idempotency_key: str) -> FactorDiscoveryBatchView:
        template = public_evidence_ten_v1()
        if template_id != template.id:
            raise ValueError("unsupported factor discovery template")
        if (
            type(idempotency_key) is not str
            or not 8 <= len(idempotency_key) <= 128
            or not idempotency_key.replace("-", "").replace("_", "").isalnum()
        ):
            raise ValueError("factor discovery idempotency key is invalid")
        with self.database.session_factory() as session:
            existing = session.scalar(
                select(FactorDiscoveryBatchORM).where(
                    FactorDiscoveryBatchORM.idempotency_key == idempotency_key
                )
            )
            if existing is not None:
                if existing.template_id != template_id:
                    raise ValueError("immutable factor discovery request conflict")
                return self.get(existing.id)
        try:
            run_id, context_id = self.context_factory()
        except ValueError as error:
            raise FactorDiscoveryContextUnavailableError(
                "factor discovery LIVE context is unavailable"
            ) from error
        reservations = self.trial_ledger.reserve_batch(run_id, context_id, count=10)
        versions = self.factor_research.register_candidates(
            tuple(item.recipe for item in template.candidates), run_id
        )
        for candidate, reservation in zip(template.candidates, reservations, strict=True):
            self.trial_ledger.record_proposal(
                reservation.id,
                self._proposal(candidate.recipe),
            )
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, context_id)
            run = session.get(QuantResearchRunORM, run_id)
            factors = tuple(session.get(FactorVersionORM, item.id) for item in versions)
            if (
                context is None
                or run is None
                or run.state != "running"
                or run.context_id != context_id
                or any(item is None for item in factors)
            ):
                raise ValueError("factor discovery context authority is unavailable")
            context_manifest = dict(context.manifest_json)
        candidate_spec = [item.to_json() for item in template.candidates]
        candidate_spec_checksum = canonical_checksum(candidate_spec)
        batch_id = canonical_checksum(
            {
                "authority": "northstar-factor-discovery-batch-v1",
                "template_checksum": template.checksum,
                "context_snapshot_id": context_id,
                "idempotency_key": idempotency_key,
            }
        )
        created_at = self.clock()
        batch_payload = {
            "id": batch_id,
            "template_id": template.id,
            "template_checksum": template.checksum,
            "context_snapshot_id": context_id,
            "candidate_spec_checksum": candidate_spec_checksum,
            "data_checksum": context.checksum,
            "code_checksum": canonical_checksum([item.code_checksum for item in factors]),  # type: ignore[union-attr]
            "judge_policy_checksum": canonical_checksum(asdict(FACTOR_PROMOTION_V1)),
            "dependency_checksum": canonical_checksum(
                context_manifest.get("dependency_versions", {})
            ),
            "environment_checksum": canonical_checksum(context_manifest.get("environment", {})),
            "preregistered_trial_count": 10,
            "idempotency_key": idempotency_key,
            "created_at": created_at,
        }
        batch_checksum = canonical_checksum(batch_payload)
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                existing = session.scalar(
                    select(FactorDiscoveryBatchORM).where(
                        FactorDiscoveryBatchORM.idempotency_key == idempotency_key
                    )
                )
                if existing is not None:
                    if existing.checksum != batch_checksum:
                        raise ValueError("immutable factor discovery request conflict")
                    connection.exec_driver_sql("COMMIT")
                    return self.get(existing.id)
                session.add(
                    FactorDiscoveryBatchORM(
                        **batch_payload,
                        candidate_spec_json=candidate_spec,
                        checksum=batch_checksum,
                    )
                )
                candidates: list[FactorDiscoveryCandidateORM] = []
                for template_candidate, version, reservation in zip(
                    template.candidates, versions, reservations, strict=True
                ):
                    candidate_payload = {
                        "batch_id": batch_id,
                        "sequence": template_candidate.order,
                        "template_candidate_id": template_candidate.factor_id,
                        "family": template_candidate.recipe.family,
                        "factor_version_id": version.id,
                        "recipe_checksum": canonical_checksum(template_candidate.recipe.to_json()),
                        "trial_attempt_id": reservation.id,
                    }
                    candidate_id = canonical_checksum(
                        {
                            "authority": "northstar-factor-discovery-candidate-v1",
                            **candidate_payload,
                        }
                    )
                    candidates.append(
                        FactorDiscoveryCandidateORM(
                            id=candidate_id,
                            **candidate_payload,
                            checksum=canonical_checksum({"id": candidate_id, **candidate_payload}),
                            created_at=created_at,
                        )
                    )
                session.add_all(candidates)
                session.flush()
                self._append_event_in_session(
                    session,
                    batch_id=batch_id,
                    candidate_id=None,
                    event_type="registered",
                    from_state=None,
                    to_state="registered",
                    payload={"template_checksum": template.checksum},
                )
                for candidate in candidates:
                    self._append_event_in_session(
                        session,
                        batch_id=batch_id,
                        candidate_id=candidate.id,
                        event_type="registered",
                        from_state=None,
                        to_state="registered",
                        payload={"trial_attempt_id": candidate.trial_attempt_id},
                    )
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()
        return self.get(batch_id)

    def run(self, batch_id: str) -> FactorDiscoveryBatchView:
        batch = self.get(batch_id)
        # All ten Agent attempts must be terminal before the fixed Judge can issue
        # its first immutable snapshot.  Finish development as a separate phase so
        # preregistered sibling attempts never look like incomplete authority.
        for candidate in batch.candidates:
            if candidate.state != FactorDiscoveryState.REGISTERED.value:
                continue
            try:
                self._run_development(batch, candidate, from_state="registered")
            except Exception:
                self._settle_agent_trial(candidate.trial_attempt_id, succeeded=False)
                current = self._candidate_state(candidate.id)
                if current not in _TERMINAL_STATES:
                    self._append_event(
                        batch_id,
                        candidate.id,
                        "failed",
                        current,
                        "failed",
                        {"safe_failure_code": "factor_execution_failed"},
                    )
        batch = self.get(batch_id)
        for candidate in batch.candidates:
            if candidate.state != FactorDiscoveryState.DEVELOPMENT_COMPLETED.value:
                continue
            try:
                self._run_judge(batch, candidate, from_state="development_completed")
            except Exception:
                current = self._candidate_state(candidate.id)
                if current not in _TERMINAL_STATES:
                    self._append_event(
                        batch_id,
                        candidate.id,
                        "failed",
                        current,
                        "failed",
                        {"safe_failure_code": "factor_execution_failed"},
                    )
        result = self.get(batch_id)
        if _ready_for_blend(result):
            self._compile_blend(result)
        return self.get(batch_id)

    def recover_interrupted(self) -> int:
        """Seal every nonterminal candidate after a process restart.

        Recovery never continues a Judge implicitly.  It leaves a durable,
        retryable failure that must pass through the explicit resume endpoint.
        """

        with self.database.session_factory() as session:
            batch_ids = tuple(
                session.scalars(
                    select(FactorDiscoveryBatchORM.id).order_by(
                        FactorDiscoveryBatchORM.created_at,
                        FactorDiscoveryBatchORM.id,
                    )
                ).all()
            )
        recovered = 0
        for batch_id in batch_ids:
            batch = self.get(batch_id)
            pending = tuple(item for item in batch.candidates if item.state not in _TERMINAL_STATES)
            if not pending:
                continue
            for candidate in pending:
                if candidate.development_evaluation_id is None:
                    self._settle_agent_trial(candidate.trial_attempt_id, succeeded=False)
                current = self._candidate_state(candidate.id)
                if current in _TERMINAL_STATES:
                    continue
                self._append_event(
                    batch_id,
                    candidate.id,
                    "failed",
                    current,
                    "failed",
                    {"safe_failure_code": "factor_execution_failed"},
                )
            recovered += 1
        return recovered

    def _reopen_restart_pause(self, batch: FactorDiscoveryBatchView) -> None:
        with self.database.session_factory.begin() as session:
            context = session.get(ResearchContextSnapshotORM, batch.context_snapshot_id)
            run = None if context is None else session.get(QuantResearchRunORM, context.run_id)
            if run is None:
                raise ValueError("factor discovery run authority is unavailable")
            if run.state == "running":
                return
            if (
                run.state != "paused"
                or run.current_node != "resume"
                or run.stop_reason != "Application restarted; resume is required."
            ):
                raise ValueError("factor discovery run is not resumable")
            run.state = "running"
            run.current_node = "factor_discovery"
            run.stop_reason = None
            run.updated_at = self.clock()

    def resume(self, batch_id: str) -> FactorDiscoveryBatchView:
        batch = self.get(batch_id)
        failed = tuple(item for item in batch.candidates if item.state == "failed")
        if not failed:
            raise ValueError("factor discovery batch has no retryable execution failure")
        self._reopen_restart_pause(batch)
        for candidate in failed:
            try:
                if candidate.development_evaluation_id is None:
                    self._run_development(batch, candidate, from_state="failed")
                    self._run_judge(batch, candidate, from_state="development_completed")
                else:
                    self._run_judge(batch, candidate, from_state="failed")
            except Exception:
                if candidate.development_evaluation_id is None:
                    self._settle_agent_trial(candidate.trial_attempt_id, succeeded=False)
                current = self._candidate_state(candidate.id)
                if current not in _TERMINAL_STATES:
                    self._append_event(
                        batch_id,
                        candidate.id,
                        "failed",
                        current,
                        "failed",
                        {"safe_failure_code": "factor_execution_failed"},
                    )
        result = self.get(batch_id)
        if _ready_for_blend(result):
            self._compile_blend(result)
        return self.get(batch_id)

    def _settle_agent_trial(self, attempt_id: str, *, succeeded: bool) -> None:
        try:
            self.trial_ledger.completion(attempt_id)
        except KeyError:
            if succeeded:
                self.trial_ledger.complete(attempt_id, verdict="KEEP")
            else:
                self.trial_ledger.fail(attempt_id, code="agent_runtime_failed")

    def _run_development(
        self,
        batch: FactorDiscoveryBatchView,
        candidate: FactorDiscoveryCandidateView,
        *,
        from_state: str,
    ) -> None:
        self._append_event(
            batch.id,
            candidate.id,
            "development_running",
            from_state,
            "development_running",
            {"safe_failure_code": None},
        )
        development = self.factor_research.evaluate(
            candidate.factor_version_id,
            batch.context_snapshot_id,
            attempt_id=candidate.trial_attempt_id,
        )
        self._append_event(
            batch.id,
            candidate.id,
            "development_completed",
            "development_running",
            "development_completed",
            {
                "development_evaluation_id": development.id,
                "development_metrics": dict(development.metrics),
            },
        )
        self._settle_agent_trial(candidate.trial_attempt_id, succeeded=True)

    def _run_judge(
        self,
        batch: FactorDiscoveryBatchView,
        candidate: FactorDiscoveryCandidateView,
        *,
        from_state: str,
    ) -> None:
        self._append_event(
            batch.id,
            candidate.id,
            "judge_locked",
            from_state,
            "judge_locked",
            {"safe_failure_code": None},
        )
        evaluation = self.factor_research.evaluate_final_candidate(
            candidate.factor_version_id,
            batch.context_snapshot_id,
        )
        state = {
            "qualified": "qualified",
            "limited": "rejected",
            "blocked": "blocked",
            # The fixed Judge uses ``failed`` for a completed empirical test
            # whose hard statistical gates did not pass.  Discovery reserves
            # ``failed`` for retryable execution faults, so a durable Judge
            # failure belongs in the rejected-factor library.
            "failed": "rejected",
        }[evaluation.verdict]
        self._append_event(
            batch.id,
            candidate.id,
            state,
            "judge_locked",
            state,
            {"evaluation_id": evaluation.id, "safe_failure_code": None},
        )

    def _compile_blend(self, batch: FactorDiscoveryBatchView) -> None:
        with self.database.session_factory() as session:
            events = tuple(
                session.scalars(
                    select(FactorDiscoveryEventORM)
                    .where(FactorDiscoveryEventORM.batch_id == batch.id)
                    .order_by(FactorDiscoveryEventORM.sequence)
                ).all()
            )
        if any(event.event_type in {"blend_blocked", "blend_created"} for event in events):
            return
        payload_by_candidate: dict[str, dict[str, object]] = {}
        for event in events:
            if event.candidate_id is not None:
                payload_by_candidate.setdefault(event.candidate_id, {}).update(event.payload_json)
        qualified = tuple(item for item in batch.candidates if item.state == "qualified")
        parsed: list[tuple[FactorDiscoveryCandidateView, float, dict[str, float]]] = []
        try:
            if (
                len({candidate.family for candidate in qualified})
                < self.blend_compiler.minimum_families
            ):
                inputs: tuple[FactorBlendCandidate, ...] = ()
                ordered_sessions: tuple[str, ...] = ()
            else:
                for candidate in qualified:
                    metrics = payload_by_candidate[candidate.id]["development_metrics"]
                    if not isinstance(metrics, Mapping):
                        raise ValueError
                    folds = tuple(
                        float(value)
                        for value in metrics["walk_forward_fold_rank_ic"]  # type: ignore[index]
                        if value is not None
                    )
                    returns = {
                        str(item[0]): float(item[1])
                        for item in metrics["walk_forward_oos_returns"]  # type: ignore[index]
                    }
                    if not folds or len(returns) < 3:
                        raise ValueError
                    parsed.append((candidate, min(folds), returns))
                common_sessions = set.intersection(*(set(returns) for _, _, returns in parsed))
                if len(common_sessions) < 3:
                    raise ValueError
                ordered_sessions = tuple(sorted(common_sessions))
                inputs = tuple(
                    FactorBlendCandidate(
                        candidate.factor_version_id,
                        candidate.evaluation_id or "",
                        candidate.family,
                        lower_bound,
                        tuple(returns[session] for session in ordered_sessions),
                    )
                    for candidate, lower_bound, returns in parsed
                )
            result = self.blend_compiler.compile(inputs)
            event_type = "blend_created" if result.state == "created" else "blend_blocked"
            payload: dict[str, object] = {
                "state": result.state,
                "included_factor_ids": list(result.included_factor_ids),
                "weights": dict(result.weights),
                "excluded": dict(result.excluded),
                "correlation_evidence_checksum": result.correlation_evidence_checksum,
                "checksum": result.checksum,
                "source_evaluation_ids": [
                    item.evaluation_id for item in qualified if item.evaluation_id is not None
                ],
                "source_evaluations": {
                    item.factor_version_id: item.evaluation_id
                    for item in qualified
                    if item.evaluation_id is not None
                },
                "development_sessions_checksum": canonical_checksum(ordered_sessions),
            }
        except (KeyError, TypeError, ValueError):
            event_type = "blend_blocked"
            payload = {
                "state": "blocked_evidence_incomplete",
                "included_factor_ids": [],
                "weights": {},
                "excluded": {},
                "safe_failure_code": "development_evidence_incomplete",
                "checksum": canonical_checksum(
                    {
                        "authority": "northstar-factor-family-equal-v1",
                        "batch_id": batch.id,
                        "state": "blocked_evidence_incomplete",
                    }
                ),
            }
        self._append_event(
            batch.id,
            None,
            event_type,
            None,
            "registered",
            payload,
        )
        if event_type == "blend_created" and self.strategy_compiler is not None:
            self._compile_and_backtest(batch, payload)
        elif event_type == "blend_blocked" and self.strategy_compiler is not None:
            self._terminalize_run(
                batch,
                state="rejected",
                factor_ids=tuple(item.factor_version_id for item in qualified),
                evaluation_ids=tuple(
                    item.evaluation_id for item in qualified if item.evaluation_id is not None
                ),
                strategy_version_id=None,
                reason="The preregistered family blend did not meet its evidence gates.",
            )

    def _compile_and_backtest(
        self,
        batch: FactorDiscoveryBatchView,
        blend: Mapping[str, object],
    ) -> None:
        assert self.strategy_compiler is not None
        included = tuple(str(item) for item in blend["included_factor_ids"])  # type: ignore[index]
        source_evaluations = dict(blend["source_evaluations"])  # type: ignore[arg-type]
        evaluation_ids = tuple(str(source_evaluations[item]) for item in included)
        weights = {str(key): float(value) for key, value in dict(blend["weights"]).items()}  # type: ignore[arg-type]
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, batch.context_snapshot_id)
            run = None if context is None else session.get(QuantResearchRunORM, context.run_id)
            parent_id = None if context is None else context.manifest_json.get("strategy_id")
            if run is None or type(parent_id) is not str:
                raise ValueError("factor discovery parent strategy authority is unavailable")
            run_id = run.id
        try:
            strategy = self.strategy_compiler.compile_discovery(
                parent_version_id=parent_id,
                batch_id=batch.id,
                run_id=run_id,
                factor_version_ids=included,
                evaluation_ids=evaluation_ids,
                weights=weights,
            )
            self._append_event(
                batch.id,
                None,
                "strategy_compiled",
                None,
                "registered",
                {"strategy_version_id": strategy.id},
            )
            self._terminalize_run(
                batch,
                state="succeeded",
                factor_ids=included,
                evaluation_ids=evaluation_ids,
                strategy_version_id=strategy.id,
                reason="The frozen family-equal challenger is ready for outer-holdout backtesting.",
            )
        except Exception:
            self._append_event(
                batch.id,
                None,
                "blend_blocked",
                None,
                "registered",
                {
                    **dict(blend),
                    "state": "blocked_strategy_validation_failed",
                    "safe_failure_code": "strategy_validation_failed",
                },
            )
            self._terminalize_run(
                batch,
                state="rejected",
                factor_ids=included,
                evaluation_ids=evaluation_ids,
                strategy_version_id=None,
                reason="The challenger strategy could not establish immutable validation evidence.",
            )
            return

        lifecycle_state = None
        backtest_id = None
        lifecycle_failure = None
        job_id = None
        if self.lifecycle is not None:
            try:
                job = self.lifecycle.schedule(
                    run_id=run_id,
                    context_snapshot_id=batch.context_snapshot_id,
                    strategy_version_id=strategy.id,
                    input_checksum=strategy.content_checksum,
                )
                job_id = job.id
                self._append_event(
                    batch.id,
                    None,
                    "strategy_backtest_started",
                    None,
                    "registered",
                    {"strategy_version_id": strategy.id, "lifecycle_job_id": job.id},
                )
                outcome = self.lifecycle.run(job.id)
                lifecycle_state = outcome.state.value
                backtest_id = outcome.backtest_id
                lifecycle_failure = outcome.safe_failure_code
            except Exception:
                lifecycle_state = "inconclusive"
                lifecycle_failure = "execution_failed"
        self._append_event(
            batch.id,
            None,
            "strategy_backtest_completed",
            None,
            "registered",
            {
                "strategy_version_id": strategy.id,
                "lifecycle_job_id": job_id,
                "strategy_lifecycle_state": lifecycle_state,
                "backtest_id": backtest_id,
                "strategy_failure_code": lifecycle_failure,
            },
        )

    def _terminalize_run(
        self,
        batch: FactorDiscoveryBatchView,
        *,
        state: str,
        factor_ids: tuple[str, ...],
        evaluation_ids: tuple[str, ...],
        strategy_version_id: str | None,
        reason: str,
    ) -> None:
        with self.database.session_factory.begin() as session:
            context = session.get(ResearchContextSnapshotORM, batch.context_snapshot_id)
            run = None if context is None else session.get(QuantResearchRunORM, context.run_id)
            if run is None or run.state not in {"running", state}:
                raise ValueError("factor discovery research run authority changed")
            if run.state == state:
                return
            run.state = state
            run.current_node = "complete"
            run.completed_rounds = 10
            run.stop_reason = reason
            run.error_json = None
            run.report_json = {
                "conclusion": reason,
                "factor_version_ids": list(factor_ids),
                "evaluation_ids": list(evaluation_ids),
                "strategy_version_id": strategy_version_id,
            }
            run.formal_factor_version_ids_json = list(factor_ids)
            run.formal_evaluation_ids_json = list(evaluation_ids)
            run.formal_strategy_version_id = strategy_version_id
            run.formal_state = "completed"
            run.updated_at = self.clock()

    def get(self, batch_id: str) -> FactorDiscoveryBatchView:
        with self.database.session_factory() as session:
            batch = session.get(FactorDiscoveryBatchORM, batch_id)
            if batch is None:
                raise KeyError(batch_id)
            candidates = tuple(
                session.scalars(
                    select(FactorDiscoveryCandidateORM)
                    .where(FactorDiscoveryCandidateORM.batch_id == batch_id)
                    .order_by(FactorDiscoveryCandidateORM.sequence)
                ).all()
            )
            events = tuple(
                session.scalars(
                    select(FactorDiscoveryEventORM)
                    .where(FactorDiscoveryEventORM.batch_id == batch_id)
                    .order_by(FactorDiscoveryEventORM.sequence)
                ).all()
            )
            self._verify_event_chain(batch, events)
            events_by_candidate: dict[str, list[FactorDiscoveryEventORM]] = {}
            for event in events:
                if event.candidate_id is not None:
                    events_by_candidate.setdefault(event.candidate_id, []).append(event)
            template_names = {
                item.factor_id: item.recipe.name for item in public_evidence_ten_v1().candidates
            }
            result_candidates = []
            for candidate in candidates:
                trail = events_by_candidate.get(candidate.id, [])
                if not trail:
                    raise ValueError("factor discovery candidate event chain is missing")
                latest = trail[-1]
                merged: dict[str, object] = {}
                for event in trail:
                    merged.update(event.payload_json)
                result_candidates.append(
                    FactorDiscoveryCandidateView(
                        candidate.id,
                        candidate.sequence,
                        template_names[candidate.template_candidate_id],
                        candidate.family,
                        candidate.factor_version_id,
                        candidate.trial_attempt_id,
                        candidate.recipe_checksum,
                        latest.to_state,
                        _optional_text(merged.get("development_evaluation_id")),
                        _optional_text(merged.get("evaluation_id")),
                        _optional_text(merged.get("safe_failure_code")),
                        candidate.checksum,
                    )
                )
            counts = {state: 0 for state in ("qualified", "rejected", "blocked", "failed")}
            for candidate in result_candidates:
                if candidate.state in counts:
                    counts[candidate.state] += 1
            blend_event = next(
                (
                    event
                    for event in reversed(events)
                    if event.candidate_id is None
                    and event.event_type in {"blend_created", "blend_blocked"}
                ),
                None,
            )
            backtest_completed = any(
                event.candidate_id is None and event.event_type == "strategy_backtest_completed"
                for event in events
            )
            candidates_terminal = all(item.state in _TERMINAL_STATES for item in result_candidates)
            if not candidates_terminal:
                state = (
                    "registered"
                    if all(item.state == "registered" for item in result_candidates)
                    else "running"
                )
            elif counts["failed"]:
                state = "partial"
            elif blend_event is None:
                state = "running"
            elif blend_event.event_type == "blend_blocked":
                state = "completed"
            elif self.strategy_compiler is None or backtest_completed:
                state = "completed"
            else:
                state = "running"
            blend = None if blend_event is None else dict(blend_event.payload_json)
            challenger = None
            lifecycle_state = None
            backtest_id = None
            strategy_failure_code = None
            for event in reversed(events):
                value = event.payload_json.get("strategy_version_id")
                if event.candidate_id is None and type(value) is str:
                    challenger = value
                if event.candidate_id is None and lifecycle_state is None:
                    lifecycle_state = _optional_text(
                        event.payload_json.get("strategy_lifecycle_state")
                    )
                    backtest_id = _optional_text(event.payload_json.get("backtest_id"))
                    strategy_failure_code = _optional_text(
                        event.payload_json.get("strategy_failure_code")
                    )
                if challenger is not None and lifecycle_state is not None:
                    break
            return FactorDiscoveryBatchView(
                batch.id,
                batch.template_id,
                batch.template_checksum,
                batch.context_snapshot_id,
                state,
                counts,
                tuple(result_candidates),
                blend,
                challenger,
                lifecycle_state,
                backtest_id,
                strategy_failure_code,
                batch.checksum,
                _db_time(batch.created_at),
            )

    def list(
        self, *, limit: int = 20, cursor: str | None = None
    ) -> tuple[tuple[FactorDiscoveryBatchView, ...], str | None]:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("factor discovery page size is invalid")
        with self.database.session_factory() as session:
            statement = select(FactorDiscoveryBatchORM).order_by(
                FactorDiscoveryBatchORM.created_at.desc(),
                FactorDiscoveryBatchORM.id.desc(),
            )
            if cursor is not None:
                cursor_row = session.get(FactorDiscoveryBatchORM, cursor)
                if cursor_row is None:
                    raise ValueError("factor discovery cursor is invalid")
                statement = statement.where(
                    (FactorDiscoveryBatchORM.created_at < cursor_row.created_at)
                    | (
                        (FactorDiscoveryBatchORM.created_at == cursor_row.created_at)
                        & (FactorDiscoveryBatchORM.id < cursor_row.id)
                    )
                )
            rows = tuple(session.scalars(statement.limit(limit + 1)).all())
        items = tuple(self.get(item.id) for item in rows[:limit])
        next_cursor = rows[limit - 1].id if len(rows) > limit else None
        return items, next_cursor

    def _candidate_state(self, candidate_id: str) -> str:
        with self.database.session_factory() as session:
            event = session.scalar(
                select(FactorDiscoveryEventORM)
                .where(FactorDiscoveryEventORM.candidate_id == candidate_id)
                .order_by(FactorDiscoveryEventORM.sequence.desc())
            )
            if event is None:
                raise ValueError("factor discovery candidate event chain is missing")
            return event.to_state

    def _append_event(
        self,
        batch_id: str,
        candidate_id: str | None,
        event_type: str,
        from_state: str | None,
        to_state: str,
        payload: Mapping[str, object],
    ) -> None:
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                if candidate_id is not None:
                    current = session.scalar(
                        select(FactorDiscoveryEventORM.to_state)
                        .where(FactorDiscoveryEventORM.candidate_id == candidate_id)
                        .order_by(FactorDiscoveryEventORM.sequence.desc())
                    )
                    if current != from_state:
                        raise ValueError("factor discovery state transition is stale")
                self._append_event_in_session(
                    session,
                    batch_id=batch_id,
                    candidate_id=candidate_id,
                    event_type=event_type,
                    from_state=from_state,
                    to_state=to_state,
                    payload=payload,
                )
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def _append_event_in_session(
        self,
        session: Session,
        *,
        batch_id: str,
        candidate_id: str | None,
        event_type: str,
        from_state: str | None,
        to_state: str,
        payload: Mapping[str, object],
    ) -> None:
        previous = session.scalar(
            select(FactorDiscoveryEventORM)
            .where(FactorDiscoveryEventORM.batch_id == batch_id)
            .order_by(FactorDiscoveryEventORM.sequence.desc())
        )
        sequence = 1 if previous is None else previous.sequence + 1
        previous_checksum = None if previous is None else previous.checksum
        body = {
            "batch_id": batch_id,
            "candidate_id": candidate_id,
            "sequence": sequence,
            "event_type": event_type,
            "from_state": from_state,
            "to_state": to_state,
            "payload": dict(payload),
            "previous_checksum": previous_checksum,
        }
        checksum = canonical_checksum(body)
        session.add(
            FactorDiscoveryEventORM(
                id=canonical_checksum(
                    {"authority": "northstar-factor-discovery-event-v1", "checksum": checksum}
                ),
                batch_id=batch_id,
                candidate_id=candidate_id,
                sequence=sequence,
                event_type=event_type,
                from_state=from_state,
                to_state=to_state,
                payload_json=dict(payload),
                previous_checksum=previous_checksum,
                checksum=checksum,
                created_at=self.clock(),
            )
        )
        session.flush()

    @staticmethod
    def _verify_event_chain(
        batch: FactorDiscoveryBatchORM,
        events: tuple[FactorDiscoveryEventORM, ...],
    ) -> None:
        previous: str | None = None
        for sequence, event in enumerate(events, start=1):
            payload = {
                "batch_id": batch.id,
                "candidate_id": event.candidate_id,
                "sequence": sequence,
                "event_type": event.event_type,
                "from_state": event.from_state,
                "to_state": event.to_state,
                "payload": event.payload_json,
                "previous_checksum": previous,
            }
            if (
                event.sequence != sequence
                or event.previous_checksum != previous
                or event.checksum != canonical_checksum(payload)
            ):
                raise ValueError("factor discovery event chain is invalid")
            previous = event.checksum


def _optional_text(value: object) -> str | None:
    return value if type(value) is str else None


def _ready_for_blend(batch: FactorDiscoveryBatchView) -> bool:
    return batch.counts["failed"] == 0 and all(
        candidate.state in _TERMINAL_STATES for candidate in batch.candidates
    )


def _db_time(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = [
    "FactorDiscoveryBatchView",
    "FactorDiscoveryCandidateView",
    "FactorDiscoveryContextUnavailableError",
    "FactorDiscoveryService",
]
