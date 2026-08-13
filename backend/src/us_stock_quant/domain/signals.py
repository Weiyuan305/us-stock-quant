from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any

from us_stock_quant.domain.errors import DomainValidationError
from us_stock_quant.domain.models import DataMode, PortfolioAction


def _json_default(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot serialize {type(value).__name__}")


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        default=_json_default,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def canonical_checksum(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def signal_batch_key(
    strategy: str,
    session: date,
    snapshot_id: str,
    parameters: dict[str, Any],
) -> str:
    return canonical_checksum(
        {
            "strategy": strategy,
            "session": session,
            "snapshot_id": snapshot_id,
            "parameters": parameters,
        }
    )


@dataclass(frozen=True, slots=True)
class ExperimentManifest:
    id: str
    name: str
    git_commit: str
    snapshot_id: str
    mode: DataMode
    parameters: dict[str, Any]
    metrics: dict[str, Any]
    created_at: datetime
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        id: str,
        name: str,
        git_commit: str,
        snapshot_id: str,
        mode: DataMode,
        parameters: dict[str, Any],
        metrics: dict[str, Any],
        created_at: datetime,
    ) -> ExperimentManifest:
        checksum = canonical_checksum(
            {
                "id": id,
                "name": name,
                "git_commit": git_commit,
                "snapshot_id": snapshot_id,
                "mode": mode,
                "parameters": parameters,
                "metrics": metrics,
                "created_at": created_at,
            }
        )
        return cls(
            id,
            name,
            git_commit,
            snapshot_id,
            mode,
            dict(parameters),
            dict(metrics),
            created_at,
            checksum,
        )


@dataclass(frozen=True, slots=True)
class ResearchNote:
    id: str
    experiment_id: str
    content: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SignalBatch:
    id: str
    key: str
    strategy: str
    session: date
    snapshot_id: str
    mode: DataMode
    parameters_checksum: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SignalRecord:
    id: str
    batch_id: str
    ticker: str
    rank: int
    score: float
    action: PortfolioAction
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PriceSignalCandidate:
    ticker: str
    rank: int
    score: float
    reference_price: float
    target_weight: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.reference_price) or self.reference_price <= 0:
            raise DomainValidationError("signal reference price must be positive and finite")
        if self.rank <= 0 or not math.isfinite(self.score):
            raise DomainValidationError("signal rank and score must be valid")
        if not math.isfinite(self.target_weight) or not 0 < self.target_weight <= 1:
            raise DomainValidationError("signal target weight must be positive and finite")


@dataclass(frozen=True, slots=True)
class SignalOutcome:
    id: str
    signal_id: str
    horizon: int
    outcome_session: date
    return_value: float
    benchmark_return: float | None = None
    snapshot_id: str | None = None
    reference_price: float | None = None

    def __post_init__(self) -> None:
        if self.horizon <= 0:
            raise DomainValidationError("outcome horizon must be after the signal session")
        values = (self.return_value, self.benchmark_return, self.reference_price)
        if any(value is not None and not math.isfinite(value) for value in values):
            raise DomainValidationError("outcome returns must be finite")
        if self.reference_price is not None and self.reference_price <= 0:
            raise DomainValidationError("outcome reference price must be positive")
