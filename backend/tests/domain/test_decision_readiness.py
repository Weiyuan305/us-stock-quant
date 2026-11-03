from __future__ import annotations

from us_stock_quant.domain.decision_readiness import (
    CapitalState,
    DecisionReadinessInputs,
    DecisionReadinessState,
    assess_decision_readiness,
)


def _inputs(**updates: object) -> DecisionReadinessInputs:
    values: dict[str, object] = {
        "mode": "live",
        "data_snapshot_id": "snapshot-1",
        "primary_evidence_fresh": True,
        "required_factor_groups": ("momentum", "quality", "risk", "value"),
        "available_factor_groups": ("momentum", "quality", "risk", "value"),
        "target_weights_complete": True,
        "formal_strategy_version_id": "strategy-1",
        "formal_backtest_id": "backtest-1",
        "promotion_gates_passed": True,
        "account_snapshot_id": "account-1",
        "execution_profile_id": "profile-1",
        "capital_state": CapitalState.IMMATURE,
    }
    values.update(updates)
    return DecisionReadinessInputs(**values)  # type: ignore[arg-type]


def test_complete_manual_evidence_is_actionable_even_when_capital_is_immature() -> None:
    assessment = assess_decision_readiness(_inputs())

    assert assessment.state is DecisionReadinessState.MANUAL_ACTIONABLE
    assert assessment.capital_state is CapitalState.IMMATURE
    assert assessment.reason_codes == ()
    assert len(assessment.checksum) == 64


def test_missing_formal_authorities_are_research_only_with_explicit_reasons() -> None:
    assessment = assess_decision_readiness(
        _inputs(
            formal_backtest_id=None,
            promotion_gates_passed=False,
            available_factor_groups=("momentum", "risk"),
        )
    )

    assert assessment.state is DecisionReadinessState.RESEARCH_ONLY
    assert assessment.reason_codes == (
        "factor_groups_incomplete",
        "formal_backtest_missing",
        "promotion_gates_incomplete",
    )
    assert assessment.missing_factor_groups == ("quality", "value")


def test_reference_baseline_is_not_reported_as_a_failed_formal_strategy() -> None:
    assessment = assess_decision_readiness(
        _inputs(
            formal_strategy_is_reference=True,
            formal_backtest_id=None,
            promotion_gates_passed=False,
        )
    )

    assert assessment.state is DecisionReadinessState.RESEARCH_ONLY
    assert assessment.reason_codes == ("reference_strategy_only",)
    assert assessment.authority["formal_strategy_is_reference"] is True


def test_factor_gate_is_declared_by_the_formal_strategy_not_a_global_constant() -> None:
    assessment = assess_decision_readiness(
        _inputs(
            required_factor_groups=("momentum", "risk"),
            available_factor_groups=("momentum", "risk"),
        )
    )

    assert assessment.state is DecisionReadinessState.MANUAL_ACTIONABLE
    assert assessment.reason_codes == ()
    assert assessment.missing_factor_groups == ()
    assert assessment.authority["required_factor_groups"] == ["momentum", "risk"]


def test_declared_four_factor_strategy_still_requires_all_four_groups() -> None:
    assessment = assess_decision_readiness(_inputs(available_factor_groups=("momentum", "risk")))

    assert assessment.state is DecisionReadinessState.RESEARCH_ONLY
    assert assessment.reason_codes == ("factor_groups_incomplete",)
    assert assessment.missing_factor_groups == ("quality", "value")


def test_missing_target_weights_can_never_become_manual_actions() -> None:
    assessment = assess_decision_readiness(_inputs(target_weights_complete=False))

    assert assessment.state is DecisionReadinessState.RESEARCH_ONLY
    assert assessment.reason_codes == ("target_weights_incomplete",)
    assert assessment.authority["target_weights_complete"] is False


def test_no_live_data_is_unavailable_and_demo_is_never_actionable() -> None:
    no_data = assess_decision_readiness(
        _inputs(data_snapshot_id=None, primary_evidence_fresh=False)
    )
    demo = assess_decision_readiness(_inputs(mode="demo"))

    assert no_data.state is DecisionReadinessState.UNAVAILABLE
    assert no_data.reason_codes[:2] == ("data_snapshot_missing", "primary_evidence_stale")
    assert demo.state is DecisionReadinessState.RESEARCH_ONLY
    assert "live_mode_required" in demo.reason_codes


def test_checksum_is_order_stable_and_covers_every_authority_dimension() -> None:
    first = assess_decision_readiness(
        _inputs(available_factor_groups=("value", "momentum", "risk", "quality"))
    )
    same = assess_decision_readiness(_inputs())
    changed = assess_decision_readiness(_inputs(execution_profile_id="profile-2"))

    assert first.checksum == same.checksum
    assert changed.checksum != same.checksum
