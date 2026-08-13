from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

EvidenceStatus = Literal["blocked", "unvalidated", "research_only", "paper_ready"]
EvidenceCheckState = Literal["passed", "failed", "limited"]

_STATES = {"passed", "failed", "limited"}
_BLOCKING_CODES = {
    "price_normalization",
    "historical_universe",
    "future_leakage",
    "critical_data",
}


@dataclass(frozen=True, slots=True)
class EvidenceCheck:
    code: str
    state: EvidenceCheckState
    message: str

    def __post_init__(self) -> None:
        if self.state not in _STATES:
            raise ValueError("evidence check state is invalid")
        if not self.code.strip() or not self.message.strip():
            raise ValueError("evidence check text must be nonblank")

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "state": self.state, "message": self.message}


def reduce_evidence_status(checks: list[EvidenceCheck]) -> EvidenceStatus:
    if not checks:
        return "unvalidated"
    if any(item.state == "failed" and item.code in _BLOCKING_CODES for item in checks):
        return "blocked"
    if any(item.state == "failed" for item in checks):
        return "unvalidated"
    if any(item.state == "limited" for item in checks):
        return "research_only"
    return "paper_ready"


@dataclass(frozen=True, slots=True)
class StrategyEvidence:
    strategy: str
    mode: str
    status: EvidenceStatus
    backtest_id: str
    snapshot_id: str
    checks: tuple[EvidenceCheck, ...]
    limitations: tuple[str, ...]
    created_at: datetime

    @classmethod
    def create(
        cls,
        *,
        strategy: str,
        mode: str,
        backtest_id: str,
        snapshot_id: str,
        checks: list[EvidenceCheck],
        created_at: datetime,
    ) -> StrategyEvidence:
        limitations = tuple(item.message for item in checks if item.state in {"failed", "limited"})
        return cls(
            strategy=strategy,
            mode=mode,
            status=reduce_evidence_status(checks),
            backtest_id=backtest_id,
            snapshot_id=snapshot_id,
            checks=tuple(checks),
            limitations=limitations,
            created_at=created_at,
        )

    def public_dict(self) -> dict[str, object]:
        return {
            "strategy": self.strategy,
            "mode": self.mode,
            "status": self.status,
            "backtest_id": self.backtest_id,
            "snapshot_id": self.snapshot_id,
            "checks": [item.as_dict() for item in self.checks],
            "limitations": list(self.limitations),
            "created_at": self.created_at,
        }

    def stored_payload(self) -> dict[str, object]:
        return {
            "snapshot_id": self.snapshot_id,
            "checks": [item.as_dict() for item in self.checks],
            "limitations": list(self.limitations),
        }
