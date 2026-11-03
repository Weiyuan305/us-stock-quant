from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.application.strategy_backtests import (
    PROMOTION_SCENARIOS,
    ScenarioOutcome,
    StrategyGate,
    StrategyPromotionMetrics,
    _gates_checksum,
    _scenario_outcomes_checksum,
    evaluate_strategy_gates,
)
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    REFERENCE_BASELINE_STRATEGY_ID,
    ResearchFailure,
    canonical_strategy_content_checksum,
)
from us_stock_quant.domain.signals import DataMode, canonical_checksum
from us_stock_quant.domain.strategy_trials import StrategyDsrEvidence
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    CapitalReadinessAssessmentORM,
    ResearchContextSnapshotORM,
    StrategyActivationORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
    StrategyVersionEventORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    ActiveStrategyRecord,
    FactorEvaluationRecord,
    FactorVersionDetail,
    ImmutableRecordConflictError,
    ResearchUnitOfWork,
    StrategyActivationRecord,
    StrategyVersionDetail,
    StrategyVersionEventRecord,
    _activation_from_row,
    _strategy_trial_completion_from_row,
    _validated_strategy_trial_from_row,
)

_WARNING_CODES = frozenset(
    {
        "optional_provider_coverage",
        "large_holding_change",
        "small_regime_sample",
    }
)
_PROMOTION_SCENARIO_CODES = tuple(item.code for item in PROMOTION_SCENARIOS)
_PARTITION_CODES = (
    "full",
    "walk_forward_1",
    "walk_forward_2",
    "walk_forward_3",
    "walk_forward_4",
    "walk_forward_5",
    "final_holdout",
)
_CREDENTIAL_TEXT = re.compile(
    r"(?:\bbearer\s+|(?:api[_ -]?key|access[_ -]?token|password|passwd|secret)\s*[:=])",
    re.IGNORECASE,
)
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_FAILURE_MESSAGES = {
    "judge_gate_failed": "Promotion gate validation failed.",
    "stale_evidence": "Research evidence is stale.",
    "activation_conflict": "Activation conflicts with the current state.",
    "shadow_evidence_incomplete": "Hard shadow evidence is incomplete.",
}


class PromotionError(RuntimeError):
    """A fixed, public-safe promotion failure."""

    def __init__(self, code: str, *, retryable: bool = False) -> None:
        try:
            message = _FAILURE_MESSAGES[code]
        except KeyError:
            raise ValueError("promotion error code is invalid") from None
        self.failure = ResearchFailure(code=code, retryable=retryable, message=message)
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class FactorChange:
    factor_version_id: str
    formal_weight: float | None
    candidate_weight: float | None
    formal_direction: int | None
    candidate_direction: int | None


@dataclass(frozen=True, slots=True)
class HoldingSideDiff:
    formal: tuple[tuple[str, float], ...]
    candidate: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class CashSideDiff:
    formal: float
    candidate: float


@dataclass(frozen=True, slots=True)
class StrategyVersionDiff:
    formal_strategy_version_id: str
    candidate_strategy_version_id: str
    factor_changes: tuple[FactorChange, ...]
    target_size: tuple[int, int]
    rebalance_rule: tuple[str, str]
    holdings: HoldingSideDiff
    cash: CashSideDiff
    formal_turnover: float
    candidate_turnover: float
    evidence_checksum: str


@dataclass(frozen=True, slots=True)
class StrategyPromotionDetail:
    detail: StrategyVersionDetail
    status: str
    events: tuple[StrategyVersionEventRecord, ...]
    backtest_id: str | None
    scenarios: tuple[ScenarioOutcome, ...]
    metrics: StrategyPromotionMetrics | None
    gates: tuple[StrategyGate, ...]
    required_warnings: tuple[str, ...]
    activation_eligible: bool
    failure: ResearchFailure | None


@dataclass(frozen=True, slots=True)
class PromotionOverview:
    active_strategy: ActiveStrategyRecord
    active_activation_id: str
    rollback_eligible: bool
    pending_activation: StrategyActivationRecord | None
    factors: tuple[FactorVersionDetail, ...]
    strategies: tuple[StrategyPromotionDetail, ...]


@dataclass(frozen=True, slots=True)
class _CandidateEvidence:
    candidate: StrategyVersionDetail
    formal: StrategyVersionDetail
    backtest_id: str
    trial_id: str
    context_snapshot_id: str
    outcomes: tuple[ScenarioOutcome, ...]
    metrics: StrategyPromotionMetrics
    gates: tuple[StrategyGate, ...]
    required_warnings: tuple[str, ...]
    candidate_result: Mapping[str, object]
    formal_result: Mapping[str, object]
    capital_readiness_checksum: str
    checksum: str


def _safe_note(value: str) -> str:
    if type(value) is not str:
        raise ValueError("activation note must be text")
    result = value.strip()
    if not result or len(result) > 1000:
        raise ValueError("activation note must contain 1 to 1000 characters")
    if any(ord(character) < 32 and character not in "\t\n\r" for character in result):
        raise ValueError("activation note contains control characters")
    if _CREDENTIAL_TEXT.search(result):
        raise ValueError("activation note cannot contain credential-like text")
    return result


def _safe_actor(value: str) -> str:
    if type(value) is not str:
        raise ValueError("promotion actor id must be text")
    result = value.strip()
    if not result or len(result) > 128 or _CREDENTIAL_TEXT.search(result):
        raise ValueError("promotion actor id is invalid")
    return result


def _safe_idempotency_key(value: str) -> str:
    if (
        type(value) is not str
        or _IDEMPOTENCY_KEY.fullmatch(value) is None
        or _CREDENTIAL_TEXT.search(value)
    ):
        raise ValueError("idempotency key is invalid")
    return value


def _warnings(value: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or any(type(item) is not str for item in value):
        raise ValueError("activation warnings must be a list of fixed codes")
    result = tuple(sorted(value))
    if len(result) != len(set(result)) or set(result) - _WARNING_CODES:
        raise ValueError("activation warnings contain an unsupported code")
    return result


def _aware_clock(clock: Callable[[], datetime]) -> datetime:
    value = clock()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("promotion clock must return an aware datetime")
    return value.astimezone(UTC)


def _plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _finite(value: object, field: str) -> float:
    if type(value) not in {int, float}:
        raise ValueError(f"{field} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    return result


class PromotionService:
    def __init__(
        self,
        database: Database,
        *,
        clock: Callable[[], datetime] | None = None,
        actor_id: str = "local-user",
    ) -> None:
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))
        self.actor_id = _safe_actor(actor_id)
        database_path = database.engine.url.database
        self.artifact_root = (
            None
            if not database_path
            else Path(database_path).absolute().parent / "strategy-backtest-artifacts"
        )

    def active_strategy(self) -> ActiveStrategyRecord:
        with ResearchUnitOfWork(self.database) as unit:
            active = unit.activations.get_active(DataMode.LIVE)
        if active is None:
            raise PromotionError("activation_conflict")
        return active

    def get_activation(self, activation_id: str) -> StrategyActivationRecord | None:
        with ResearchUnitOfWork(self.database) as unit:
            return unit.activations.get_activation(activation_id)

    def factor_detail(self, factor_version_id: str) -> FactorVersionDetail | None:
        with ResearchUnitOfWork(self.database) as unit:
            return unit.factors.get_detail(factor_version_id)

    def list_factors(
        self,
        limit: int,
        cursor: str | None,
    ) -> tuple[tuple[FactorVersionDetail, ...], str | None]:
        with ResearchUnitOfWork(self.database) as unit:
            records, next_cursor = unit.factors.list_factor_versions(limit, cursor)
            details = tuple(unit.factors.get_summary_detail(record.id) for record in records)
        if any(detail is None for detail in details):
            raise ValueError("persisted factor version disappeared during listing")
        return tuple(detail for detail in details if detail is not None), next_cursor

    def list_factor_evaluations(
        self,
        factor_version_id: str,
        limit: int,
        cursor: str | None,
    ) -> tuple[tuple[FactorEvaluationRecord, ...], str | None] | None:
        with ResearchUnitOfWork(self.database) as unit:
            return unit.factors.list_evaluations(factor_version_id, limit, cursor)

    def list_strategies(
        self,
        limit: int,
        cursor: str | None,
    ) -> tuple[tuple[StrategyPromotionDetail, ...], str | None]:
        with ResearchUnitOfWork(self.database) as unit:
            records, next_cursor = unit.strategies.list_strategy_versions(limit, cursor)
        return tuple(self.strategy_detail(record.id) for record in records), next_cursor

    def strategy_detail(self, strategy_version_id: str) -> StrategyPromotionDetail:
        with ResearchUnitOfWork(self.database) as unit:
            detail = unit.strategies.get_detail(strategy_version_id)
            if detail is None:
                raise KeyError("strategy version was not found")
            events = self._events(unit, strategy_version_id)
            active = unit.activations.get_active(DataMode.LIVE)
            pending = self._pending(unit)
            failure: ResearchFailure | None = None
            evidence: _CandidateEvidence | None = None
            try:
                evidence = self._candidate_evidence(unit, strategy_version_id)
            except PromotionError as error:
                failure = error.failure
            status = self._status(strategy_version_id, events, active, pending)
            eligible = (
                evidence is not None
                and all(gate.state == "passed" for gate in evidence.gates)
                and active is not None
                and active.strategy_version_id != strategy_version_id
                and pending is None
            )
            return StrategyPromotionDetail(
                detail=detail,
                status=status,
                events=events,
                backtest_id=None if evidence is None else evidence.backtest_id,
                scenarios=() if evidence is None else evidence.outcomes,
                metrics=None if evidence is None else evidence.metrics,
                gates=() if evidence is None else evidence.gates,
                required_warnings=() if evidence is None else evidence.required_warnings,
                activation_eligible=eligible,
                failure=failure,
            )

    def overview(self) -> PromotionOverview:
        with ResearchUnitOfWork(self.database) as unit:
            active = unit.activations.get_active(DataMode.LIVE)
            if active is None:
                raise PromotionError("activation_conflict")
            pending = self._pending(unit)
            active_event = unit.activations.get_event(active.activation_event_id)
            if (
                active_event is None
                or active_event.strategy_version_id != active.strategy_version_id
                or active_event.event_type not in {"activated", "reactivated"}
                or type(active_event.payload_json.get("activation_id")) is not str
            ):
                raise PromotionError("activation_conflict")
            active_activation_id = active_event.payload_json["activation_id"]
            assert isinstance(active_activation_id, str)
            active_activation = unit.activations.get_activation(active_activation_id)
            if (
                active_activation is None
                or active_activation.strategy_version_id != active.strategy_version_id
                or active_activation.state != "activated"
                or active_activation.effective_snapshot_id
                != active_event.payload_json.get("effective_snapshot_id")
                or active_activation.effective_signal_batch_id
                != active_event.payload_json.get("effective_signal_batch_id")
            ):
                raise PromotionError("activation_conflict")
            rollback_eligible = (
                pending is None and active_activation.replaced_strategy_version_id is not None
            )
            factor_records, _factor_cursor = unit.factors.list_factor_versions(100, None)
            factor_details = tuple(
                unit.factors.get_summary_detail(record.id) for record in factor_records
            )
            strategies, _strategy_cursor = unit.strategies.list_strategy_versions(100, None)
        if any(detail is None for detail in factor_details):
            raise ValueError("persisted factor version disappeared during overview")
        details = tuple(self.strategy_detail(item.id) for item in strategies)
        return PromotionOverview(
            active_strategy=active,
            active_activation_id=active_activation_id,
            rollback_eligible=rollback_eligible,
            pending_activation=pending,
            factors=tuple(detail for detail in factor_details if detail is not None),
            strategies=details,
        )

    def diff(self, strategy_version_id: str) -> StrategyVersionDiff:
        with ResearchUnitOfWork(self.database) as unit:
            evidence = self._candidate_evidence(unit, strategy_version_id)
        formal_factors = {item.factor_version_id: item for item in evidence.formal.factors}
        candidate_factors = {item.factor_version_id: item for item in evidence.candidate.factors}
        factor_changes = tuple(
            FactorChange(
                factor_version_id=factor_id,
                formal_weight=(
                    None if factor_id not in formal_factors else formal_factors[factor_id].weight
                ),
                candidate_weight=(
                    None
                    if factor_id not in candidate_factors
                    else candidate_factors[factor_id].weight
                ),
                formal_direction=(
                    None if factor_id not in formal_factors else formal_factors[factor_id].direction
                ),
                candidate_direction=(
                    None
                    if factor_id not in candidate_factors
                    else candidate_factors[factor_id].direction
                ),
            )
            for factor_id in sorted(set(formal_factors) | set(candidate_factors))
        )
        candidate_holdings, candidate_cash, candidate_turnover = self._allocation(
            evidence.candidate_result, "candidate"
        )
        formal_holdings, formal_cash, formal_turnover = self._allocation(
            evidence.formal_result, "formal"
        )
        payload = {
            "formal_strategy_version_id": evidence.formal.version.id,
            "candidate_strategy_version_id": evidence.candidate.version.id,
            "factor_changes": [
                {
                    "factor_version_id": item.factor_version_id,
                    "formal_weight": item.formal_weight,
                    "candidate_weight": item.candidate_weight,
                    "formal_direction": item.formal_direction,
                    "candidate_direction": item.candidate_direction,
                }
                for item in factor_changes
            ],
            "target_size": [
                evidence.formal.version.target_size,
                evidence.candidate.version.target_size,
            ],
            "rebalance_rule": [
                evidence.formal.version.rebalance_rule,
                evidence.candidate.version.rebalance_rule,
            ],
            "holdings": {"formal": formal_holdings, "candidate": candidate_holdings},
            "cash": {"formal": formal_cash, "candidate": candidate_cash},
            "turnover": {"formal": formal_turnover, "candidate": candidate_turnover},
            "candidate_evidence_checksum": evidence.checksum,
        }
        return StrategyVersionDiff(
            formal_strategy_version_id=evidence.formal.version.id,
            candidate_strategy_version_id=evidence.candidate.version.id,
            factor_changes=factor_changes,
            target_size=(
                evidence.formal.version.target_size,
                evidence.candidate.version.target_size,
            ),
            rebalance_rule=(
                evidence.formal.version.rebalance_rule,
                evidence.candidate.version.rebalance_rule,
            ),
            holdings=HoldingSideDiff(formal_holdings, candidate_holdings),
            cash=CashSideDiff(formal_cash, candidate_cash),
            formal_turnover=formal_turnover,
            candidate_turnover=candidate_turnover,
            evidence_checksum=canonical_checksum(payload),
        )

    def request_activation(
        self,
        strategy_version_id: str,
        *,
        warnings: Sequence[str],
        note: str,
        idempotency_key: str,
    ) -> StrategyActivationRecord:
        requested_warnings = _warnings(warnings)
        safe_note = _safe_note(note)
        safe_key = _safe_idempotency_key(idempotency_key)
        try:
            with ResearchUnitOfWork(self.database, clock=self.clock) as unit:
                session = unit.session
                assert session is not None
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                existing = session.scalar(
                    select(StrategyActivationORM).where(
                        StrategyActivationORM.idempotency_key == safe_key
                    )
                )
                if existing is not None:
                    return self._existing_request(
                        unit,
                        existing,
                        strategy_version_id=strategy_version_id,
                        warnings=requested_warnings,
                        note=safe_note,
                        rollback_of_activation_id=None,
                    )
                evidence = self._candidate_evidence(unit, strategy_version_id)
                if any(gate.state != "passed" for gate in evidence.gates):
                    raise PromotionError("judge_gate_failed")
                self._assert_shadow_ready(session, evidence)
                if requested_warnings != evidence.required_warnings:
                    raise ValueError("required warning acknowledgements do not match")
                active = unit.activations.get_active(DataMode.LIVE)
                if active is None or active.strategy_version_id == strategy_version_id:
                    raise PromotionError("activation_conflict")
                pending = self._pending(unit)
                if pending is not None:
                    raise PromotionError("activation_conflict")
                now = _aware_clock(self.clock)
                event = self._request_event(
                    unit,
                    strategy_version_id=strategy_version_id,
                    event_type="activation_requested",
                    payload={},
                    idempotency_key=safe_key,
                    created_at=now,
                )
                activation = StrategyActivationRecord(
                    id=canonical_checksum(
                        {
                            "authority": "northstar-strategy-activation-request-v1",
                            "idempotency_key": safe_key,
                        }
                    ),
                    mode=DataMode.LIVE,
                    strategy_version_id=strategy_version_id,
                    replaced_strategy_version_id=active.strategy_version_id,
                    request_event_id=event.id,
                    approved_by=self.actor_id,
                    approved_at=now,
                    evidence_checksum=evidence.checksum,
                    effective_snapshot_id=None,
                    effective_signal_batch_id=None,
                    rollback_of_activation_id=None,
                    state="pending",
                    warnings_json=requested_warnings,
                    note=safe_note,
                    idempotency_key=safe_key,
                    safe_error_json=None,
                    created_at=now,
                    activated_at=None,
                )
                stored = unit.activations.add_activation(activation)
                unit.commit()
                return stored
        except PromotionError:
            raise
        except (ImmutableRecordConflictError, IntegrityError):
            raise PromotionError("activation_conflict") from None

    def request_rollback(
        self,
        activation_id: str,
        *,
        note: str,
        idempotency_key: str,
    ) -> StrategyActivationRecord:
        safe_note = _safe_note(note)
        safe_key = _safe_idempotency_key(idempotency_key)
        try:
            with ResearchUnitOfWork(self.database, clock=self.clock) as unit:
                session = unit.session
                assert session is not None
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                original = unit.activations.get_activation(activation_id)
                existing = session.scalar(
                    select(StrategyActivationORM).where(
                        StrategyActivationORM.idempotency_key == safe_key
                    )
                )
                if existing is not None:
                    if original is None:
                        raise PromotionError("activation_conflict")
                    return self._existing_request(
                        unit,
                        existing,
                        strategy_version_id=original.replaced_strategy_version_id or "",
                        warnings=(),
                        note=safe_note,
                        rollback_of_activation_id=activation_id,
                    )
                if (
                    original is None
                    or original.state != "activated"
                    or original.replaced_strategy_version_id is None
                ):
                    raise PromotionError("activation_conflict")
                active = unit.activations.get_active(DataMode.LIVE)
                if active is None or active.strategy_version_id != original.strategy_version_id:
                    raise PromotionError("activation_conflict")
                active_event = unit.activations.get_event(active.activation_event_id)
                if (
                    active_event is None
                    or active_event.strategy_version_id != original.strategy_version_id
                    or active_event.event_type
                    != (
                        "activated" if original.rollback_of_activation_id is None else "reactivated"
                    )
                    or active_event.payload_json.get("activation_id") != original.id
                    or active_event.payload_json.get("effective_snapshot_id")
                    != original.effective_snapshot_id
                    or active_event.payload_json.get("effective_signal_batch_id")
                    != original.effective_signal_batch_id
                ):
                    raise PromotionError("activation_conflict")
                if unit.strategies.get_detail(original.replaced_strategy_version_id) is None:
                    raise PromotionError("stale_evidence")
                if self._pending(unit) is not None:
                    raise PromotionError("activation_conflict")
                now = _aware_clock(self.clock)
                event = self._request_event(
                    unit,
                    strategy_version_id=original.replaced_strategy_version_id,
                    event_type="rollback_requested",
                    payload={"rollback_of_activation_id": original.id},
                    idempotency_key=safe_key,
                    created_at=now,
                )
                evidence_checksum = canonical_checksum(
                    {
                        "authority": "northstar-strategy-rollback-request-v1",
                        "original_activation_id": original.id,
                        "original_evidence_checksum": original.evidence_checksum,
                        "active_strategy_version_id": active.strategy_version_id,
                        "active_strategy_event_id": active.activation_event_id,
                        "active_strategy_lock_version": active.lock_version,
                        "target_strategy_version_id": original.replaced_strategy_version_id,
                    }
                )
                rollback = StrategyActivationRecord(
                    id=canonical_checksum(
                        {
                            "authority": "northstar-strategy-rollback-request-v1",
                            "idempotency_key": safe_key,
                        }
                    ),
                    mode=DataMode.LIVE,
                    strategy_version_id=original.replaced_strategy_version_id,
                    replaced_strategy_version_id=original.strategy_version_id,
                    request_event_id=event.id,
                    approved_by=self.actor_id,
                    approved_at=now,
                    evidence_checksum=evidence_checksum,
                    effective_snapshot_id=None,
                    effective_signal_batch_id=None,
                    rollback_of_activation_id=original.id,
                    state="pending",
                    warnings_json=(),
                    note=safe_note,
                    idempotency_key=safe_key,
                    safe_error_json=None,
                    created_at=now,
                    activated_at=None,
                )
                stored = unit.activations.add_activation(rollback)
                unit.commit()
                return stored
        except PromotionError:
            raise
        except (ImmutableRecordConflictError, IntegrityError):
            raise PromotionError("activation_conflict") from None

    def _request_event(
        self,
        unit: ResearchUnitOfWork,
        *,
        strategy_version_id: str,
        event_type: str,
        payload: Mapping[str, object],
        idempotency_key: str,
        created_at: datetime,
    ) -> StrategyVersionEventRecord:
        event_key = f"request-event-{canonical_checksum(idempotency_key)}"
        event = StrategyVersionEventRecord(
            id=canonical_checksum(
                {
                    "authority": "northstar-strategy-request-event-v1",
                    "idempotency_key": idempotency_key,
                    "strategy_version_id": strategy_version_id,
                    "event_type": event_type,
                    "payload": payload,
                }
            ),
            strategy_version_id=strategy_version_id,
            mode=DataMode.LIVE,
            event_type=event_type,
            actor_type="user",
            actor_id=self.actor_id,
            payload_json=payload,
            idempotency_key=event_key,
            created_at=created_at,
        )
        return unit.activations.add_event(event)

    def _existing_request(
        self,
        unit: ResearchUnitOfWork,
        row: StrategyActivationORM,
        *,
        strategy_version_id: str,
        warnings: tuple[str, ...],
        note: str,
        rollback_of_activation_id: str | None,
    ) -> StrategyActivationRecord:
        stored = _activation_from_row(row)
        event = (
            None
            if stored.request_event_id is None
            else unit.activations.get_event(stored.request_event_id)
        )
        expected_event_type = (
            "activation_requested" if rollback_of_activation_id is None else "rollback_requested"
        )
        expected_payload = (
            {}
            if rollback_of_activation_id is None
            else {"rollback_of_activation_id": rollback_of_activation_id}
        )
        if (
            stored.strategy_version_id != strategy_version_id
            or stored.rollback_of_activation_id != rollback_of_activation_id
            or stored.warnings_json != warnings
            or stored.note != note
            or stored.approved_by != self.actor_id
            or event is None
            or event.strategy_version_id != strategy_version_id
            or event.event_type != expected_event_type
            or dict(event.payload_json) != expected_payload
        ):
            raise PromotionError("activation_conflict")
        return stored

    def _candidate_evidence(
        self,
        unit: ResearchUnitOfWork,
        strategy_version_id: str,
    ) -> _CandidateEvidence:
        try:
            return self._candidate_evidence_checked(unit, strategy_version_id)
        except PromotionError:
            raise
        except ValueError:
            raise PromotionError("stale_evidence") from None

    def _candidate_evidence_checked(
        self,
        unit: ResearchUnitOfWork,
        strategy_version_id: str,
    ) -> _CandidateEvidence:
        session = unit.session
        assert session is not None
        candidate = unit.strategies.get_detail(strategy_version_id)
        if candidate is None:
            raise PromotionError("judge_gate_failed")
        trial_row = session.scalar(
            select(StrategyBacktestTrialORM)
            .where(StrategyBacktestTrialORM.strategy_version_id == strategy_version_id)
            .order_by(StrategyBacktestTrialORM.sequence.desc())
            .limit(1)
        )
        if trial_row is None:
            raise PromotionError("judge_gate_failed")
        try:
            trial = _validated_strategy_trial_from_row(trial_row)
        except ValueError:
            raise PromotionError("stale_evidence") from None
        completion_row = session.get(StrategyBacktestTrialCompletionORM, trial.id)
        if completion_row is None:
            raise PromotionError("judge_gate_failed")
        try:
            completion = _strategy_trial_completion_from_row(completion_row)
        except ValueError:
            raise PromotionError("stale_evidence") from None
        if completion.status != "completed" or completion.reason_code is not None:
            raise PromotionError("judge_gate_failed")
        active = unit.activations.get_active(DataMode.LIVE)
        if (
            active is None
            or active.strategy_version_id != trial.formal_strategy_version_id
            or active.activation_event_id != trial.active_strategy_event_id
            or active.lock_version != trial.active_strategy_lock_version
        ):
            raise PromotionError("stale_evidence")
        formal = unit.strategies.get_detail(trial.formal_strategy_version_id)
        if formal is None:
            raise PromotionError("stale_evidence")
        if (
            candidate.version.content_checksum != trial.strategy_content_checksum
            or canonical_strategy_content_checksum(candidate.domain)
            != trial.strategy_content_checksum
            or candidate.version.parent_version_id != trial.formal_strategy_version_id
            or formal.version.content_checksum != trial.formal_strategy_content_checksum
            or canonical_strategy_content_checksum(formal.domain)
            != trial.formal_strategy_content_checksum
        ):
            raise PromotionError("stale_evidence")
        context = session.get(ResearchContextSnapshotORM, trial.context_snapshot_id)
        if context is None or context.checksum != trial.context_checksum:
            raise PromotionError("stale_evidence")
        partitions = tuple(
            session.scalars(
                select(BacktestScenarioPartitionORM)
                .where(BacktestScenarioPartitionORM.trial_id == trial.id)
                .order_by(
                    BacktestScenarioPartitionORM.scenario_code,
                    BacktestScenarioPartitionORM.partition,
                )
            ).all()
        )
        if (
            len(partitions) != len(_PROMOTION_SCENARIO_CODES) * len(_PARTITION_CODES)
            or {(row.scenario_code, row.partition) for row in partitions}
            != {
                (scenario, partition)
                for scenario in _PROMOTION_SCENARIO_CODES
                for partition in _PARTITION_CODES
            }
            or any(row.scenario_id is None for row in partitions)
        ):
            raise PromotionError("judge_gate_failed")
        scenario_ids = {row.scenario_id for row in partitions}
        scenarios = tuple(
            session.scalars(
                select(BacktestScenarioORM)
                .where(BacktestScenarioORM.id.in_(scenario_ids))
                .order_by(BacktestScenarioORM.scenario)
            ).all()
        )
        if (
            len(scenarios) != len(_PROMOTION_SCENARIO_CODES)
            or tuple(row.scenario for row in scenarios) != tuple(sorted(_PROMOTION_SCENARIO_CODES))
            or any(
                row.protocol != "promotion" or row.strategy_version_id != strategy_version_id
                for row in scenarios
            )
            or len({row.backtest_id for row in scenarios}) != 1
        ):
            raise PromotionError("stale_evidence")
        scenario_details = tuple(unit.backtests.get_detail(row.id) for row in scenarios)
        if any(detail is None for detail in scenario_details):
            raise PromotionError("stale_evidence")
        backtest_id = scenarios[0].backtest_id
        parent = session.get(BacktestORM, backtest_id)
        if parent is None:
            raise PromotionError("stale_evidence")
        parent_payload = {
            "id": parent.id,
            "snapshot_id": parent.snapshot_id,
            "mode": parent.mode,
            "strategy": parent.strategy,
            "strategy_version_id": parent.strategy_version_id,
            "parameters": parent.parameters_json,
            "metrics": parent.metrics_json,
        }
        if (
            parent.mode != "live"
            or parent.strategy_version_id != strategy_version_id
            or parent.strategy != strategy_version_id
            or parent.checksum != canonical_checksum(parent_payload)
        ):
            raise PromotionError("stale_evidence")
        parameters = parent.parameters_json
        expected_parameter_keys = {
            "schema_version",
            "protocol",
            "policy_version",
            "context_snapshot_id",
            "context_checksum",
            "strategy_input_checksum",
            "evidence_checksum",
            "calendar_checksum",
            "initial_cash",
            "initial_portfolio_policy",
            "return_axis_policy",
            "formal_strategy_version_id",
            "formal_strategy_content_checksum",
            "formal_evidence_checksum",
            "scenario_specs",
        }
        if (
            set(parameters) != expected_parameter_keys
            or parameters["schema_version"] != 1
            or parameters["protocol"] != "promotion"
            or parameters["policy_version"] != FACTOR_PROMOTION_V1.version
            or parameters["context_snapshot_id"] != trial.context_snapshot_id
            or parameters["context_checksum"] != trial.context_checksum
            or parameters["formal_strategy_version_id"] != trial.formal_strategy_version_id
            or parameters["formal_strategy_content_checksum"]
            != trial.formal_strategy_content_checksum
            or parameters["formal_evidence_checksum"] != trial.formal_evidence_checksum
            or parameters["initial_cash"] != 1_000_000.0
            or parameters["initial_portfolio_policy"] != "reset_cash_each_partition"
            or parameters["return_axis_policy"] != "initial_nav_then_exact_xnys_daily"
            or parameters["scenario_specs"]
            != [
                {
                    "code": item.code,
                    "execution": item.execution,
                    "cost_bps": item.cost_bps,
                    "delay_sessions": item.delay_sessions,
                }
                for item in PROMOTION_SCENARIOS
            ]
        ):
            raise PromotionError("stale_evidence")
        metrics_json = parent.metrics_json
        if (
            set(metrics_json)
            != {
                "schema_version",
                "promotion_metrics",
                "gates",
                "deflated_sharpe_evidence",
                "scenario_results",
            }
            or metrics_json["schema_version"] != 1
        ):
            raise PromotionError("stale_evidence")
        raw_metrics = metrics_json["promotion_metrics"]
        if not isinstance(raw_metrics, Mapping):
            raise PromotionError("stale_evidence")
        try:
            promotion_metrics = StrategyPromotionMetrics(**dict(raw_metrics))  # type: ignore[arg-type]
            gates = evaluate_strategy_gates(promotion_metrics)
            stored_dsr = StrategyDsrEvidence.from_json(metrics_json["deflated_sharpe_evidence"])
        except (TypeError, ValueError):
            raise PromotionError("stale_evidence") from None
        expected_gates = [
            {
                "code": gate.code,
                "state": gate.state,
                "actual": gate.actual,
                "threshold": gate.threshold,
                "reason": gate.reason,
            }
            for gate in gates
        ]
        if (
            metrics_json["gates"] != expected_gates
            or completion.gates_checksum != _gates_checksum(gates)
            or completion.dsr_evidence != stored_dsr
            or stored_dsr.trial_count != trial.sequence
            or completion.strategy_content_checksum != trial.strategy_content_checksum
            or completion.context_checksum != trial.context_checksum
            or completion.input_checksum != parameters["strategy_input_checksum"]
            or completion.evidence_checksum != parameters["evidence_checksum"]
            or completion.formal_evidence_checksum != parameters["formal_evidence_checksum"]
        ):
            raise PromotionError("stale_evidence")
        outcomes = self._outcomes(metrics_json["scenario_results"])
        partition_by_key = {(row.scenario_code, row.partition): row for row in partitions}
        if completion.scenario_results_checksum != _scenario_outcomes_checksum(outcomes) or any(
            not self._outcome_matches_partitions(outcome, partition_by_key) for outcome in outcomes
        ):
            raise PromotionError("stale_evidence")
        expected_completion_checksum = canonical_checksum(
            {
                "authority": "northstar-strategy-backtest-trial-completion-v1",
                "trial_id": trial.id,
                "reservation_checksum": trial.reservation_checksum,
                "status": completion.status,
                "reason_code": completion.reason_code,
                "scenario_results_checksum": completion.scenario_results_checksum,
                "gates_checksum": completion.gates_checksum,
                "strategy_content_checksum": completion.strategy_content_checksum,
                "context_checksum": completion.context_checksum,
                "input_checksum": completion.input_checksum,
                "evidence_checksum": completion.evidence_checksum,
                "formal_evidence_checksum": completion.formal_evidence_checksum,
                "dsr_evidence": completion.dsr_evidence.to_json(),
            }
        )
        if completion.completion_checksum != expected_completion_checksum:
            raise PromotionError("stale_evidence")
        for row in partitions:
            self._validate_partition(row, trial, backtest_id)
        base_holdout = next(
            row
            for row in partitions
            if row.scenario_code == "base_open" and row.partition == "final_holdout"
        )
        self._allocation(base_holdout.candidate_result_json, "candidate")
        self._allocation(base_holdout.formal_result_json, "formal")
        required_warnings = self._required_warnings(unit, candidate)
        capital_readiness_checksum = self._capital_readiness_checksum(
            session,
            strategy_version_id=candidate.version.id,
            context_snapshot_id=trial.context_snapshot_id,
        )
        evidence_checksum = canonical_checksum(
            {
                "authority": "northstar-promotion-request-evidence-v1",
                "candidate_strategy_version_id": candidate.version.id,
                "candidate_content_checksum": candidate.version.content_checksum,
                "formal_strategy_version_id": formal.version.id,
                "formal_content_checksum": formal.version.content_checksum,
                "active_strategy_event_id": active.activation_event_id,
                "active_strategy_lock_version": active.lock_version,
                "backtest_id": parent.id,
                "backtest_checksum": parent.checksum,
                "trial_id": trial.id,
                "reservation_checksum": trial.reservation_checksum,
                "completion_checksum": completion.completion_checksum,
                "partition_checksums": [row.checksum for row in partitions],
                "capital_readiness_checksum": capital_readiness_checksum,
                "required_warnings": list(required_warnings),
            }
        )
        return _CandidateEvidence(
            candidate=candidate,
            formal=formal,
            backtest_id=backtest_id,
            trial_id=trial.id,
            context_snapshot_id=trial.context_snapshot_id,
            outcomes=outcomes,
            metrics=promotion_metrics,
            gates=gates,
            required_warnings=required_warnings,
            candidate_result=base_holdout.candidate_result_json,
            formal_result=base_holdout.formal_result_json,
            capital_readiness_checksum=capital_readiness_checksum,
            checksum=evidence_checksum,
        )

    @staticmethod
    def _capital_readiness_checksum(
        session,  # type: ignore[no-untyped-def]
        *,
        strategy_version_id: str,
        context_snapshot_id: str,
    ) -> str:
        row = session.scalar(
            select(CapitalReadinessAssessmentORM)
            .where(
                CapitalReadinessAssessmentORM.strategy_version_id == strategy_version_id,
                CapitalReadinessAssessmentORM.context_snapshot_id == context_snapshot_id,
            )
            .order_by(
                CapitalReadinessAssessmentORM.created_at.desc(),
                CapitalReadinessAssessmentORM.id.desc(),
            )
            .limit(1)
        )
        if row is None:
            raise PromotionError("shadow_evidence_incomplete")
        expected = canonical_checksum(
            {
                "authority": "capital-reference-assessment-v1",
                "strategy_version_id": row.strategy_version_id,
                "context_snapshot_id": row.context_snapshot_id,
                "qlib_run_id": row.qlib_run_id,
                "inputs": row.inputs_json,
                "assessment": {
                    "policy_version": row.policy_version,
                    "state": row.state,
                    "ready": row.ready,
                    "gates": row.gates_json,
                },
            }
        )
        if row.checksum != expected:
            raise PromotionError("stale_evidence")
        gates = {
            gate.get("code"): gate
            for gate in row.gates_json
            if isinstance(gate, Mapping) and type(gate.get("code")) is str
        }
        required = {"shadow_observations", "shadow_duration", "shadow_tracking_error"}
        if (
            row.policy_version != "capital-reference-v1"
            or row.state != "capital_reference_ready"
            or row.ready is not True
            or not required <= set(gates)
            or any(gates[code].get("passed") is not True for code in required)
        ):
            raise PromotionError("shadow_evidence_incomplete")
        return row.checksum

    @staticmethod
    def _assert_shadow_ready(session, evidence: _CandidateEvidence) -> None:  # type: ignore[no-untyped-def]
        observed = PromotionService._capital_readiness_checksum(
            session,
            strategy_version_id=evidence.candidate.version.id,
            context_snapshot_id=evidence.context_snapshot_id,
        )
        if observed != evidence.capital_readiness_checksum:
            raise PromotionError("stale_evidence")

    def _validate_partition(
        self,
        row: BacktestScenarioPartitionORM,
        trial,  # type: ignore[no-untyped-def]
        backtest_id: str,
    ) -> None:
        scenario = next(item for item in PROMOTION_SCENARIOS if item.code == row.scenario_code)
        authority = row.authority_json
        if (
            authority.get("candidate_strategy_version_id") != trial.strategy_version_id
            or authority.get("candidate_content_checksum") != trial.strategy_content_checksum
            or authority.get("formal_strategy_version_id") != trial.formal_strategy_version_id
            or authority.get("formal_content_checksum") != trial.formal_strategy_content_checksum
            or authority.get("active_strategy_event_id") != trial.active_strategy_event_id
            or authority.get("active_strategy_lock_version") != trial.active_strategy_lock_version
            or authority.get("context_snapshot_id") != trial.context_snapshot_id
            or authority.get("context_checksum") != trial.context_checksum
            or authority.get("scenario") != row.scenario_code
            or authority.get("partition") != row.partition
        ):
            raise PromotionError("stale_evidence")
        if (
            row.axis_checksum != canonical_checksum(tuple(row.axis_json))
            or row.candidate_result_json.get("checksum") != row.candidate_result_checksum
            or row.formal_result_json.get("checksum") != row.formal_result_checksum
        ):
            raise PromotionError("stale_evidence")
        row_payload = {
            "schema_version": 1,
            "backtest_id": backtest_id,
            "trial_id": row.trial_id,
            "scenario_id": row.scenario_id,
            "scenario": row.scenario_code,
            "partition": row.partition,
            "axis": row.axis_json,
            "axis_checksum": row.axis_checksum,
            "candidate": row.candidate_result_json,
            "formal": row.formal_result_json,
            "metrics": row.comparison_metrics_json,
            "authority": row.authority_json,
            "artifact_manifest": row.artifact_manifest_json,
        }
        if canonical_checksum(row_payload) != row.checksum:
            raise PromotionError("stale_evidence")
        manifest = row.artifact_manifest_json
        if set(manifest) != {"schema_version", "relative_path", "bytes", "checksum"}:
            raise PromotionError("stale_evidence")
        if self.artifact_root is None or self.artifact_root.is_symlink():
            raise PromotionError("stale_evidence")
        relative = manifest["relative_path"]
        if type(relative) is not str:
            raise PromotionError("stale_evidence")
        relative_path = PurePosixPath(relative)
        if relative_path.is_absolute() or ".." in relative_path.parts:
            raise PromotionError("stale_evidence")
        root = self.artifact_root.resolve()
        lexical_artifact = root / Path(*relative_path.parts)
        current = root
        for part in relative_path.parts:
            current = current / part
            if current.is_symlink():
                raise PromotionError("stale_evidence")
        artifact = lexical_artifact.resolve()
        if root not in artifact.parents or artifact.is_symlink() or not artifact.is_file():
            raise PromotionError("stale_evidence")
        stat = artifact.stat()
        if not os.path.isfile(artifact) or stat.st_nlink != 1:
            raise PromotionError("stale_evidence")
        content = artifact.read_bytes()
        if (
            type(manifest["bytes"]) is not int
            or len(content) != manifest["bytes"]
            or type(manifest["checksum"]) is not str
            or hashlib.sha256(content).hexdigest() != manifest["checksum"]
        ):
            raise PromotionError("stale_evidence")
        try:
            artifact_payload = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise PromotionError("stale_evidence") from None
        expected_artifact_payload = dict(row_payload)
        expected_artifact_payload.pop("artifact_manifest")
        if artifact_payload != _plain(expected_artifact_payload):
            raise PromotionError("stale_evidence")
        scenario_json = row.candidate_result_json.get("scenario")
        if not isinstance(scenario_json, Mapping) or (
            scenario_json.get("execution") != scenario.execution
            or _finite(scenario_json.get("commission_bps"), "scenario cost") != scenario.cost_bps
        ):
            raise PromotionError("stale_evidence")

    @staticmethod
    def _outcome_matches_partitions(
        outcome: ScenarioOutcome,
        rows: Mapping[tuple[str, str], BacktestScenarioPartitionORM],
    ) -> bool:
        full = rows[(outcome.code, "full")]
        holdout = rows[(outcome.code, "final_holdout")]
        folds = tuple(rows[(outcome.code, f"walk_forward_{index}")] for index in range(1, 6))
        return (
            outcome.full_checksum == full.candidate_result_checksum
            and outcome.formal_full_checksum == full.formal_result_checksum
            and outcome.fold_checksums == tuple(row.candidate_result_checksum for row in folds)
            and outcome.formal_fold_checksums == tuple(row.formal_result_checksum for row in folds)
            and outcome.holdout_checksum == holdout.candidate_result_checksum
            and outcome.formal_holdout_checksum == holdout.formal_result_checksum
        )

    @staticmethod
    def _outcomes(value: object) -> tuple[ScenarioOutcome, ...]:
        if not isinstance(value, Mapping) or set(value) != set(_PROMOTION_SCENARIO_CODES):
            raise PromotionError("stale_evidence")
        outcomes: list[ScenarioOutcome] = []
        for code in _PROMOTION_SCENARIO_CODES:
            item = value[code]
            if not isinstance(item, Mapping) or set(item) != {
                "full",
                "folds",
                "final_holdout",
            }:
                raise PromotionError("stale_evidence")
            full = item["full"]
            folds = item["folds"]
            holdout = item["final_holdout"]
            if (
                not isinstance(full, Mapping)
                or set(full) != {"candidate", "formal"}
                or not isinstance(holdout, Mapping)
                or set(holdout) != {"candidate", "formal"}
                or not isinstance(folds, list)
                or len(folds) != 5
                or any(
                    not isinstance(fold, Mapping) or set(fold) != {"candidate", "formal"}
                    for fold in folds
                )
            ):
                raise PromotionError("stale_evidence")
            checksums = (
                full["candidate"],
                full["formal"],
                holdout["candidate"],
                holdout["formal"],
                *(fold[side] for fold in folds for side in ("candidate", "formal")),
            )
            if any(type(checksum) is not str or len(checksum) != 64 for checksum in checksums):
                raise PromotionError("stale_evidence")
            outcomes.append(
                ScenarioOutcome(
                    code=code,
                    status="completed",
                    reason_code=None,
                    full_checksum=full["candidate"],  # type: ignore[arg-type]
                    fold_checksums=tuple(fold["candidate"] for fold in folds),  # type: ignore[misc]
                    holdout_checksum=holdout["candidate"],  # type: ignore[arg-type]
                    formal_full_checksum=full["formal"],  # type: ignore[arg-type]
                    formal_fold_checksums=tuple(fold["formal"] for fold in folds),  # type: ignore[misc]
                    formal_holdout_checksum=holdout["formal"],  # type: ignore[arg-type]
                )
            )
        return tuple(outcomes)

    @staticmethod
    def _required_warnings(
        unit: ResearchUnitOfWork,
        candidate: StrategyVersionDetail,
    ) -> tuple[str, ...]:
        warnings: set[str] = set()
        for factor in candidate.factors:
            detail = unit.factors.get_summary_detail(factor.factor_version_id)
            if detail is None or not detail.evaluations:
                continue
            latest = detail.evaluations[-1]
            if any(
                gate.get("code") == "optional_source_coverage" and gate.get("state") == "warning"
                for gate in latest.gates_json
            ):
                warnings.add("optional_provider_coverage")
        return tuple(sorted(warnings))

    @staticmethod
    def _allocation(
        result: Mapping[str, object], field: str
    ) -> tuple[tuple[tuple[str, float], ...], float, float]:
        if result.get("status") != "completed":
            raise ValueError(f"{field} result is incomplete")
        daily = result.get("daily")
        if not isinstance(daily, list) or not daily or not isinstance(daily[-1], Mapping):
            raise ValueError(f"{field} result lacks allocation evidence")
        point = daily[-1]
        raw_holdings = point.get("holdings")
        if not isinstance(raw_holdings, list):
            raise ValueError(f"{field} holdings are invalid")
        holdings: list[tuple[str, float]] = []
        for item in raw_holdings:
            if (
                not isinstance(item, list)
                or len(item) != 2
                or type(item[0]) is not str
                or not item[0]
            ):
                raise ValueError(f"{field} holdings are invalid")
            holdings.append((item[0], _finite(item[1], f"{field} shares")))
        if tuple(sorted(holdings)) != tuple(holdings) or len({item[0] for item in holdings}) != len(
            holdings
        ):
            raise ValueError(f"{field} holdings are not canonical")
        cash = _finite(point.get("cash"), f"{field} cash")
        turnover = _finite(result.get("turnover"), f"{field} turnover")
        return tuple(holdings), cash, turnover

    @staticmethod
    def _events(
        unit: ResearchUnitOfWork, strategy_version_id: str
    ) -> tuple[StrategyVersionEventRecord, ...]:
        assert unit.session is not None
        rows = unit.session.scalars(
            select(StrategyVersionEventORM)
            .where(StrategyVersionEventORM.strategy_version_id == strategy_version_id)
            .order_by(StrategyVersionEventORM.created_at, StrategyVersionEventORM.id)
        ).all()
        return tuple(unit.activations.get_event(row.id) for row in rows)  # type: ignore[return-value]

    @staticmethod
    def _pending(unit: ResearchUnitOfWork) -> StrategyActivationRecord | None:
        assert unit.session is not None
        row = unit.session.scalar(
            select(StrategyActivationORM)
            .where(StrategyActivationORM.mode == "live", StrategyActivationORM.state == "pending")
            .order_by(StrategyActivationORM.created_at, StrategyActivationORM.id)
        )
        return None if row is None else unit.activations.get_activation(row.id)

    @staticmethod
    def _status(
        strategy_version_id: str,
        events: tuple[StrategyVersionEventRecord, ...],
        active: ActiveStrategyRecord | None,
        pending: StrategyActivationRecord | None,
    ) -> str:
        if strategy_version_id == REFERENCE_BASELINE_STRATEGY_ID:
            return "reference"
        if active is not None and active.strategy_version_id == strategy_version_id:
            return "formal"
        if pending is not None and pending.strategy_version_id == strategy_version_id:
            return "pending"
        if not events:
            return "candidate"
        return {
            "created": "candidate",
            "validation_started": "validating",
            "validation_failed": "rejected",
            "shadow_started": "shadow",
            "paper_ready": "paper_ready",
            "activation_requested": "pending",
            "activated": "formal",
            "superseded": "retired",
            "rejected": "rejected",
            "rollback_requested": "rollback_pending",
            "reactivated": "formal",
        }[events[-1].event_type]


__all__ = [
    "CashSideDiff",
    "FactorChange",
    "HoldingSideDiff",
    "PromotionError",
    "PromotionOverview",
    "PromotionService",
    "StrategyPromotionDetail",
    "StrategyVersionDiff",
]
