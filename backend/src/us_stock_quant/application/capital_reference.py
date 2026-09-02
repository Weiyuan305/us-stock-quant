from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import shutil
import stat
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import numpy as np
import pandas as pd
from sqlalchemy import select

from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.capital_readiness import (
    CapitalReferenceInputs,
    PboEvidence,
    assess_capital_readiness,
    deflated_sharpe_ratio,
    probability_of_backtest_overfitting,
)
from us_stock_quant.domain.decision_risk import quarter_kelly_cap
from us_stock_quant.domain.factor_lifecycle import FactorLifecycleState
from us_stock_quant.domain.market_validation import (
    calibrate_execution_model,
    evaluate_regime_stress,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import PortfolioBacktestEvidenceBundle
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    CapitalReadinessAssessmentORM,
    DataLicenseAttestationORM,
    ExecutionObservationORM,
    QlibValidationRunORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    SignalBatchORM,
    SignalORM,
    SignalOutcomeORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
    StrategyVersionEventORM,
    StrategyVersionORM,
)
from us_stock_quant.infrastructure.qlib_adapter import (
    QlibAdapter,
    QlibRunRequest,
    QlibRunResult,
)
from us_stock_quant.infrastructure.research_artifacts import _reject_symlink_ancestors

_SEEDS = tuple(range(20))
_FEATURE_FAMILY = "qlib-alpha158-v1"
_INITIAL_CASH = 1_000_000.0
_MAX_ARTIFACT_FILES = 20_000
_MAX_ARTIFACT_BYTES = 4 * 1024 * 1024 * 1024
_STRATEGY_GATE_CODES = (
    "positive_holdout_sharpe",
    "sharpe_improvement",
    "net_return_improvement",
    "drawdown_tolerance",
    "walk_forward_majority",
    "cost_30bps_ir",
    "stress_50bps",
    "delay_resilience",
    "breakeven_cost",
    "adv_capacity",
    "portfolio_validity",
    "deflated_sharpe",
)


class CapitalEvidenceRepository(Protocol):
    def load(self, context_snapshot_id: str) -> PortfolioBacktestEvidenceBundle: ...


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _db_time(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _finite(value: object, field: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be finite")
    normalized = float(value)
    if not math.isfinite(normalized) or (positive and normalized <= 0):
        raise ValueError(f"{field} must be finite")
    return normalized


def _safe_id(value: object, field: str) -> str:
    if type(value) is not str or not value or value != value.strip() or len(value) > 64:
        raise ValueError(f"{field} is invalid")
    return value


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain_json(item) for item in value]
    return value


def _daily_return_series(payload: object) -> pd.Series:
    if not isinstance(payload, Mapping):
        return pd.Series(dtype=float)
    daily = payload.get("daily")
    if not isinstance(daily, list) or len(daily) < 2:
        return pd.Series(dtype=float)
    previous = _INITIAL_CASH
    returns: list[float] = []
    sessions: list[date] = []
    prior_session: date | None = None
    calendar = TradingCalendar()
    for item in daily:
        if not isinstance(item, Mapping) or not {"session", "nav"} <= set(item):
            return pd.Series(dtype=float)
        try:
            session = date.fromisoformat(str(item["session"]))
        except ValueError:
            return pd.Series(dtype=float)
        nav = _finite(item["nav"], "backtest NAV", positive=True)
        if not calendar.is_session(session) or (
            prior_session is not None and calendar.next_session(prior_session) != session
        ):
            return pd.Series(dtype=float)
        sessions.append(session)
        returns.append(nav / previous - 1.0)
        previous = nav
        prior_session = session
    return pd.Series(returns, index=pd.Index(sessions, name="session"), dtype=float)


def _daily_returns(payload: object) -> tuple[float, ...]:
    return tuple(_daily_return_series(payload).tolist())


def _annualized_sharpe(values: Sequence[float]) -> float:
    array = np.asarray(values, dtype=float)
    if len(array) < 2 or float(np.std(array, ddof=1)) <= np.finfo(float).eps:
        return 0.0
    return float(np.mean(array) / np.std(array, ddof=1) * math.sqrt(252.0))


def _block_sharpes(values: Sequence[float], blocks: int = 10) -> tuple[float, ...]:
    if len(values) < blocks:
        return (0.0,) * blocks
    return tuple(_annualized_sharpe(block) for block in np.array_split(values, blocks))


class CapitalReferenceService:
    """Builds auditable research evidence; it never submits or simulates an order."""

    def __init__(
        self,
        database: Database,
        evidence_repository: CapitalEvidenceRepository,
        artifact_root: Path,
        *,
        qlib: QlibAdapter | None = None,
        factor_lifecycle: FactorLifecycleService | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.database = database
        self.evidence_repository = evidence_repository
        root = Path(os.path.abspath(os.fspath(artifact_root)))
        _reject_symlink_ancestors(root)
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        _reject_symlink_ancestors(root)
        metadata = os.lstat(root)
        if not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("capital artifact root must be a directory")
        self.artifact_root = root
        self.qlib = qlib or QlibAdapter()
        self.factor_lifecycle = factor_lifecycle
        self.clock = clock

    def latest(self, strategy_version_id: str | None = None) -> dict[str, object] | None:
        with self.database.session_factory() as session:
            statement = select(CapitalReadinessAssessmentORM).order_by(
                CapitalReadinessAssessmentORM.created_at.desc(),
                CapitalReadinessAssessmentORM.id.desc(),
            )
            if strategy_version_id is not None:
                statement = statement.where(
                    CapitalReadinessAssessmentORM.strategy_version_id
                    == _safe_id(strategy_version_id, "strategy version id")
                )
            row = session.scalar(statement.limit(1))
            return None if row is None else self._assessment_json(row)

    def qlib_status(self, strategy_version_id: str | None = None) -> dict[str, object]:
        with self.database.session_factory() as session:
            statement = select(QlibValidationRunORM).order_by(
                QlibValidationRunORM.created_at.desc(), QlibValidationRunORM.id.desc()
            )
            if strategy_version_id is not None:
                statement = statement.where(
                    QlibValidationRunORM.strategy_version_id
                    == _safe_id(strategy_version_id, "strategy version id")
                )
            row = session.scalar(statement.limit(1))
        return {
            **self.qlib.status(),
            "latest": None if row is None else self._qlib_json(row),
        }

    def record_data_license_attestation(
        self,
        *,
        provider: str,
        terms_url: str,
        document_checksum: str,
        expires_at: datetime,
        private_research_permitted: bool,
    ) -> dict[str, object]:
        exact_provider = self._license_provider(provider)
        exact_url = self._license_url(terms_url)
        if (
            type(document_checksum) is not str
            or len(document_checksum) != 64
            or any(character not in "0123456789abcdef" for character in document_checksum)
        ):
            raise ValueError("license document checksum is invalid")
        if private_research_permitted is not True:
            raise ValueError("license attestation must explicitly permit private research")
        created_at = _aware(self.clock(), "license attestation clock")
        expiry = _aware(expires_at, "license expiry")
        if expiry <= created_at:
            raise ValueError("license attestation is expired")
        payload = {
            "authority": "user-attested-data-license-v1",
            "provider": exact_provider,
            "usage_scope": "private_research",
            "terms_url": exact_url,
            "document_checksum": document_checksum,
            "private_research_permitted": True,
            "source": "user_attested",
            "expires_at": expiry,
        }
        checksum = canonical_checksum(payload)
        with self.database.session_factory.begin() as session:
            existing = session.scalar(
                select(DataLicenseAttestationORM).where(
                    DataLicenseAttestationORM.checksum == checksum
                )
            )
            if existing is None:
                existing = DataLicenseAttestationORM(
                    id=checksum,
                    provider=exact_provider,
                    usage_scope="private_research",
                    terms_url=exact_url,
                    document_checksum=document_checksum,
                    private_research_permitted=True,
                    source="user_attested",
                    checksum=checksum,
                    expires_at=expiry,
                    created_at=created_at,
                )
                session.add(existing)
                session.flush()
            return self._license_json(existing)

    def validate_authority(self, strategy_version_id: str, context_snapshot_id: str) -> None:
        self._validate_context_binding(strategy_version_id, context_snapshot_id)

    def record_execution_observation(
        self,
        *,
        strategy_version_id: str,
        signal_id: str,
        executed_at: datetime,
        shares: float,
        fill_price: float,
        fees: float,
    ) -> dict[str, object]:
        strategy_id = _safe_id(strategy_version_id, "strategy version id")
        exact_signal_id = _safe_id(signal_id, "signal id")
        observed_at = _aware(executed_at, "execution time")
        recorded_at = _aware(self.clock(), "capital reference clock")
        exact_shares = _finite(shares, "execution shares", positive=True)
        exact_fill = _finite(fill_price, "execution fill price", positive=True)
        exact_fees = _finite(fees, "execution fees")
        if exact_fees < 0 or exact_fees > exact_shares * exact_fill:
            raise ValueError("execution fees are invalid")
        with self.database.session_factory.begin() as session:
            strategy = session.get(StrategyVersionORM, strategy_id)
            signal = session.get(SignalORM, exact_signal_id)
            batch = session.get(SignalBatchORM, signal.batch_id) if signal is not None else None
            if strategy is None or signal is None or batch is None:
                raise KeyError("execution evidence authority is missing")
            if batch.mode != "live" or batch.strategy_version_id != strategy_id:
                raise ValueError("execution signal is not bound to the LIVE strategy")
            if signal.action != "add":
                raise ValueError("execution observation requires an actionable add signal")
            if signal.reference_price is None:
                raise ValueError("execution signal has no immutable reference price")
            calendar = TradingCalendar()
            execution_session = calendar.next_session(batch.session)
            decision_at = _db_time(batch.created_at)
            signal_close = _aware(
                calendar._calendar.session_close(  # noqa: SLF001
                    pd.Timestamp(batch.session)
                ).to_pydatetime(),
                "signal session close",
            )
            earliest = max(decision_at, signal_close)
            deadline = _aware(
                calendar._calendar.session_close(  # noqa: SLF001
                    pd.Timestamp(execution_session)
                ).to_pydatetime(),
                "execution calibration deadline",
            )
            if observed_at < earliest or observed_at > deadline or observed_at > recorded_at:
                raise ValueError("execution time is outside the signal calibration window")
            reference = _finite(signal.reference_price, "signal reference price", positive=True)
            payload = {
                "authority": "user-confirmed-execution-observation-v1",
                "strategy_version_id": strategy_id,
                "signal_id": exact_signal_id,
                "executed_at": observed_at,
                "shares": exact_shares,
                "reference_price": reference,
                "fill_price": exact_fill,
                "fees": exact_fees,
                "source": "user_confirmed",
            }
            checksum = canonical_checksum(payload)
            existing = session.scalar(
                select(ExecutionObservationORM).where(ExecutionObservationORM.checksum == checksum)
            )
            if existing is not None:
                return self._execution_json(existing)
            row = ExecutionObservationORM(
                id=f"execution-{checksum[:24]}",
                strategy_version_id=strategy_id,
                signal_id=exact_signal_id,
                executed_at=observed_at,
                shares=exact_shares,
                reference_price=reference,
                fill_price=exact_fill,
                fees=exact_fees,
                source="user_confirmed",
                checksum=checksum,
                created_at=recorded_at,
            )
            session.add(row)
            session.flush()
            return self._execution_json(row)

    def run_qlib(self, strategy_version_id: str, context_snapshot_id: str) -> dict[str, object]:
        strategy_id, context_id = self._validate_context_binding(
            strategy_version_id, context_snapshot_id
        )
        evidence = self.evidence_repository.load(context_id)
        evidence.validate()
        self._assert_evidence_binding(evidence, context_id)
        frame = self._qlib_frame(evidence)
        sessions = tuple(sorted(pd.Timestamp(item).date() for item in frame["session"].unique()))
        if len(sessions) < 685:
            split_indexes = (max(1, len(sessions) // 3), max(2, 2 * len(sessions) // 3), -1)
        else:
            split_indexes = (len(sessions) - 505, len(sessions) - 253, -1)
        train_end, validation_end, test_end = (
            sessions[index].isoformat() for index in split_indexes
        )
        dataset_checksum = self._dataset_checksum(frame)
        identity = {
            "context_snapshot_id": context_id,
            "dataset_checksum": dataset_checksum,
            "feature_family": _FEATURE_FAMILY,
            "train_end": train_end,
            "validation_end": validation_end,
            "test_end": test_end,
            "seeds": list(_SEEDS),
        }
        request_checksum = canonical_checksum(identity)
        root = self.artifact_root / f"qlib-{request_checksum[:24]}"
        staging = self.artifact_root / f".{root.name}.staging"
        with self._qlib_lock(request_checksum):
            existing = self._existing_qlib(request_checksum)
            if existing is not None:
                return existing
            if root.exists() or root.is_symlink():
                request, result = self._recover_qlib(root, identity, frame)
                return self._persist_qlib(strategy_id, context_id, request, result)
            if staging.exists() or staging.is_symlink():
                self._discard_owned_staging(staging)
            staging.mkdir(mode=0o700)
            self._fsync_directory(self.artifact_root)
            dataset = staging / "dataset.parquet"
            frame.to_parquet(dataset, index=False)
            self._fsync_file(dataset)
            request = QlibRunRequest(
                root=staging,
                dataset_path=dataset,
                context_snapshot_id=context_id,
                dataset_checksum=dataset_checksum,
                feature_family=_FEATURE_FAMILY,
                train_end=train_end,
                validation_end=validation_end,
                test_end=test_end,
                seeds=_SEEDS,
            )
            if len(sessions) < 685:
                result = QlibRunResult.incomplete(
                    request, status="unavailable", reason_code="insufficient_qlib_history"
                )
            elif evidence.bars.corporate_actions.status != "complete":
                result = QlibRunResult.incomplete(
                    request,
                    status="unavailable",
                    reason_code="corporate_action_evidence_unavailable",
                )
            elif not evidence.bars.has_vwap:
                result = QlibRunResult.incomplete(
                    request,
                    status="unavailable",
                    reason_code="authoritative_vwap_unavailable",
                )
            else:
                result = self.qlib.run(request)
            self._write_json_exclusive(staging / "capital-request.json", request.to_json())
            self._write_json_exclusive(staging / "capital-result.json", result.to_json())
            self._fsync_directory(staging)
            os.replace(staging, root)
            self._fsync_directory(self.artifact_root)
            published_arguments = request.to_constructor()
            published_arguments.update({"root": root, "dataset_path": root / "dataset.parquet"})
            published_request = QlibRunRequest(**published_arguments)  # type: ignore[arg-type]
            return self._persist_qlib(strategy_id, context_id, published_request, result)

    @contextmanager
    def _qlib_lock(self, request_checksum: str):  # type: ignore[no-untyped-def]
        path = self.artifact_root / f".qlib-{request_checksum[:24]}.lock"
        descriptor = os.open(
            path,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
            0o600,
        )
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("Qlib execution lock is unsafe")
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _existing_qlib(self, request_checksum: str) -> dict[str, object] | None:
        with self.database.session_factory() as session:
            existing = session.scalar(
                select(QlibValidationRunORM).where(
                    QlibValidationRunORM.request_checksum == request_checksum
                )
            )
            if existing is None:
                return None
            self._verify_artifact_manifest(existing.artifact_manifest_json)
            return self._qlib_json(existing)

    def _recover_qlib(
        self,
        root: Path,
        identity: Mapping[str, object],
        expected_frame: pd.DataFrame,
    ) -> tuple[QlibRunRequest, QlibRunResult]:
        metadata = os.lstat(root)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("published Qlib artifact root is unsafe")
        request_payload = self._read_json(root / "capital-request.json")
        result_payload = self._read_json(root / "capital-result.json")
        if set(request_payload) != {
            "context_snapshot_id",
            "dataset_checksum",
            "feature_family",
            "train_end",
            "validation_end",
            "test_end",
            "seeds",
            "dataset_path",
            "checksum",
        }:
            raise ValueError("published Qlib request is invalid")
        seeds = request_payload["seeds"]
        if not isinstance(seeds, list) or request_payload["dataset_path"] != "dataset.parquet":
            raise ValueError("published Qlib request is invalid")
        request = QlibRunRequest(
            root=root,
            dataset_path=root / "dataset.parquet",
            context_snapshot_id=request_payload["context_snapshot_id"],  # type: ignore[arg-type]
            dataset_checksum=request_payload["dataset_checksum"],  # type: ignore[arg-type]
            feature_family=request_payload["feature_family"],  # type: ignore[arg-type]
            train_end=request_payload["train_end"],  # type: ignore[arg-type]
            validation_end=request_payload["validation_end"],  # type: ignore[arg-type]
            test_end=request_payload["test_end"],  # type: ignore[arg-type]
            seeds=tuple(seeds),  # type: ignore[arg-type]
            checksum=request_payload["checksum"],  # type: ignore[arg-type]
        )
        if request.identity_json() != dict(identity):
            raise ValueError("published Qlib request identity changed")
        recovered_frame = pd.read_parquet(request.dataset_path)
        if (
            tuple(recovered_frame.columns) != tuple(expected_frame.columns)
            or self._dataset_checksum(recovered_frame) != request.dataset_checksum
            or request.dataset_checksum != self._dataset_checksum(expected_frame)
        ):
            raise ValueError("published Qlib dataset changed")
        result = QlibRunResult.from_json(result_payload)
        if result.request_checksum != request.checksum:
            raise ValueError("published Qlib result is not request-bound")
        self._fsync_directory(root)
        return request, result

    def _persist_qlib(
        self,
        strategy_id: str,
        context_id: str,
        request: QlibRunRequest,
        result: QlibRunResult,
    ) -> dict[str, object]:
        if result.request_checksum != request.checksum:
            raise ValueError("Qlib result is not request-bound")
        manifest = self._artifact_manifest(request.root, request, result)
        created_at = _aware(self.clock(), "capital reference clock")
        with self.database.session_factory.begin() as session:
            existing = session.scalar(
                select(QlibValidationRunORM).where(
                    QlibValidationRunORM.request_checksum == request.checksum
                )
            )
            if existing is not None:
                if (
                    existing.result_checksum != result.checksum
                    or existing.artifact_manifest_json != manifest
                ):
                    raise ValueError("immutable Qlib result conflict")
                return self._qlib_json(existing)
            row = QlibValidationRunORM(
                id=f"qlib-{result.checksum[:24]}",
                strategy_version_id=strategy_id,
                context_snapshot_id=context_id,
                feature_family=_FEATURE_FAMILY,
                request_checksum=request.checksum,
                status=result.status,
                reason_code=result.reason_code,
                qlib_version=result.qlib_version,
                seed_count=result.seed_count,
                result_json=result.to_json(),
                artifact_manifest_json=manifest,
                result_checksum=result.checksum,
                created_at=created_at,
            )
            session.add(row)
            session.flush()
            return self._qlib_json(row)

    def _discard_owned_staging(self, root: Path) -> None:
        metadata = os.lstat(root)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("Qlib staging root is unsafe")
        files = 0
        total = 0
        for current, directories, names in os.walk(root, topdown=True, followlinks=False):
            for name in (*directories, *names):
                path = Path(current) / name
                member = os.lstat(path)
                if stat.S_ISLNK(member.st_mode):
                    raise ValueError("Qlib staging tree contains a symlink")
                if name in names:
                    if not stat.S_ISREG(member.st_mode) or member.st_nlink != 1:
                        raise ValueError("Qlib staging tree contains an unsafe file")
                    files += 1
                    total += member.st_size
                    if files > _MAX_ARTIFACT_FILES or total > _MAX_ARTIFACT_BYTES:
                        raise ValueError("Qlib staging tree exceeds its resource bound")
                elif not stat.S_ISDIR(member.st_mode):
                    raise ValueError("Qlib staging tree contains an unsafe directory")
        shutil.rmtree(root)
        self._fsync_directory(self.artifact_root)

    @staticmethod
    def _read_json(path: Path) -> dict[str, object]:
        metadata = os.lstat(path)
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_size > 1024 * 1024
        ):
            raise ValueError("Qlib canonical JSON is unsafe")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Qlib canonical JSON is invalid")
        return value

    @staticmethod
    def _write_json_exclusive(path: Path, payload: Mapping[str, object]) -> None:
        data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            written = 0
            while written < len(data):
                written += os.write(descriptor, data[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def assess(self, strategy_version_id: str, context_snapshot_id: str) -> dict[str, object]:
        strategy_id, context_id = self._validate_context_binding(
            strategy_version_id, context_snapshot_id
        )
        evidence = self.evidence_repository.load(context_id)
        evidence.validate()
        self._assert_evidence_binding(evidence, context_id)
        with self.database.session_factory() as session:
            strategy = session.get(StrategyVersionORM, strategy_id)
            assert strategy is not None
            qlib_row = session.scalar(
                select(QlibValidationRunORM)
                .where(
                    QlibValidationRunORM.strategy_version_id == strategy_id,
                    QlibValidationRunORM.context_snapshot_id == context_id,
                )
                .order_by(QlibValidationRunORM.created_at.desc())
                .limit(1)
            )
            if qlib_row is not None:
                self._verify_artifact_manifest(qlib_row.artifact_manifest_json)
                qlib_result = QlibRunResult.from_json(qlib_row.result_json)
            else:
                qlib_result = None
            trial, completion, partition, backtest = self._current_backtest(
                session, strategy_id, context_id
            )
            candidate_series = (
                pd.Series(dtype=float)
                if partition is None
                else _daily_return_series(partition.candidate_result_json)
            )
            candidate_returns = tuple(candidate_series.tolist())
            historical_passed = bool(
                trial is not None
                and completion is not None
                and completion.status == "completed"
                and backtest is not None
                and self._all_gates_passed(backtest.metrics_json)
                and candidate_returns
            )
            all_trials = tuple(
                session.scalars(
                    select(StrategyBacktestTrialORM)
                    .where(StrategyBacktestTrialORM.context_snapshot_id == context_id)
                    .order_by(StrategyBacktestTrialORM.sequence)
                )
            )
            completed_returns = self._completed_trial_returns(session, all_trials)
            prior_sharpes = tuple(
                _annualized_sharpe(values.tolist())
                for trial_id, values in completed_returns.items()
                if trial is None or trial_id != trial.id
            )
            durable_count = max(1, len(all_trials))
            dsr = deflated_sharpe_ratio(
                candidate_returns,
                prior_sharpes,
                durable_trial_count=max(durable_count, len(prior_sharpes) + 1),
            )
            aligned = bool(candidate_returns) and all(
                values.index.equals(candidate_series.index) for values in completed_returns.values()
            )
            if aligned:
                pbo_candidates = tuple(
                    _block_sharpes(
                        completed_returns.get(
                            row.id,
                            pd.Series(0.0, index=candidate_series.index, dtype=float),
                        ).tolist()
                    )
                    for row in all_trials
                )
                pbo = probability_of_backtest_overfitting(pbo_candidates)
            elif completed_returns:
                pbo = PboEvidence(
                    "unavailable",
                    len(all_trials),
                    10,
                    0,
                    None,
                    (),
                    "unaligned_candidate_history",
                )
            else:
                pbo = probability_of_backtest_overfitting(())
            execution = self._execution_calibration(session, strategy_id, backtest)
            stress = self._stress_evidence(partition, candidate_returns)
            shadow = self._shadow_evidence(session, strategy_id)
            license_evidence = self._license_evidence(session, evidence)
        warnings: list[str] = []
        if evidence.bars.corporate_actions.status != "complete":
            warnings.append("missing_corporate_actions")
        if not evidence.bars.has_vwap:
            warnings.append("missing_authoritative_vwap")
        if not execution.passed:
            warnings.append("execution_model_uncalibrated")
        if not shadow["complete"]:
            warnings.append("insufficient_shadow_history")
        if license_evidence["missing_providers"]:
            warnings.append("provider_license_unverified")
        missing_membership_prices = self._missing_membership_prices(evidence)
        if missing_membership_prices:
            warnings.append("missing_delisted_prices")
        authoritative = (
            evidence.status == "completed"
            and evidence.bars.corporate_actions.status == "complete"
            and evidence.bars.has_vwap
            and not missing_membership_prices
        )
        inputs = CapitalReferenceInputs(
            mode="live",
            historical_promotion_passed=historical_passed,
            authoritative_data_complete=authoritative,
            qlib_baselines_completed=qlib_result is not None and qlib_result.status == "completed",
            qlib_incremental_rank_ic=(
                None if qlib_result is None else qlib_result.incremental_rank_ic
            ),
            qlib_seed_runs=0 if qlib_result is None else qlib_result.seed_count,
            dsr_probability=dsr.probability,
            pbo_probability=pbo.probability,
            execution_calibration_complete=execution.passed,
            stress_tests_passed=stress.passed,
            rebalance_rule=strategy.rebalance_rule,  # type: ignore[arg-type]
            shadow_observations=shadow["observations"],  # type: ignore[arg-type]
            shadow_sessions=shadow["sessions"],  # type: ignore[arg-type]
            shadow_tracking_error=shadow["tracking_error"],  # type: ignore[arg-type]
            unresolved_warnings=tuple(sorted(set(warnings))),
        )
        assessment = assess_capital_readiness(inputs)
        kelly_cap = quarter_kelly_cap(
            (*candidate_returns, *shadow["returns"]),  # type: ignore[misc]
            mature=assessment.ready,
        )
        evidence_json = {
            "policy_inputs": inputs.to_json(),
            "qlib": None if qlib_result is None else qlib_result.to_json(),
            "deflated_sharpe": dsr.to_json(),
            "backtest_overfitting": pbo.to_json(),
            "execution_calibration": execution.to_json(),
            "regime_stress": stress.to_json(),
            "shadow": shadow,
            "data_licenses": license_evidence,
            "risk_sizing": {
                "formula": "quarter-kelly-shrink-only-v1",
                "kelly_cap": None if kelly_cap is None else str(kelly_cap),
                "return_observations": len(candidate_returns) + len(shadow["returns"]),  # type: ignore[arg-type]
            },
        }
        checksum = canonical_checksum(
            {
                "authority": "capital-reference-assessment-v1",
                "strategy_version_id": strategy_id,
                "context_snapshot_id": context_id,
                "qlib_run_id": None if qlib_row is None else qlib_row.id,
                "inputs": evidence_json,
                "assessment": assessment.to_json(),
            }
        )
        with self.database.session_factory.begin() as session:
            existing = session.scalar(
                select(CapitalReadinessAssessmentORM).where(
                    CapitalReadinessAssessmentORM.checksum == checksum
                )
            )
            if existing is not None:
                self._record_assessment_event(session, existing)
                return self._assessment_json(existing)
            row = CapitalReadinessAssessmentORM(
                id=f"capital-{checksum[:24]}",
                strategy_version_id=strategy_id,
                context_snapshot_id=context_id,
                qlib_run_id=None if qlib_row is None else qlib_row.id,
                policy_version=assessment.policy_version,
                state=assessment.state,
                ready=assessment.ready,
                inputs_json=evidence_json,
                gates_json=[gate.to_json() for gate in assessment.gates],
                checksum=checksum,
                created_at=_aware(self.clock(), "capital reference clock"),
            )
            session.add(row)
            session.flush()
            self._record_assessment_event(session, row)
            return self._assessment_json(row)

    def _record_assessment_event(
        self,
        session,  # type: ignore[no-untyped-def]
        assessment: CapitalReadinessAssessmentORM,
    ) -> None:
        if self.factor_lifecycle is not None:
            FactorLifecycleService.record_monitoring_in_session(
                session,
                strategy_version_id=assessment.strategy_version_id,
                assessment_checksum=assessment.checksum,
                assessment_state=assessment.state,
                now=_aware(self.clock(), "capital reference clock"),
            )
            FactorLifecycleService.transition_strategy_in_session(
                session,
                strategy_version_id=assessment.strategy_version_id,
                target=FactorLifecycleState.SHADOW,
                payload={"assessment_checksum": assessment.checksum},
                now=_aware(self.clock(), "capital reference clock"),
            )
        event_type = "paper_ready" if assessment.ready else "shadow_started"
        existing = session.scalar(
            select(StrategyVersionEventORM).where(
                StrategyVersionEventORM.strategy_version_id == assessment.strategy_version_id,
                StrategyVersionEventORM.event_type == event_type,
            )
        )
        if existing is not None:
            return
        payload = (
            {"evidence_checksum": assessment.checksum}
            if event_type == "paper_ready"
            else {"snapshot_id": assessment.context_snapshot_id}
        )
        idempotency_key = canonical_checksum(
            {
                "authority": "northstar-capital-assessment-event-v1",
                "strategy_version_id": assessment.strategy_version_id,
                "event_type": event_type,
            }
        )
        session.add(
            StrategyVersionEventORM(
                id=idempotency_key,
                strategy_version_id=assessment.strategy_version_id,
                mode="live",
                event_type=event_type,
                actor_type="system",
                actor_id=None,
                payload_json=payload,
                idempotency_key=f"capital-assessment-{idempotency_key}",
                created_at=_aware(self.clock(), "capital reference clock"),
            )
        )

    def _validate_context_binding(
        self, strategy_version_id: str, context_snapshot_id: str
    ) -> tuple[str, str]:
        strategy_id = _safe_id(strategy_version_id, "strategy version id")
        context_id = _safe_id(context_snapshot_id, "context snapshot id")
        with self.database.session_factory() as session:
            strategy = session.get(StrategyVersionORM, strategy_id)
            context = session.get(ResearchContextSnapshotORM, context_id)
            run = session.get(QuantResearchRunORM, context.run_id) if context is not None else None
            if strategy is None or context is None or run is None:
                raise KeyError("capital reference authority is missing")
            if (
                run.mode != "live"
                or run.state != "succeeded"
                or run.formal_state != "completed"
                or run.context_id != context.id
                or run.formal_strategy_version_id != strategy.id
                or strategy.created_by_run_id != run.id
            ):
                raise ValueError("capital reference requires a completed bound LIVE strategy")
        return strategy_id, context_id

    def _assert_evidence_binding(
        self, evidence: PortfolioBacktestEvidenceBundle, context_id: str
    ) -> None:
        if evidence.mode != "live":
            raise ValueError("capital reference requires LIVE evidence")
        if evidence.context_snapshot_id != context_id:
            raise ValueError("capital evidence is not bound to the requested context")
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, context_id)
            if context is None or context.checksum != evidence.context_checksum:
                raise ValueError("capital evidence checksum changed after context persistence")

    @staticmethod
    def _license_provider(value: object) -> str:
        if (
            type(value) is not str
            or not value
            or value != value.strip()
            or len(value) > 128
            or any(ord(character) < 32 for character in value)
        ):
            raise ValueError("license provider is invalid")
        return value

    @staticmethod
    def _license_url(value: object) -> str:
        if type(value) is not str or value != value.strip() or len(value) > 2048:
            raise ValueError("license terms URL is invalid")
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "?" in value
            or "#" in value
        ):
            raise ValueError("license terms URL is invalid")
        return value

    @classmethod
    def _required_license_providers(
        cls, evidence: PortfolioBacktestEvidenceBundle
    ) -> tuple[str, ...]:
        values = {
            evidence.bars.provider,
            evidence.bars.corporate_actions.source,
            evidence.membership.source,
            *(benchmark.source for _, benchmark in evidence.benchmarks),
        }
        return tuple(sorted(cls._license_provider(value) for value in values))

    def _license_evidence(self, session, evidence):  # type: ignore[no-untyped-def]
        required = self._required_license_providers(evidence)
        now = _aware(self.clock(), "capital reference clock")
        rows = tuple(
            session.scalars(
                select(DataLicenseAttestationORM)
                .where(
                    DataLicenseAttestationORM.provider.in_(required),
                    DataLicenseAttestationORM.expires_at > now,
                    DataLicenseAttestationORM.private_research_permitted.is_(True),
                )
                .order_by(
                    DataLicenseAttestationORM.provider,
                    DataLicenseAttestationORM.expires_at.desc(),
                    DataLicenseAttestationORM.created_at.desc(),
                )
            )
        )
        by_provider: dict[str, DataLicenseAttestationORM] = {}
        for row in rows:
            by_provider.setdefault(row.provider, row)
        missing = tuple(provider for provider in required if provider not in by_provider)
        return {
            "authority": "user-attested-private-research-license-v1",
            "required_providers": list(required),
            "missing_providers": list(missing),
            "attestation_ids": sorted(row.id for row in by_provider.values()),
        }

    @staticmethod
    def _missing_membership_prices(evidence: PortfolioBacktestEvidenceBundle) -> bool:
        bar_keys = {(record.session, record.ticker) for record in evidence.bars.records}
        return any(
            (record.session, ticker) not in bar_keys
            for record in evidence.membership.records
            for ticker in record.members
        )

    @staticmethod
    def _license_json(row: DataLicenseAttestationORM) -> dict[str, object]:
        return {
            "id": row.id,
            "provider": row.provider,
            "usage_scope": row.usage_scope,
            "terms_url": row.terms_url,
            "document_checksum": row.document_checksum,
            "private_research_permitted": row.private_research_permitted,
            "source": row.source,
            "checksum": row.checksum,
            "expires_at": _db_time(row.expires_at),
            "created_at": _db_time(row.created_at),
        }

    @staticmethod
    def _qlib_frame(evidence: PortfolioBacktestEvidenceBundle) -> pd.DataFrame:
        bars = evidence.bars.to_frame().copy()
        membership = evidence.membership.as_mapping()
        bars = bars.loc[
            [
                ticker in membership.get(session, set())
                for session, ticker in bars[["session", "ticker"]].itertuples(
                    index=False, name=None
                )
            ]
        ].copy()
        corporate_actions_complete = evidence.bars.corporate_actions.status == "complete"
        if corporate_actions_complete:
            price_factor = bars["adjusted_close"].astype(float).div(bars["close"].astype(float))
            splits = tuple(
                action
                for action in evidence.bars.corporate_actions.actions
                if action.kind == "split"
            )
            volume_factor = pd.Series(1.0, index=bars.index, dtype=float)
            for action in splits:
                if action.ratio is None:
                    raise ValueError("split evidence is incomplete")
                mask = bars["ticker"].eq(action.ticker) & bars["session"].lt(action.ex_session)
                volume_factor.loc[mask] *= action.ratio
        else:
            # Persist the exact raw input identity for a structured unavailable run;
            # never synthesize a corporate-action-adjusted series without evidence.
            price_factor = pd.Series(1.0, index=bars.index, dtype=float)
            volume_factor = pd.Series(1.0, index=bars.index, dtype=float)
        output = pd.DataFrame(
            {
                "session": pd.to_datetime(bars["session"]),
                "ticker": bars["ticker"].astype("string"),
                "open": bars["open"].astype(float) * price_factor,
                "high": bars["high"].astype(float) * price_factor,
                "low": bars["low"].astype(float) * price_factor,
                "close": bars["close"].astype(float) * price_factor,
                "volume": bars["volume"].astype(float) * volume_factor,
            }
        )
        if evidence.bars.has_vwap:
            output.insert(6, "vwap", bars["vwap"].astype(float) * price_factor)
        return output.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)

    @staticmethod
    def _dataset_checksum(frame: pd.DataFrame) -> str:
        columns = list(frame.columns)
        rows = []
        for row in frame.itertuples(index=False, name=None):
            rows.append(
                [
                    item.isoformat() if isinstance(item, (datetime, pd.Timestamp)) else item
                    for item in row
                ]
            )
        return canonical_checksum({"columns": columns, "rows": rows})

    @staticmethod
    def _artifact_manifest(
        root: Path, request: QlibRunRequest, result: QlibRunResult
    ) -> dict[str, object]:
        files: list[dict[str, object]] = []
        total = 0
        for path in sorted(root.rglob("*")):
            metadata = os.lstat(path)
            if stat.S_ISLNK(metadata.st_mode):
                raise ValueError("Qlib artifact tree contains a symlink")
            if stat.S_ISDIR(metadata.st_mode):
                continue
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("Qlib artifact tree contains an unsafe file")
            total += metadata.st_size
            if len(files) >= _MAX_ARTIFACT_FILES or total > _MAX_ARTIFACT_BYTES:
                raise ValueError("Qlib artifact tree exceeds its resource bound")
            data = path.read_bytes()
            files.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        payload = {
            "schema_version": 1,
            "root": root.name,
            "request_checksum": request.checksum,
            "result_checksum": result.checksum,
            "files": files,
        }
        return {**payload, "checksum": canonical_checksum(payload)}

    def _verify_artifact_manifest(self, manifest: object) -> None:
        if not isinstance(manifest, Mapping) or set(manifest) != {
            "schema_version",
            "root",
            "request_checksum",
            "result_checksum",
            "files",
            "checksum",
        }:
            raise ValueError("Qlib artifact manifest is invalid")
        payload = dict(manifest)
        checksum = payload.pop("checksum")
        if manifest["schema_version"] != 1 or checksum != canonical_checksum(payload):
            raise ValueError("Qlib artifact manifest checksum is invalid")
        root_name = manifest["root"]
        if type(root_name) is not str or not root_name.startswith("qlib-") or "/" in root_name:
            raise ValueError("Qlib artifact root is invalid")
        root = self.artifact_root / root_name
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Qlib artifact root is missing")
        files = manifest["files"]
        if not isinstance(files, list) or len(files) > _MAX_ARTIFACT_FILES:
            raise ValueError("Qlib artifact file manifest is invalid")
        expected: set[str] = set()
        total = 0
        for item in files:
            if not isinstance(item, Mapping) or set(item) != {"path", "bytes", "sha256"}:
                raise ValueError("Qlib artifact file manifest is invalid")
            relative = item["path"]
            if (
                type(relative) is not str
                or Path(relative).is_absolute()
                or ".." in Path(relative).parts
            ):
                raise ValueError("Qlib artifact file path is invalid")
            path = root.joinpath(*Path(relative).parts)
            metadata = os.lstat(path)
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size != item["bytes"]
            ):
                raise ValueError("Qlib artifact file is unsafe")
            total += metadata.st_size
            if (
                total > _MAX_ARTIFACT_BYTES
                or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]
            ):
                raise ValueError("Qlib artifact file checksum is invalid")
            expected.add(relative)
        actual = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
        if actual != expected:
            raise ValueError("Qlib artifact tree members changed")

    @staticmethod
    def _current_backtest(session, strategy_id: str, context_id: str):  # type: ignore[no-untyped-def]
        trial = session.scalar(
            select(StrategyBacktestTrialORM)
            .where(
                StrategyBacktestTrialORM.strategy_version_id == strategy_id,
                StrategyBacktestTrialORM.context_snapshot_id == context_id,
            )
            .order_by(StrategyBacktestTrialORM.sequence.desc())
            .limit(1)
        )
        if trial is None:
            return None, None, None, None
        completion = session.get(StrategyBacktestTrialCompletionORM, trial.id)
        partition = session.scalar(
            select(BacktestScenarioPartitionORM).where(
                BacktestScenarioPartitionORM.trial_id == trial.id,
                BacktestScenarioPartitionORM.scenario_code == "base_open",
                BacktestScenarioPartitionORM.partition == "full",
            )
        )
        scenario = (
            None
            if partition is None or partition.scenario_id is None
            else session.get(BacktestScenarioORM, partition.scenario_id)
        )
        backtest = None if scenario is None else session.get(BacktestORM, scenario.backtest_id)
        return trial, completion, partition, backtest

    @staticmethod
    def _all_gates_passed(metrics: object) -> bool:
        if not isinstance(metrics, Mapping) or not isinstance(metrics.get("gates"), list):
            return False
        gates = metrics["gates"]
        return [gate.get("code") if isinstance(gate, Mapping) else None for gate in gates] == list(
            _STRATEGY_GATE_CODES
        ) and all(
            isinstance(gate, Mapping)
            and set(gate) >= {"code", "state", "actual", "threshold", "reason"}
            and gate.get("state") == "passed"
            for gate in gates
        )

    @staticmethod
    def _completed_trial_returns(session, trials):  # type: ignore[no-untyped-def]
        result: dict[str, pd.Series] = {}
        for trial in trials:
            completion = session.get(StrategyBacktestTrialCompletionORM, trial.id)
            if completion is None or completion.status != "completed":
                continue
            partition = session.scalar(
                select(BacktestScenarioPartitionORM).where(
                    BacktestScenarioPartitionORM.trial_id == trial.id,
                    BacktestScenarioPartitionORM.scenario_code == "base_open",
                    BacktestScenarioPartitionORM.partition == "full",
                )
            )
            values = (
                pd.Series(dtype=float)
                if partition is None
                else _daily_return_series(partition.candidate_result_json)
            )
            if not values.empty:
                result[trial.id] = values
        return result

    @staticmethod
    def _execution_calibration(session, strategy_id: str, backtest):  # type: ignore[no-untyped-def]
        rows = tuple(
            session.scalars(
                select(ExecutionObservationORM).where(
                    ExecutionObservationORM.strategy_version_id == strategy_id
                )
            )
        )
        costs = tuple(
            (abs(row.fill_price - row.reference_price) * row.shares + row.fees)
            / (row.reference_price * row.shares)
            for row in rows
        )
        expected_bps = 15.0
        if backtest is not None and isinstance(backtest.parameters_json, Mapping):
            specs = backtest.parameters_json.get("scenario_specs")
            if isinstance(specs, list):
                base = next(
                    (
                        item
                        for item in specs
                        if isinstance(item, Mapping) and item.get("code") == "base_open"
                    ),
                    None,
                )
                if base is not None and type(base.get("cost_bps")) in {int, float}:
                    expected_bps = float(base["cost_bps"])
        return calibrate_execution_model(costs, expected_cost_bps=expected_bps)

    @staticmethod
    def _stress_evidence(partition, candidate_returns):  # type: ignore[no-untyped-def]
        if partition is None or len(candidate_returns) < 126:
            return evaluate_regime_stress((0.0,) * 126, (0.0,) * 126)
        formal_returns = _daily_returns(partition.formal_result_json)
        if len(formal_returns) != len(candidate_returns):
            return evaluate_regime_stress((0.0,) * 126, (0.0,) * 126)
        return evaluate_regime_stress(candidate_returns, formal_returns)

    @staticmethod
    def _shadow_evidence(session, strategy_id: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
        rows = tuple(
            session.execute(
                select(
                    SignalBatchORM.id,
                    SignalBatchORM.session,
                    SignalOutcomeORM.outcome_session,
                    SignalOutcomeORM.return_value,
                    SignalOutcomeORM.benchmark_return,
                )
                .join(SignalORM, SignalORM.batch_id == SignalBatchORM.id)
                .join(SignalOutcomeORM, SignalOutcomeORM.signal_id == SignalORM.id)
                .where(
                    SignalBatchORM.strategy_version_id == strategy_id,
                    SignalBatchORM.mode == "live",
                    SignalOutcomeORM.horizon == 20,
                )
                .order_by(SignalBatchORM.session, SignalOutcomeORM.outcome_session)
            )
        )
        groups: dict[tuple[str, date, date], list[tuple[float, float]]] = {}
        for row in rows:
            if row.benchmark_return is None:
                continue
            groups.setdefault((row.id, row.session, row.outcome_session), []).append(
                (float(row.return_value), float(row.benchmark_return))
            )
        comparable = [
            float(np.mean([value for value, _ in values]))
            - float(np.mean([benchmark for _, benchmark in values]))
            for values in groups.values()
        ]
        strategy_returns = [
            float(np.mean([value for value, _ in values])) for values in groups.values()
        ]
        tracking_error = (
            None
            if not comparable
            else float(np.sqrt(np.mean(np.asarray(comparable, dtype=float) ** 2)))
        )
        sessions = 0
        if groups:
            calendar = TradingCalendar()
            current = min(key[1] for key in groups)
            end = max(key[2] for key in groups)
            sessions = 1
            while current < end:
                current = calendar.next_session(current)
                sessions += 1
        return {
            "formula": "live-rebalance-active-return-shadow-v1",
            "observations": len(groups),
            "sessions": sessions,
            "tracking_error": tracking_error,
            "complete": bool(groups and tracking_error is not None),
            "returns": strategy_returns,
        }

    @staticmethod
    def _qlib_json(row: QlibValidationRunORM) -> dict[str, object]:
        return {
            "id": row.id,
            "strategy_version_id": row.strategy_version_id,
            "context_snapshot_id": row.context_snapshot_id,
            "feature_family": row.feature_family,
            "status": row.status,
            "reason_code": row.reason_code,
            "qlib_version": row.qlib_version,
            "seed_count": row.seed_count,
            "result": _plain_json(row.result_json),
            "created_at": _db_time(row.created_at),
        }

    @staticmethod
    def _execution_json(row: ExecutionObservationORM) -> dict[str, object]:
        return {
            "id": row.id,
            "strategy_version_id": row.strategy_version_id,
            "signal_id": row.signal_id,
            "executed_at": _db_time(row.executed_at),
            "shares": row.shares,
            "reference_price": row.reference_price,
            "fill_price": row.fill_price,
            "fees": row.fees,
            "source": row.source,
            "checksum": row.checksum,
            "created_at": _db_time(row.created_at),
        }

    @staticmethod
    def _assessment_json(row: CapitalReadinessAssessmentORM) -> dict[str, object]:
        return {
            "id": row.id,
            "strategy_version_id": row.strategy_version_id,
            "context_snapshot_id": row.context_snapshot_id,
            "qlib_run_id": row.qlib_run_id,
            "policy_version": row.policy_version,
            "state": row.state,
            "ready": row.ready,
            "inputs": _plain_json(row.inputs_json),
            "gates": _plain_json(row.gates_json),
            "checksum": row.checksum,
            "created_at": _db_time(row.created_at),
        }

    @staticmethod
    def _fsync_file(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


__all__ = ["CapitalEvidenceRepository", "CapitalReferenceService"]
