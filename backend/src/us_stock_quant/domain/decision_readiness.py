from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum


class DecisionReadinessState(StrEnum):
    MANUAL_ACTIONABLE = "manual_actionable"
    RESEARCH_ONLY = "research_only"
    UNAVAILABLE = "unavailable"


class CapitalState(StrEnum):
    IMMATURE = "immature"
    HISTORICALLY_QUALIFIED = "historically_qualified"
    CAPITAL_REFERENCE_READY = "capital_reference_ready"


@dataclass(frozen=True, slots=True)
class DecisionReadinessInputs:
    mode: str
    data_snapshot_id: str | None
    primary_evidence_fresh: bool
    required_factor_groups: tuple[str, ...]
    available_factor_groups: tuple[str, ...]
    target_weights_complete: bool
    formal_strategy_version_id: str | None
    formal_backtest_id: str | None
    promotion_gates_passed: bool
    account_snapshot_id: str | None
    execution_profile_id: str | None
    formal_strategy_is_reference: bool = False
    capital_state: CapitalState = CapitalState.IMMATURE

    def __post_init__(self) -> None:
        if self.mode not in {"live", "demo"}:
            raise ValueError("decision readiness mode is invalid")
        if type(self.formal_strategy_is_reference) is not bool:
            raise ValueError("decision readiness strategy reference flag is invalid")
        raw_groups = (*self.required_factor_groups, *self.available_factor_groups)
        if any(type(group) is not str or not group.strip() for group in raw_groups):
            raise ValueError("decision readiness factor groups are invalid")
        required = tuple(sorted(set(self.required_factor_groups)))
        available = tuple(sorted(set(self.available_factor_groups)))
        if not required:
            raise ValueError("decision readiness requires formal factor groups")
        object.__setattr__(self, "required_factor_groups", required)
        object.__setattr__(self, "available_factor_groups", available)


@dataclass(frozen=True, slots=True)
class DecisionReadinessAssessment:
    state: DecisionReadinessState
    capital_state: CapitalState
    reason_codes: tuple[str, ...]
    missing_factor_groups: tuple[str, ...]
    checksum: str
    authority: dict[str, object]
    policy_version: str = "decision-readiness-v3"

    def to_json(self) -> dict[str, object]:
        return {
            "policy_version": self.policy_version,
            "state": self.state.value,
            "capital_state": self.capital_state.value,
            "reason_codes": list(self.reason_codes),
            "missing_factor_groups": list(self.missing_factor_groups),
            "checksum": self.checksum,
            "authority": self.authority,
        }


def assess_decision_readiness(
    inputs: DecisionReadinessInputs,
) -> DecisionReadinessAssessment:
    missing_groups = tuple(
        sorted(set(inputs.required_factor_groups) - set(inputs.available_factor_groups))
    )
    reasons: list[str] = []
    if inputs.data_snapshot_id is None:
        reasons.append("data_snapshot_missing")
    if not inputs.primary_evidence_fresh:
        reasons.append("primary_evidence_stale")
    if inputs.mode != "live":
        reasons.append("live_mode_required")
    if missing_groups:
        reasons.append("factor_groups_incomplete")
    if not inputs.target_weights_complete:
        reasons.append("target_weights_incomplete")
    if inputs.formal_strategy_version_id is None:
        reasons.append("formal_strategy_missing")
    if inputs.formal_strategy_is_reference:
        reasons.append("reference_strategy_only")
    else:
        if inputs.formal_backtest_id is None:
            reasons.append("formal_backtest_missing")
        if not inputs.promotion_gates_passed:
            reasons.append("promotion_gates_incomplete")
    if inputs.account_snapshot_id is None:
        reasons.append("account_snapshot_missing")
    if inputs.execution_profile_id is None:
        reasons.append("execution_profile_missing")

    authority: dict[str, object] = {
        "mode": inputs.mode,
        "data_snapshot_id": inputs.data_snapshot_id,
        "primary_evidence_fresh": inputs.primary_evidence_fresh,
        "required_factor_groups": list(inputs.required_factor_groups),
        "available_factor_groups": list(inputs.available_factor_groups),
        "target_weights_complete": inputs.target_weights_complete,
        "formal_strategy_version_id": inputs.formal_strategy_version_id,
        "formal_strategy_is_reference": inputs.formal_strategy_is_reference,
        "formal_backtest_id": inputs.formal_backtest_id,
        "promotion_gates_passed": inputs.promotion_gates_passed,
        "account_snapshot_id": inputs.account_snapshot_id,
        "execution_profile_id": inputs.execution_profile_id,
        "capital_state": inputs.capital_state.value,
    }
    checksum = hashlib.sha256(
        json.dumps(authority, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if inputs.data_snapshot_id is None:
        state = DecisionReadinessState.UNAVAILABLE
    elif reasons:
        state = DecisionReadinessState.RESEARCH_ONLY
    else:
        state = DecisionReadinessState.MANUAL_ACTIONABLE
    return DecisionReadinessAssessment(
        state=state,
        capital_state=inputs.capital_state,
        reason_codes=tuple(reasons),
        missing_factor_groups=missing_groups,
        checksum=checksum,
        authority=authority,
    )
