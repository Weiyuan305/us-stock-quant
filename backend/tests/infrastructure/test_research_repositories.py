from __future__ import annotations

import base64
import dataclasses
import json
import math
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FACTOR_GATE_REGISTRY_V1,
    FACTOR_PROMOTION_V1,
    FactorEvaluation,
    FactorGate,
    FactorRecipe,
    FactorSource,
    StrategyFactor,
    StrategyRecipe,
    _evaluation_payload,
    canonical_factor_id,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import (
    ACTIVATED_EVENT_ID,
    BASELINE_CONTENT_CHECKSUM,
    BASELINE_ID,
    MOMENTUM_FACTOR_ID,
)
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    DataSnapshotORM,
    FactorEvaluationORM,
    PortfolioORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    ActiveStrategyRecord,
    BacktestRejectionRecord,
    BacktestScenarioRecord,
    FactorEvaluationRecord,
    FactorVersionRecord,
    ImmutableRecordConflictError,
    ResearchUnitOfWork,
    ResearchUnitOfWorkLifecycleError,
    StrategyActivationRecord,
    StrategyVersionEventRecord,
    StrategyVersionFactorRecord,
    StrategyVersionRecord,
    TodayDecisionRecord,
)

NOW = datetime(2026, 8, 17, 12, tzinfo=UTC)
SHA_A = "a" * 64
SHA_B = "b" * 64


def _thaw_test_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw_test_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_test_json(item) for item in value]
    return value


@pytest.fixture
def database(tmp_path: Path) -> Database:
    value = Database.from_path(tmp_path / "quant.sqlite3")
    value.initialize()
    return value


def _factor_recipe(*, name: str = "Quality", parent: str | None = None) -> FactorRecipe:
    return FactorRecipe.create(
        name=name,
        family="quality",
        source_dependencies=(FactorSource.SEC,),
        expression={"operator": "column", "name": "return_on_equity"},
        observation_policy={"as_of": "session_close", "lag_sessions": 1, "missing": None},
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=parent,
    )


def _factor_record(*, name: str = "Quality", created_at: datetime = NOW) -> FactorVersionRecord:
    recipe = _factor_recipe(name=name)
    payload = recipe.to_json()
    return FactorVersionRecord(
        id=canonical_factor_id(recipe),
        name=recipe.name,
        family=recipe.family,
        source_dependencies_json=tuple(source.value for source in recipe.source_dependencies),
        expression_json=payload["expression"],
        observation_policy_json=payload["observation_policy"],
        expected_direction=recipe.expected_direction,
        primary_horizon=recipe.primary_horizon,
        code_checksum=SHA_A,
        parent_factor_version_id=recipe.parent_factor_version_id,
        created_by_run_id=None,
        created_at=created_at,
    )


def _strategy_parts(
    factor_id: str,
    *,
    created_at: datetime = NOW,
    record_id: str | None = None,
) -> tuple[StrategyVersionRecord, tuple[StrategyVersionFactorRecord, ...]]:
    recipe = StrategyRecipe.create(
        factors=(StrategyFactor(factor_id, 1.0, 1),),
        target_size=20,
        rebalance_rule="monthly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    version_id = record_id or canonical_strategy_id(None, recipe)
    version = StrategyVersionRecord(
        id=version_id,
        parent_version_id=None,
        target_size=recipe.target_size,
        rebalance_rule=recipe.rebalance_rule,
        hard_risk_policy_id=recipe.hard_risk_policy_id,
        created_by_run_id=None,
        content_checksum=canonical_strategy_content_checksum(recipe),
        created_at=created_at,
    )
    factors = (
        StrategyVersionFactorRecord(
            id=None,
            strategy_version_id=version_id,
            factor_version_id=factor_id,
            weight=1.0,
            direction=1,
            transform_json={"operator": "identity"},
            missing_policy_json={"missing": None},
        ),
    )
    return version, factors


def _qualified_evidence(
    recipe: FactorRecipe | None = None,
) -> tuple[dict[str, object], tuple[FactorGate, ...]]:
    recipe = _factor_recipe() if recipe is None else recipe
    holdout: dict[str, object] = {
        "session_count": 252,
        "sessions_checksum": SHA_A,
        "available_at": "2026-08-17T11:00:00+00:00",
        "primary_quintile_horizon": 20,
        "primary_quintile_usable_sessions": 252,
        "primary_quintile_coverage_ratio": 1.0,
        "primary_quintile_direction_pass": True,
        "primary_quintile_coverages_checksum": SHA_A,
        "primary_quintile_spreads_checksum": SHA_B,
        "neutralized_rank_ic": 0.1,
        "turnover": 0.1,
    }
    for horizon in (1, 5, 20, 60):
        for metric in (
            "pearson_ic",
            "rank_ic",
            "icir",
            "direction_hit_rate",
            "quintile_spread",
        ):
            holdout[f"{metric}_{horizon}d"] = 0.1
    holdout["evidence_checksum"] = canonical_checksum(holdout)
    metrics: dict[str, object] = {
        "source_dependencies": tuple(source.value for source in recipe.source_dependencies),
        "optional_source_dependencies": (),
        "judge_evidence": {
            "authority_snapshot_checksum": SHA_A,
            "current_attempt_id": "attempt-1",
            "current_attempt_sequence": 1,
            "initial_registry_checksum": SHA_A,
            "context_registry_checksum": SHA_B,
            "existing_factor_registry_checksum": SHA_A,
            "completed_trial_registry_checksum": SHA_B,
            "observed_oos_sharpe": 0.5,
            "penalty_floor": 0.0,
            "dispersion_floor": 0.25,
            "policy_penalty_floor": (FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor),
            "policy_dispersion_floor": (FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor),
            "available_at": "2026-08-17T11:00:00+00:00",
            "oos": {"session_count": 5, "sessions_checksum": SHA_B},
            "holdout": holdout,
            "ablation": {
                "baseline_gross_sharpe": None,
                "baseline_net_sharpe": None,
                "baseline_turnover": None,
                "baseline_cost": None,
                "combined_gross_sharpe": None,
                "combined_net_sharpe": None,
                "combined_turnover": None,
                "combined_cost": None,
            },
        },
    }
    gates: list[FactorGate] = []
    for definition in FACTOR_GATE_REGISTRY_V1:
        applicable = True
        if definition.code == "minimum_price_market_sessions":
            applicable = bool(
                {FactorSource.PRICE_VOLUME, FactorSource.MARKET} & set(recipe.source_dependencies)
            )
        elif definition.code == "minimum_sec_quarters":
            applicable = FactorSource.SEC in recipe.source_dependencies
        elif definition.code in {"minimum_news_sessions", "minimum_news_clusters"}:
            applicable = FactorSource.NEWS_AI in recipe.source_dependencies
        elif definition.code in {"minimum_ablation_sharpe_gain", "optional_source_coverage"}:
            applicable = False
        if not applicable:
            metrics[definition.code] = None
            gates.append(
                FactorGate(
                    definition.code,
                    "not_applicable",
                    None,
                    None,
                    definition.hard,
                    definition.not_applicable_reason,
                )
            )
            continue
        metrics[definition.code] = definition.threshold
        gates.append(
            FactorGate(
                definition.code,
                "passed",
                definition.threshold,
                definition.threshold,
                definition.hard,
                definition.reason,
            )
        )
    return metrics, tuple(gates)


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _plain_json(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain_json(item) for item in value]
    return value


def _evaluation_row(record: FactorEvaluationRecord) -> FactorEvaluationORM:
    return FactorEvaluationORM(
        id=record.id,
        factor_version_id=record.factor_version_id,
        context_snapshot_id=record.context_snapshot_id,
        data_manifest_checksum=record.data_manifest_checksum,
        judge_policy_version=record.judge_policy_version,
        metrics_json=_plain_json(record.metrics_json),  # type: ignore[arg-type]
        gates_json=_plain_json(record.gates_json),  # type: ignore[arg-type]
        artifacts_manifest_json=_plain_json(  # type: ignore[arg-type]
            record.artifacts_manifest_json
        ),
        verdict=record.verdict,
        checksum=record.checksum,
        created_at=record.created_at,
    )


def _add_live_backtest(
    database: Database,
    *,
    backtest_id: str,
    strategy_version_id: str,
    mode: DataMode = DataMode.LIVE,
) -> None:
    snapshot_id = f"snapshot-{backtest_id}"
    with database.session_factory() as session:
        session.add(
            DataSnapshotORM(
                id=snapshot_id,
                mode=mode.value,
                state="fresh",
                latest_session=date(2026, 8, 14),
                manifest_json={},
                checksum=f"snapshot-checksum-{backtest_id}",
                active=False,
                created_at=NOW,
            )
        )
        session.flush()
        session.add(
            BacktestORM(
                id=backtest_id,
                snapshot_id=snapshot_id,
                mode=mode.value,
                strategy="price-baseline-v2",
                strategy_version_id=(strategy_version_id if mode is DataMode.LIVE else None),
                parameters_json={},
                metrics_json={},
                checksum=f"backtest-checksum-{backtest_id}",
                created_at=NOW,
            )
        )
        session.commit()


def _scenario_record(
    *,
    scenario_id: str = "scenario-1",
    backtest_id: str = "backtest-1",
    strategy_version_id: str = BASELINE_ID,
    scenario: str = "base_open",
) -> BacktestScenarioRecord:
    execution_name, cost_bps, delay_sessions = {
        "base_open": ("next_open", 15.0, 0),
        "cost_30": ("next_open", 30.0, 0),
        "cost_50": ("next_open", 50.0, 0),
        "next_vwap": ("next_vwap", 15.0, 0),
        "delay_one_session": ("delayed_open", 15.0, 1),
    }[scenario]
    execution = {"execution": execution_name, "whole_shares": True}

    def sessions_after(start: date, count: int) -> tuple[str, ...]:
        result: list[str] = []
        current = start
        while len(result) < count:
            if current.weekday() < 5:
                result.append(current.isoformat())
            current += timedelta(days=1)
        return tuple(result)

    train_sessions = sessions_after(date(2023, 1, 3), 100)
    purged_sessions = sessions_after(date.fromisoformat(train_sessions[-1]) + timedelta(days=1), 60)
    validation_sessions = sessions_after(
        date.fromisoformat(purged_sessions[-1]) + timedelta(days=1), 20
    )
    embargoed_sessions = sessions_after(
        date.fromisoformat(validation_sessions[-1]) + timedelta(days=1), 20
    )
    final_holdout_sessions = sessions_after(
        date.fromisoformat(embargoed_sessions[-1]) + timedelta(days=1), 252
    )
    folds = {
        "policy_version": "factor-promotion-v1",
        "purge_sessions": 60,
        "embargo_sessions": 20,
        "development_folds": (
            {
                "id": "fold-1",
                "train_sessions": train_sessions,
                "purged_sessions": purged_sessions,
                "validation_sessions": validation_sessions,
                "embargoed_sessions": embargoed_sessions,
                "coverage": 0.9,
            },
        ),
        "final_holdout_sessions": final_holdout_sessions,
    }
    costs = {"cost_bps": cost_bps}
    capacity = {"maximum_adv_participation": 0.05}
    metrics = {
        "holdout_sharpe": 0.8,
        "holdout_sharpe_gain": 0.2,
        "holdout_net_return_gain": 0.03,
        "drawdown_degradation": 0.01,
        "better_fold_ratio": 0.8,
        "cost_30bps_ir": 0.1,
        "stress_holdout_return": 0.01,
        "delayed_excess_return": 0.01,
        "breakeven_cost_multiple": 2.5,
        "maximum_adv_participation": 0.04,
        "portfolio_valid": 1,
        "deflated_sharpe_probability": 0.96,
    }
    start_session = date.fromisoformat(train_sessions[0])
    end_session = date.fromisoformat(final_holdout_sessions[-1])
    checksum = canonical_checksum(
        {
            "backtest_id": backtest_id,
            "strategy_version_id": strategy_version_id,
            "protocol": "promotion",
            "scenario": scenario,
            "execution_protocol_json": execution,
            "start_session": start_session,
            "end_session": end_session,
            "folds_json": folds,
            "costs_json": costs,
            "delay_sessions": delay_sessions,
            "capacity_json": capacity,
            "metrics_json": metrics,
        }
    )
    return BacktestScenarioRecord(
        id=scenario_id,
        backtest_id=backtest_id,
        strategy_version_id=strategy_version_id,
        protocol="promotion",
        scenario=scenario,
        execution_protocol_json=execution,
        start_session=start_session,
        end_session=end_session,
        folds_json=folds,
        costs_json=costs,
        delay_sessions=delay_sessions,
        capacity_json=capacity,
        metrics_json=metrics,
        checksum=checksum,
        created_at=NOW,
    )


def _scenario_payload_for_test(record: BacktestScenarioRecord) -> dict[str, object]:
    def thaw(value: object) -> object:
        if isinstance(value, Mapping):
            return {key: thaw(item) for key, item in value.items()}
        if isinstance(value, tuple):
            return [thaw(item) for item in value]
        return value

    return {
        "backtest_id": record.backtest_id,
        "strategy_version_id": record.strategy_version_id,
        "protocol": record.protocol,
        "scenario": record.scenario,
        "execution_protocol_json": thaw(record.execution_protocol_json),
        "start_session": record.start_session,
        "end_session": record.end_session,
        "folds_json": thaw(record.folds_json),
        "costs_json": thaw(record.costs_json),
        "delay_sessions": record.delay_sessions,
        "capacity_json": thaw(record.capacity_json),
        "metrics_json": thaw(record.metrics_json),
    }


def _rejection_record(*, rejection_id: str, ticker: str, offset: int) -> BacktestRejectionRecord:
    return BacktestRejectionRecord(
        id=rejection_id,
        scenario_id="scenario-1",
        signal_session=date(2026, 8, 12),
        execution_session=date(2026, 8, 13),
        ticker=ticker,
        action="buy",
        requested_shares=10.0,
        reason_code="adv_participation_exceeded",
        details_json={
            "maximum_adv_participation": 0.05,
            "requested_adv_participation": 0.06,
        },
        created_at=NOW + timedelta(seconds=offset),
    )


def _event_record(*, event_id: str = "event-candidate-created") -> StrategyVersionEventRecord:
    return StrategyVersionEventRecord(
        id=event_id,
        strategy_version_id=BASELINE_ID,
        mode=DataMode.LIVE,
        event_type="activation_requested",
        actor_type="system",
        actor_id=None,
        payload_json={},
        idempotency_key=f"key-{event_id}",
        created_at=NOW,
    )


def _activation_record(*, activation_id: str = "activation-pending") -> StrategyActivationRecord:
    return StrategyActivationRecord(
        id=activation_id,
        mode=DataMode.LIVE,
        strategy_version_id=BASELINE_ID,
        replaced_strategy_version_id=None,
        request_event_id="event-candidate-created",
        approved_by="user-1",
        approved_at=NOW,
        evidence_checksum=BASELINE_CONTENT_CHECKSUM,
        effective_snapshot_id=None,
        effective_signal_batch_id=None,
        rollback_of_activation_id=None,
        state="pending",
        warnings_json=(),
        note="Repository contract activation.",
        idempotency_key=f"key-{activation_id}",
        safe_error_json=None,
        created_at=NOW,
        activated_at=None,
    )


def _decision_record(*, decision_id: str = "decision-1") -> TodayDecisionRecord:
    decision = {"actions": [], "manual_execution": True}
    return TodayDecisionRecord(
        id=decision_id,
        snapshot_id="snapshot-decision",
        strategy_version_id=BASELINE_ID,
        mode=DataMode.LIVE,
        session=date(2026, 8, 17),
        decision_json=decision,
        checksum=canonical_checksum(
            {
                "snapshot_id": "snapshot-decision",
                "strategy_version_id": BASELINE_ID,
                "session": date(2026, 8, 17),
                "decision_json": decision,
            }
        ),
        created_at=NOW,
    )


def _v2_action(*, ticker: str = "AAPL", action: str = "reduce") -> dict[str, object]:
    return {
        "ticker": ticker,
        "company_name": "Apple Inc.",
        "action": action,
        "side": "sell",
        "reason_code": "target_rebalance",
        "reason": "当前权重高于正式策略目标，建议降低仓位。",
        "rank": 3,
        "score": 0.72,
        "coverage": 0.95,
        "current_holding": True,
        "sector": "Technology",
        "current_shares": 20.0,
        "target_shares": 12.0,
        "share_delta": -8.0,
        "current_price": 190.0,
        "current_value": 3800.0,
        "target_value": 2280.0,
        "dollar_delta": -1520.0,
        "current_weight": 0.38,
        "target_weight": 0.228,
        "weight_delta": -0.152,
        "cost_basis": 150.0,
        "unrealized_return": 0.2666666667,
        "risk_share": 0.31,
        "price_session": "2026-08-17",
        "price_source": "latest_adjusted_close",
        "positive_drivers": ["盈利质量", "价格动量"],
        "risk_driver": "持仓集中度偏高",
        "overlay_state": "base",
        "evidence": {
            "snapshot_id": "snapshot-decision",
            "strategy_version_id": BASELINE_ID,
            "capital_evidence_checksum": SHA_B,
            "news_state": "available",
            "ai_state": "unavailable",
        },
    }


def _personalized_decision_record(
    *,
    decision_id: str = "decision-v2",
    ticker: str = "AAPL",
    action: str = "reduce",
    created_at: datetime = NOW + timedelta(seconds=1),
) -> TodayDecisionRecord:
    decision = {
        "schema_version": 2,
        "portfolio_summary": {
            "portfolio_id": "portfolio-live",
            "position_count": 2,
            "cash_balance_usd": 1000.0,
            "holdings_value": 9000.0,
            "account_value": 10000.0,
            "cash_weight": 0.9,
            "volatility": 0.2,
            "beta": 1.1,
            "maximum_drawdown": 0.15,
            "position_concentration": 0.38,
            "turnover": 0.18,
        },
        "rebalance": {
            "price_session": "2026-08-17",
            "price_basis": "latest_adjusted_close",
            "fractional_shares": True,
            "weight_tolerance": 0.005,
            "target_position_count": 20,
            "target_position_weight": 0.045,
            "sector_position_limit": 5,
            "recommended_buy_value": 0.0,
            "recommended_sell_value": 1520.0,
            "target_cash_value": 1000.0,
            "projected_cash_after": 2520.0,
            "balance_basis": "provided_cash",
        },
        "actions": [_v2_action(ticker=ticker, action=action)],
        "manual_execution": True,
    }
    payload = {
        "schema_version": 2,
        "snapshot_id": "snapshot-decision",
        "strategy_version_id": BASELINE_ID,
        "portfolio_id": "portfolio-live",
        "portfolio_checksum": SHA_A,
        "capital_evidence_checksum": SHA_B,
        "session": date(2026, 8, 17),
        "decision_json": decision,
    }
    return TodayDecisionRecord(
        id=decision_id,
        snapshot_id="snapshot-decision",
        strategy_version_id=BASELINE_ID,
        mode=DataMode.LIVE,
        session=date(2026, 8, 17),
        decision_json=decision,
        checksum=canonical_checksum(payload),
        created_at=created_at,
        schema_version=2,
        portfolio_id="portfolio-live",
        portfolio_checksum=SHA_A,
        capital_evidence_checksum=SHA_B,
    )


def _add_decision_snapshot(database: Database) -> None:
    with database.session_factory() as session:
        session.add(
            DataSnapshotORM(
                id="snapshot-decision",
                mode="live",
                state="fresh",
                latest_session=date(2026, 8, 17),
                manifest_json={},
                checksum="snapshot-decision-checksum",
                active=False,
                created_at=NOW,
            )
        )
        session.commit()


def _add_live_portfolio(database: Database) -> None:
    with database.session_factory() as session:
        session.add(
            PortfolioORM(
                id="portfolio-live",
                name="Live portfolio",
                mode="live",
                cash_balance_cents=100_000,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.commit()


def _add_research_contexts(database: Database) -> None:
    with database.session_factory() as session:
        for index in (1, 2):
            run_id = f"run-{index}"
            session.add(
                QuantResearchRunORM(
                    id=run_id,
                    mode="live",
                    question="Repository contract",
                    max_rounds=3,
                    include_trading_reports=False,
                    state="running",
                    current_node="formalizing",
                    completed_rounds=3,
                    context_id=f"context-{index}",
                    campaign_id=None,
                    stop_reason=None,
                    error_json=None,
                    report_json=None,
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            session.add(
                ResearchContextSnapshotORM(
                    id=f"context-{index}",
                    run_id=run_id,
                    checksum=f"context-checksum-{index}",
                    relative_path=f"contexts/{index}.json",
                    manifest_json={},
                    created_at=NOW,
                )
            )
        session.commit()


def test_all_repository_records_are_frozen_and_slotted() -> None:
    records = (
        _factor_record(),
        _strategy_parts(MOMENTUM_FACTOR_ID)[0],
        _strategy_parts(MOMENTUM_FACTOR_ID)[1][0],
        _scenario_record(),
        _rejection_record(rejection_id="reject-1", ticker="MSFT", offset=0),
        _event_record(),
        _activation_record(),
        _decision_record(),
        ActiveStrategyRecord(DataMode.LIVE, BASELINE_ID, ACTIVATED_EVENT_ID, 1, NOW),
    )
    for record in records:
        assert record.__slots__
        field = dataclasses.fields(record)[0]
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(record, field.name, getattr(record, field.name))


def test_factor_versions_and_evaluation_records_round_trip_with_ordered_children(
    database: Database,
) -> None:
    _add_research_contexts(database)
    version = _factor_record()
    recipe = version.to_domain().recipe
    metrics, gates = _qualified_evidence(recipe)
    first = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-1",
        factor_version_id=version.id,
        context_snapshot_id="context-1",
        data_manifest_checksum=SHA_A,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={"report": {"relative_path": "report.json", "row_count": 1, "checksum": SHA_A}},
        verdict="qualified",
        created_at=NOW,
    )
    second = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-2",
        factor_version_id=version.id,
        context_snapshot_id="context-2",
        data_manifest_checksum=SHA_B,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={"report": {"relative_path": "report-2.json", "row_count": 2, "checksum": SHA_B}},
        verdict="qualified",
        created_at=NOW + timedelta(seconds=1),
    )
    evaluations = tuple(FactorEvaluationRecord.from_domain(item) for item in (second, first))

    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(version)
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        detail = unit.factors.get_detail(version.id)
    assert detail is not None
    assert detail.version == version
    assert detail.domain.recipe == _factor_recipe()
    assert detail.evaluations == ()
    assert tuple(item.id for item in sorted(evaluations, key=lambda item: item.created_at)) == (
        "evaluation-1",
        "evaluation-2",
    )
    assert isinstance(detail.version.expression_json, MappingProxyType)
    assert isinstance(evaluations[0].to_domain().metrics, MappingProxyType)


def test_missing_optional_source_coverage_round_trips_as_a_limited_record() -> None:
    version = _factor_record()
    recipe = version.to_domain().recipe
    metrics, gates = _qualified_evidence(recipe)
    definition = FACTOR_GATE_REGISTRY_V1[-1]
    optional_index = next(index for index, gate in enumerate(gates) if gate.code == definition.code)
    optional_gate = FactorGate(
        definition.code,
        "warning",
        None,
        definition.threshold,
        definition.hard,
        definition.missing_reason,
    )
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-optional-missing",
        factor_version_id=version.id,
        context_snapshot_id="context-1",
        data_manifest_checksum=SHA_A,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics={
            **metrics,
            "optional_source_dependencies": (FactorSource.NEWS_AI.value,),
            definition.code: None,
        },
        gates=(*gates[:optional_index], optional_gate, *gates[optional_index + 1 :]),
        artifacts={},
        verdict="limited",
        created_at=NOW,
    )
    stored = FactorEvaluationRecord.from_domain(evaluation)
    assert stored.to_domain().verdict == "limited"
    assert stored.to_domain().metrics[definition.code] is None


def test_repository_rejects_a_self_signed_evaluation_without_an_issued_attempt(
    database: Database,
) -> None:
    _add_research_contexts(database)
    version = _factor_record()
    recipe = version.to_domain().recipe
    metrics, gates = _qualified_evidence(recipe)
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="self-signed-evaluation",
        factor_version_id=version.id,
        context_snapshot_id="context-1",
        data_manifest_checksum=SHA_A,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={},
        verdict="qualified",
        created_at=NOW,
    )

    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(version)
        with pytest.raises(ValueError, match="repository-issued|authority"):
            unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(evaluation))


def test_repository_roundtrip_rejects_a_canonical_self_signed_row(database: Database) -> None:
    _add_research_contexts(database)
    version = _factor_record()
    recipe = version.to_domain().recipe
    metrics, gates = _qualified_evidence(recipe)
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="attempt-1",
        factor_version_id=version.id,
        context_snapshot_id="context-1",
        data_manifest_checksum=SHA_A,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={},
        verdict="qualified",
        created_at=NOW,
    )
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(version)
        unit.commit()
    with database.session_factory() as session:
        session.add(_evaluation_row(FactorEvaluationRecord.from_domain(evaluation)))
        session.commit()

    with ResearchUnitOfWork(database) as unit, pytest.raises(ValueError, match="lineage|authority"):
        unit.factors.get_evaluation(evaluation.id)


def test_factor_evaluation_read_revalidates_hostile_orm_json(database: Database) -> None:
    _add_research_contexts(database)
    version = _factor_record()
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(version)
        unit.commit()
    with database.session_factory() as session:
        session.add(
            FactorEvaluationORM(
                id="hostile-evaluation",
                factor_version_id=version.id,
                context_snapshot_id="context-1",
                data_manifest_checksum=SHA_A,
                judge_policy_version=FACTOR_PROMOTION_V1.version,
                metrics_json={"agent_metric": 1.0},
                gates_json=[],
                artifacts_manifest_json={},
                verdict="qualified",
                checksum=SHA_B,
                created_at=NOW,
            )
        )
        session.commit()
    with ResearchUnitOfWork(database) as unit, pytest.raises(ValueError, match="metrics"):
        unit.factors.get_evaluation("hostile-evaluation")


def test_repository_rejects_all_pass_v1_row_without_judge_authority(database: Database) -> None:
    _add_research_contexts(database)
    version = _factor_record()
    recipe = version.to_domain().recipe
    metrics, gates = _qualified_evidence(recipe)
    metrics.pop("judge_evidence")
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(version)
        unit.commit()
    with database.session_factory() as session:
        session.add(
            FactorEvaluationORM(
                id="hostile-all-pass-no-authority",
                factor_version_id=version.id,
                context_snapshot_id="context-1",
                data_manifest_checksum=SHA_A,
                judge_policy_version=FACTOR_PROMOTION_V1.version,
                metrics_json=metrics,
                gates_json=[
                    {
                        "code": gate.code,
                        "state": gate.state,
                        "actual": gate.actual,
                        "threshold": gate.threshold,
                        "hard": gate.hard,
                        "reason": gate.reason,
                    }
                    for gate in gates
                ],
                artifacts_manifest_json={},
                verdict="qualified",
                checksum=SHA_B,
                created_at=NOW,
            )
        )
        session.commit()

    with ResearchUnitOfWork(database) as unit, pytest.raises(ValueError, match="Judge evidence"):
        unit.factors.get_evaluation("hostile-all-pass-no-authority")


def test_repository_rejects_canonical_all_pass_row_with_negative_holdout(
    database: Database,
) -> None:
    _add_research_contexts(database)
    version = _factor_record()
    recipe = version.to_domain().recipe
    metrics, gates = _qualified_evidence(recipe)
    judge_evidence = dict(metrics["judge_evidence"])  # type: ignore[arg-type]
    holdout = dict(judge_evidence["holdout"])  # type: ignore[arg-type]
    holdout["quintile_spread_20d"] = -0.1
    holdout["primary_quintile_direction_pass"] = False
    holdout["evidence_checksum"] = canonical_checksum(
        {key: value for key, value in holdout.items() if key != "evidence_checksum"}
    )
    judge_evidence["holdout"] = holdout
    metrics["judge_evidence"] = judge_evidence
    evaluation_id = "hostile-canonical-negative-holdout"
    payload = _evaluation_payload(
        id=evaluation_id,
        factor_version_id=version.id,
        context_snapshot_id="context-1",
        data_manifest_checksum=SHA_A,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={},
        verdict="qualified",
        created_at=NOW,
    )
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(version)
        unit.commit()
    with database.session_factory() as session:
        session.add(
            FactorEvaluationORM(
                id=evaluation_id,
                factor_version_id=version.id,
                context_snapshot_id="context-1",
                data_manifest_checksum=SHA_A,
                judge_policy_version=FACTOR_PROMOTION_V1.version,
                metrics_json=metrics,
                gates_json=payload["gates"],
                artifacts_manifest_json={},
                verdict="qualified",
                checksum=canonical_checksum(payload),
                created_at=NOW,
            )
        )
        session.commit()

    with (
        ResearchUnitOfWork(database) as unit,
        pytest.raises(ValueError, match="negative holdout.*quintile gate"),
    ):
        unit.factors.get_evaluation(evaluation_id)


def test_strategy_version_round_trip_orders_factors_and_accepts_only_exact_baseline_alias(
    database: Database,
) -> None:
    factor_a = _factor_record(name="Quality A")
    factor_b = _factor_record(name="Quality B")
    recipe = StrategyRecipe.create(
        factors=(
            StrategyFactor(factor_b.id, 0.4, -1),
            StrategyFactor(factor_a.id, 0.6, 1),
        ),
        target_size=15,
        rebalance_rule="weekly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    version = StrategyVersionRecord(
        id=canonical_strategy_id(None, recipe),
        parent_version_id=None,
        target_size=15,
        rebalance_rule="weekly",
        hard_risk_policy_id="northstar-hard-risk-v1",
        created_by_run_id=None,
        content_checksum=canonical_strategy_content_checksum(recipe),
        created_at=NOW,
    )
    links = tuple(
        StrategyVersionFactorRecord(
            id=None,
            strategy_version_id=version.id,
            factor_version_id=item.factor_version_id,
            weight=item.weight,
            direction=item.direction,
            transform_json={"operator": "identity"},
            missing_policy_json={"missing": None},
        )
        for item in reversed(recipe.factors)
    )

    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(factor_a)
        unit.factors.add_version(factor_b)
        unit.strategies.add_version(version, links)
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        detail = unit.strategies.get_detail(version.id)
        baseline = unit.strategies.get_detail(BASELINE_ID)
        builtin_factor = unit.factors.get_version(MOMENTUM_FACTOR_ID)
    assert detail is not None
    assert tuple(item.factor_version_id for item in detail.factors) == tuple(
        sorted((factor_a.id, factor_b.id))
    )
    assert detail.domain == recipe
    assert baseline is not None
    assert builtin_factor is not None
    assert baseline.version.id == BASELINE_ID
    assert canonical_strategy_content_checksum(baseline.domain) == BASELINE_CONTENT_CHECKSUM
    with pytest.raises(ValueError, match="built-in factor"):
        dataclasses.replace(builtin_factor, code_checksum=SHA_A)
    with ResearchUnitOfWork(database) as unit:
        unit.strategies.add_version(baseline.version, baseline.factors)
        unit.commit()

    forged, forged_links = _strategy_parts(MOMENTUM_FACTOR_ID, record_id="price-baseline-v2-copy")
    with ResearchUnitOfWork(database) as unit, pytest.raises(ValueError, match="canonical"):
        unit.strategies.add_version(forged, forged_links)


def test_backtest_scenario_and_rejections_round_trip_in_stable_order(database: Database) -> None:
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    scenario = _scenario_record(scenario_id="scenario-base_open")
    later = _rejection_record(rejection_id="reject-b", ticker="MSFT", offset=1)
    earlier = _rejection_record(rejection_id="reject-a", ticker="AAPL", offset=0)
    with ResearchUnitOfWork(database) as unit:
        unit.backtests.add_promotion_scenarios(
            tuple(
                _scenario_record(
                    scenario_id=f"scenario-{name}",
                    scenario=name,
                )
                for name in (
                    "base_open",
                    "cost_30",
                    "cost_50",
                    "next_vwap",
                    "delay_one_session",
                )
            ),
            {
                "scenario-base_open": (
                    dataclasses.replace(later, scenario_id="scenario-base_open"),
                    dataclasses.replace(earlier, scenario_id="scenario-base_open"),
                )
            },
        )
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        detail = unit.backtests.get_detail(scenario.id)
    assert detail is not None
    assert detail.scenario == scenario
    assert tuple(item.id for item in detail.rejections) == ("reject-a", "reject-b")
    assert isinstance(detail.scenario.execution_protocol_json, MappingProxyType)


def test_single_scenario_api_rejects_promotion_and_aggregate_requires_exact_set(
    database: Database,
) -> None:
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    records = tuple(
        _scenario_record(scenario_id=f"scenario-{name}", scenario=name)
        for name in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
    )
    with ResearchUnitOfWork(database) as unit:
        with pytest.raises(ValueError, match="aggregate"):
            unit.backtests.add_scenario(records[0])
        with pytest.raises(ValueError, match="exact complete"):
            unit.backtests.add_promotion_scenarios(records[:-1])
        unit.backtests.add_promotion_scenarios(records)
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert all(unit.backtests.get_scenario(record.id) == record for record in records)


def test_promotion_aggregate_is_idempotent_by_canonical_set_not_submission_metadata(
    database: Database,
) -> None:
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    records = tuple(
        _scenario_record(scenario_id=f"scenario-{name}", scenario=name)
        for name in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
    )
    with ResearchUnitOfWork(database) as unit:
        assert unit.backtests.add_promotion_scenarios(records) == records
        unit.commit()

    retry = tuple(
        dataclasses.replace(
            record,
            id=f"retry-{record.scenario}",
            created_at=NOW + timedelta(seconds=1),
        )
        for record in records
    )
    altered: list[BacktestScenarioRecord] = []
    for record in retry:
        if record.scenario != "cost_50":
            altered.append(record)
            continue
        metrics = {**dict(record.metrics_json), "holdout_sharpe": 0.81}
        altered.append(
            dataclasses.replace(
                record,
                id="conflict-cost_50",
                metrics_json=metrics,
                checksum=canonical_checksum(
                    {**_scenario_payload_for_test(record), "metrics_json": metrics}
                ),
            )
        )
    with ResearchUnitOfWork(database) as unit:
        resolved = unit.backtests.add_promotion_scenarios(retry)
        assert tuple(item.id for item in resolved) == tuple(item.id for item in records)
        with pytest.raises(ImmutableRecordConflictError, match="promotion scenario set"):
            unit.backtests.add_promotion_scenarios(tuple(altered))
        assert unit.backtests.get_scenario("conflict-cost_50") is None
        unit.commit()


def test_promotion_aggregate_retries_require_the_exact_rejection_child_sets(
    database: Database,
) -> None:
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    records = tuple(
        _scenario_record(scenario_id=f"scenario-{name}", scenario=name)
        for name in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
    )
    stored_rejection = dataclasses.replace(
        _rejection_record(rejection_id="stored-rejection", ticker="AAPL", offset=0),
        scenario_id=records[0].id,
    )
    with ResearchUnitOfWork(database) as unit:
        unit.backtests.add_promotion_scenarios(records, {records[0].id: (stored_rejection,)})
        unit.commit()

    retry = tuple(
        dataclasses.replace(
            record,
            id=f"retry-{record.scenario}",
            created_at=NOW + timedelta(seconds=1),
        )
        for record in records
    )
    equivalent_rejection = dataclasses.replace(
        stored_rejection,
        id="retry-rejection",
        scenario_id=retry[0].id,
        created_at=NOW + timedelta(seconds=2),
    )
    changed_rejections = (
        dataclasses.replace(equivalent_rejection, signal_session=date(2026, 8, 11)),
        dataclasses.replace(equivalent_rejection, execution_session=date(2026, 8, 14)),
        dataclasses.replace(equivalent_rejection, ticker="MSFT"),
        dataclasses.replace(equivalent_rejection, action="sell"),
        dataclasses.replace(equivalent_rejection, requested_shares=11.0),
        dataclasses.replace(
            equivalent_rejection,
            details_json={
                "maximum_adv_participation": 0.05,
                "requested_adv_participation": 0.07,
            },
        ),
        dataclasses.replace(
            equivalent_rejection,
            reason_code="missing_execution_price",
            details_json={"price_field": "open"},
        ),
    )
    extra_rejection = dataclasses.replace(
        equivalent_rejection,
        id="extra-rejection",
        ticker="MSFT",
    )
    with ResearchUnitOfWork(database) as unit:
        resolved = unit.backtests.add_promotion_scenarios(
            retry, {retry[0].id: (equivalent_rejection,)}
        )
        assert tuple(item.id for item in resolved) == tuple(item.id for item in records)
        for proposed_rejections in (
            {},
            *({retry[0].id: (rejection,)} for rejection in changed_rejections),
            {retry[0].id: (equivalent_rejection, extra_rejection)},
        ):
            with pytest.raises(ImmutableRecordConflictError, match="promotion scenario set"):
                unit.backtests.add_promotion_scenarios(retry, proposed_rejections)
        unit.commit()


def test_promotion_aggregate_rejects_a_new_rejection_on_an_empty_retry(
    database: Database,
) -> None:
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    records = tuple(
        _scenario_record(scenario_id=f"scenario-{name}", scenario=name)
        for name in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
    )
    with ResearchUnitOfWork(database) as unit:
        unit.backtests.add_promotion_scenarios(records)
        unit.commit()

    retry = tuple(dataclasses.replace(record, id=f"retry-{record.scenario}") for record in records)
    unexpected_rejection = dataclasses.replace(
        _rejection_record(rejection_id="unexpected-rejection", ticker="AAPL", offset=0),
        scenario_id=retry[0].id,
    )
    with ResearchUnitOfWork(database) as unit:
        with pytest.raises(ImmutableRecordConflictError, match="promotion scenario set"):
            unit.backtests.add_promotion_scenarios(retry, {retry[0].id: (unexpected_rejection,)})
        unit.commit()


def test_promotion_aggregate_rolls_back_all_new_rows_on_late_conflict(database: Database) -> None:
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    scenarios = tuple(
        _scenario_record(scenario_id=f"scenario-{name}", scenario=name)
        for name in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
    )
    with ResearchUnitOfWork(database) as unit:
        unit.backtests.add_promotion_scenarios(scenarios)
        unit.commit()

    attempted_records: list[BacktestScenarioRecord] = []
    for record in scenarios:
        if record.scenario == "cost_50":
            attempted_records.append(
                dataclasses.replace(record, created_at=record.created_at + timedelta(seconds=1))
            )
            continue
        metrics = {**dict(record.metrics_json), "holdout_sharpe": 0.81}
        payload = {**_scenario_payload_for_test(record), "metrics_json": metrics}
        attempted_records.append(
            dataclasses.replace(
                record,
                id=f"attempt-{record.scenario}",
                metrics_json=metrics,
                checksum=canonical_checksum(payload),
            )
        )
    attempted = tuple(attempted_records)
    with ResearchUnitOfWork(database) as unit:
        with pytest.raises(ImmutableRecordConflictError, match="immutable record conflict"):
            unit.backtests.add_promotion_scenarios(attempted)
        assert all(
            unit.backtests.get_scenario(record.id) is None
            for record in attempted
            if record.id.startswith("attempt-")
        )


def test_promotion_aggregate_late_integrity_error_is_atomic_and_keeps_uow_usable(
    database: Database,
) -> None:
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    records = tuple(
        _scenario_record(scenario_id=f"scenario-{name}", scenario=name)
        for name in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
    )
    shared_rejection = _rejection_record(
        rejection_id="duplicate-rejection", ticker="AAPL", offset=0
    )
    rejections = {
        records[0].id: (dataclasses.replace(shared_rejection, scenario_id=records[0].id),),
        records[-1].id: (dataclasses.replace(shared_rejection, scenario_id=records[-1].id),),
    }
    with ResearchUnitOfWork(database) as unit:
        with pytest.raises(ImmutableRecordConflictError, match="promotion scenario set"):
            unit.backtests.add_promotion_scenarios(records, rejections)
        assert all(unit.backtests.get_scenario(record.id) is None for record in records)
        unit.commit()


def test_promotion_protocol_requires_exact_ordered_holdout_and_purged_fold_structure() -> None:
    record = _scenario_record()
    assert record.folds_json["policy_version"] == "factor-promotion-v1"
    assert record.folds_json["purge_sessions"] == 60
    assert record.folds_json["embargo_sessions"] == 20
    assert len(record.folds_json["final_holdout_sessions"]) == 252
    for changes in (
        {"policy_version": "agent-policy"},
        {"purge_sessions": 59},
        {"embargo_sessions": 19},
        {"final_holdout_sessions": tuple(reversed(record.folds_json["final_holdout_sessions"]))},
        {"final_holdout_sessions": record.folds_json["final_holdout_sessions"][:-1]},
    ):
        folds = {**dict(_scenario_payload_for_test(record)["folds_json"]), **changes}
        payload = {**_scenario_payload_for_test(record), "folds_json": folds}
        with pytest.raises(ValueError, match="promotion|holdout|purge|embargo|session"):
            dataclasses.replace(
                record,
                folds_json=folds,
                checksum=canonical_checksum(payload),
            )


def test_activation_event_activation_and_today_decision_round_trip(database: Database) -> None:
    event_record = _event_record()
    activation = _activation_record()
    _add_decision_snapshot(database)
    decision = _decision_record()
    with ResearchUnitOfWork(database) as unit:
        unit.activations.add_event(event_record)
        unit.activations.add_activation(activation)
        unit.today_decisions.add(decision)
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.activations.get_event(event_record.id) == event_record
        assert unit.activations.get_activation(activation.id) == activation
        assert unit.today_decisions.get(decision.id) == decision
        assert unit.today_decisions.list(limit=10) == (decision,)


def test_v2_today_decision_round_trips_and_queries_exact_portfolio(database: Database) -> None:
    _add_decision_snapshot(database)
    _add_live_portfolio(database)
    decision = _personalized_decision_record()
    with ResearchUnitOfWork(database) as unit:
        unit.today_decisions.add(decision)
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.today_decisions.get(decision.id) == decision
        assert unit.today_decisions.latest_v2() == decision
        assert unit.today_decisions.latest_v2(portfolio_id="portfolio-live") == decision
        assert unit.today_decisions.list_for_ticker("aapl", limit=5) == (decision,)


def test_v2_today_decision_rejects_unknown_sensitive_and_noncanonical_content() -> None:
    valid = _personalized_decision_record()
    bad_action = {**dict(valid.decision_json["actions"][0]), "raw_payload": {"api_key": "x"}}
    bad_decision = {**dict(valid.decision_json), "actions": [bad_action]}
    with pytest.raises(ValueError, match="strict schema"):
        dataclasses.replace(valid, decision_json=bad_decision)
    with pytest.raises(ValueError, match="canonical"):
        dataclasses.replace(valid, checksum=SHA_B)


def test_v2_today_decision_accepts_strict_factor_details_without_breaking_legacy_rows() -> None:
    legacy = _personalized_decision_record()
    assert "factor_details" not in legacy.decision_json["actions"][0]

    decision = _thaw_test_json(legacy.decision_json)
    assert isinstance(decision, dict)
    decision["actions"][0]["factor_details"] = {
        "group_scores": {
            "momentum": 61.2,
            "quality": 82.4,
            "value": None,
            "risk": 70.0,
        },
        "reason_codes": ["low_factor_coverage"],
    }
    checksum = canonical_checksum(
        {
            "schema_version": 2,
            "snapshot_id": legacy.snapshot_id,
            "strategy_version_id": legacy.strategy_version_id,
            "portfolio_id": legacy.portfolio_id,
            "portfolio_checksum": legacy.portfolio_checksum,
            "capital_evidence_checksum": legacy.capital_evidence_checksum,
            "session": legacy.session,
            "decision_json": decision,
        }
    )
    enriched = dataclasses.replace(legacy, decision_json=decision, checksum=checksum)

    assert enriched.decision_json["actions"][0]["factor_details"] == {
        "group_scores": {
            "momentum": 61.2,
            "quality": 82.4,
            "value": None,
            "risk": 70.0,
        },
        "reason_codes": ("low_factor_coverage",),
    }


@pytest.mark.parametrize(
    "factor_details",
    (
        {"group_scores": {"momentum": 60.0}, "reason_codes": []},
        {
            "group_scores": {
                "momentum": 60.0,
                "quality": 70.0,
                "value": 50.0,
                "risk": 80.0,
            },
            "reason_codes": ["api_key=secret"],
        },
    ),
)
def test_v2_today_decision_rejects_malformed_factor_details(
    factor_details: dict[str, object],
) -> None:
    valid = _personalized_decision_record()
    decision = _thaw_test_json(valid.decision_json)
    assert isinstance(decision, dict)
    decision["actions"][0]["factor_details"] = factor_details
    checksum = canonical_checksum(
        {
            "schema_version": 2,
            "snapshot_id": valid.snapshot_id,
            "strategy_version_id": valid.strategy_version_id,
            "portfolio_id": valid.portfolio_id,
            "portfolio_checksum": valid.portfolio_checksum,
            "capital_evidence_checksum": valid.capital_evidence_checksum,
            "session": valid.session,
            "decision_json": decision,
        }
    )

    with pytest.raises(ValueError, match="factor|schema|reason"):
        dataclasses.replace(valid, decision_json=decision, checksum=checksum)


@pytest.mark.parametrize(
    "changes",
    (
        {"action": "review", "side": "hold"},
        {"target_value": 2_281.0},
        {"dollar_delta": 1_520.0},
    ),
)
def test_v2_today_decision_rejects_executable_review_and_inconsistent_amounts(
    changes: dict[str, object],
) -> None:
    valid = _personalized_decision_record()
    decision = _thaw_test_json(valid.decision_json)
    assert isinstance(decision, dict)
    action = {**decision["actions"][0], **changes}
    decision["actions"] = [action]
    checksum = canonical_checksum(
        {
            "schema_version": 2,
            "snapshot_id": valid.snapshot_id,
            "strategy_version_id": valid.strategy_version_id,
            "portfolio_id": valid.portfolio_id,
            "portfolio_checksum": valid.portfolio_checksum,
            "capital_evidence_checksum": valid.capital_evidence_checksum,
            "session": valid.session,
            "decision_json": decision,
        }
    )
    with pytest.raises(ValueError, match="review|amount|direction|value"):
        dataclasses.replace(valid, decision_json=decision, checksum=checksum)


def test_ticker_history_returns_v2_then_safe_v1_without_amounts(database: Database) -> None:
    _add_decision_snapshot(database)
    _add_live_portfolio(database)
    legacy_json = {
        "actions": [
            {
                "ticker": "AAPL",
                "action": "hold",
                "rank": 1,
                "score": 0.8,
                "current_holding": True,
                "target_weight": 0.2,
                "reason_code": "holding_review",
            }
        ],
        "manual_execution": True,
    }
    legacy = TodayDecisionRecord(
        id="decision-v1-aapl",
        snapshot_id="snapshot-decision",
        strategy_version_id=BASELINE_ID,
        mode=DataMode.LIVE,
        session=date(2026, 8, 17),
        decision_json=legacy_json,
        checksum=canonical_checksum(
            {
                "snapshot_id": "snapshot-decision",
                "strategy_version_id": BASELINE_ID,
                "session": date(2026, 8, 17),
                "decision_json": legacy_json,
            }
        ),
        created_at=NOW,
    )
    current = _personalized_decision_record()
    with ResearchUnitOfWork(database) as unit:
        unit.today_decisions.add(legacy)
        unit.today_decisions.add(current)
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        history = unit.today_decisions.list_for_ticker("AAPL", limit=5)
    assert [record.id for record in history] == [current.id, legacy.id]
    assert history[1].schema_version == 1
    assert set(history[1].decision_json["actions"][0]) == {
        "ticker",
        "action",
        "rank",
        "score",
        "current_holding",
        "target_weight",
        "reason_code",
    }


def test_content_writes_are_idempotent_and_same_id_different_content_conflicts(
    database: Database,
) -> None:
    factor = _factor_record()
    strategy, links = _strategy_parts(factor.id)
    _add_live_backtest(database, backtest_id="backtest-1", strategy_version_id=BASELINE_ID)
    scenarios = tuple(
        _scenario_record(scenario_id=f"scenario-{name}", scenario=name)
        for name in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
    )
    event_record = _event_record()
    activation = _activation_record()
    _add_decision_snapshot(database)
    decision = _decision_record()
    with ResearchUnitOfWork(database) as unit:
        for _ in range(2):
            unit.factors.add_version(factor)
            unit.strategies.add_version(strategy, links)
            unit.backtests.add_promotion_scenarios(scenarios)
            unit.activations.add_event(event_record)
            unit.activations.add_activation(activation)
            unit.today_decisions.add(decision)
        unit.commit()

    conflicts = (
        lambda unit: unit.factors.add_version(dataclasses.replace(factor, code_checksum=SHA_B)),
        lambda unit: unit.strategies.add_version(
            strategy, (dataclasses.replace(links[0], direction=-1),)
        ),
        lambda unit: unit.activations.add_event(
            dataclasses.replace(event_record, actor_type="user")
        ),
        lambda unit: unit.activations.add_activation(
            dataclasses.replace(activation, note="Different immutable note.")
        ),
    )
    for operation in conflicts:
        with (
            ResearchUnitOfWork(database) as unit,
            pytest.raises(ImmutableRecordConflictError, match="immutable record conflict"),
        ):
            operation(unit)


def test_factor_and_strategy_keyset_cursors_are_stable_and_strict(database: Database) -> None:
    factors = tuple(
        _factor_record(name=f"Quality {index}", created_at=NOW + timedelta(seconds=index))
        for index in range(3)
    )
    with ResearchUnitOfWork(database) as unit:
        for factor in factors:
            unit.factors.add_version(factor)
            strategy, links = _strategy_parts(factor.id, created_at=factor.created_at)
            unit.strategies.add_version(strategy, links)
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        first_page, factor_cursor = unit.factors.list_factor_versions(limit=2, cursor=None)
        second_page, final_cursor = unit.factors.list_factor_versions(
            limit=100, cursor=factor_cursor
        )
        strategy_page, strategy_cursor = unit.strategies.list_strategy_versions(
            limit=2, cursor=None
        )
        next_strategies, _ = unit.strategies.list_strategy_versions(
            limit=100, cursor=strategy_cursor
        )
    factor_ids = tuple(item.id for item in first_page + second_page)
    assert len(factor_ids) == len(set(factor_ids))
    assert tuple(item.created_at for item in first_page) == tuple(
        sorted((item.created_at for item in first_page), reverse=True)
    )
    assert final_cursor is None
    assert set(item.id for item in strategy_page).isdisjoint(item.id for item in next_strategies)

    malformed = (
        "not-base64",
        "e30",
        "eyJ2IjoyLCJjcmVhdGVkX2F0IjoiMjAyNi0wOC0xN1QxMjowMDowMFoiLCJpZCI6IngifQ",
        "eyJ2IjoxLCJjcmVhdGVkX2F0IjoiTmFOIiwiaWQiOiJ4IiwiZXh0cmEiOnRydWV9",
    )
    with ResearchUnitOfWork(database) as unit:
        for cursor in malformed:
            with pytest.raises(ValueError, match="cursor"):
                unit.factors.list_factor_versions(limit=2, cursor=cursor)
        for invalid_limit in (0, 101, True):
            with pytest.raises(ValueError, match="limit"):
                unit.strategies.list_strategy_versions(limit=invalid_limit, cursor=None)


def test_strategy_list_and_detail_use_fixed_query_counts(database: Database) -> None:
    factors = tuple(_factor_record(name=f"Factor {index}") for index in range(4))
    with ResearchUnitOfWork(database) as unit:
        for factor in factors:
            unit.factors.add_version(factor)
            strategy, links = _strategy_parts(factor.id)
            unit.strategies.add_version(strategy, links)
        unit.commit()

    statements: list[str] = []

    def count_statement(*args: object) -> None:
        statements.append(str(args[2]))

    event.listen(database.engine, "before_cursor_execute", count_statement)
    try:
        with ResearchUnitOfWork(database) as unit:
            page, _ = unit.strategies.list_strategy_versions(limit=100, cursor=None)
        list_count = len(statements)
        statements.clear()
        with ResearchUnitOfWork(database) as unit:
            assert unit.strategies.get_detail(page[0].id) is not None
        detail_count = len(statements)
    finally:
        event.remove(database.engine, "before_cursor_execute", count_statement)
    assert list_count == 2
    assert detail_count == 2


def test_formal_research_rejects_demo_and_invalid_json_without_persisting(
    database: Database,
) -> None:
    with pytest.raises(ValueError, match="LIVE"):
        dataclasses.replace(_event_record(), mode=DataMode.DEMO)
    with pytest.raises(ValueError, match="LIVE"):
        dataclasses.replace(_decision_record(), mode=DataMode.DEMO)
    with pytest.raises(ValueError, match="finite"):
        dataclasses.replace(_scenario_record(), metrics_json={"sharpe": math.nan})
    with pytest.raises(ValueError, match="safe error"):
        dataclasses.replace(
            _activation_record(),
            state="failed",
            activated_at=None,
            safe_error_json={
                "code": "agent_failed",
                "retryable": False,
                "message": "Bearer raw-secret",
            },
        )
    _add_live_backtest(
        database,
        backtest_id="backtest-demo",
        strategy_version_id=BASELINE_ID,
        mode=DataMode.DEMO,
    )
    with ResearchUnitOfWork(database) as unit, pytest.raises(ValueError, match="LIVE"):
        unit.backtests.add_promotion_scenarios(
            tuple(
                _scenario_record(
                    backtest_id="backtest-demo",
                    scenario_id=f"demo-{name}",
                    scenario=name,
                )
                for name in (
                    "base_open",
                    "cost_30",
                    "cost_50",
                    "next_vwap",
                    "delay_one_session",
                )
            )
        )


def test_repository_results_do_not_expose_mutable_json_aliases(database: Database) -> None:
    expression = {"operator": "column", "name": "return_on_equity"}
    record = dataclasses.replace(_factor_record(), expression_json=expression)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(record)
        unit.commit()
    expression["name"] = "tampered"
    with ResearchUnitOfWork(database) as unit:
        stored = unit.factors.get_version(record.id)
    assert stored is not None
    assert stored.expression_json["name"] == "return_on_equity"
    with pytest.raises(TypeError):
        stored.expression_json["name"] = "tampered"  # type: ignore[index]


def test_unit_of_work_does_not_autocommit_and_rolls_back_late_failure(
    database: Database,
) -> None:
    uncommitted = _factor_record(name="Uncommitted")
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(uncommitted)
    with ResearchUnitOfWork(database) as unit:
        assert unit.factors.get_version(uncommitted.id) is None

    rolled_back = _factor_record(name="Rolled back")
    broken_event = dataclasses.replace(
        _event_record(event_id="event-missing-strategy"),
        strategy_version_id="missing-strategy",
    )
    with pytest.raises(IntegrityError):
        with ResearchUnitOfWork(database) as unit:
            unit.factors.add_version(rolled_back)
            unit.activations.add_event(broken_event)
            unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.factors.get_version(rolled_back.id) is None


def test_active_pointer_cas_returns_false_only_for_lock_mismatch(database: Database) -> None:
    with ResearchUnitOfWork(database, clock=lambda: NOW) as unit:
        stale = unit.activations.compare_and_set_active(
            DataMode.LIVE,
            expected_version=2,
            strategy_version_id="invalid-but-not-evaluated",
            event_id="invalid-but-not-evaluated",
        )
        unit.commit()
    assert stale is False
    with ResearchUnitOfWork(database) as unit:
        assert unit.activations.get_active(DataMode.LIVE) == ActiveStrategyRecord(
            mode=DataMode.LIVE,
            strategy_version_id=BASELINE_ID,
            activation_event_id=ACTIVATED_EVENT_ID,
            lock_version=1,
            updated_at=datetime(2026, 8, 17, 0, 0, 1, tzinfo=UTC),
        )


def test_active_pointer_cas_does_not_hide_invalid_relationship_or_mode(database: Database) -> None:
    with pytest.raises(ValueError, match="LIVE"):
        with ResearchUnitOfWork(database) as unit:
            unit.activations.compare_and_set_active(
                DataMode.DEMO,
                expected_version=1,
                strategy_version_id=BASELINE_ID,
                event_id=ACTIVATED_EVENT_ID,
            )
    with pytest.raises(IntegrityError):
        with ResearchUnitOfWork(database) as unit:
            unit.activations.compare_and_set_active(
                DataMode.LIVE,
                expected_version=1,
                strategy_version_id="missing-strategy",
                event_id="missing-event",
            )
            unit.commit()


@pytest.mark.parametrize(
    "factory",
    (
        lambda: dataclasses.replace(_factor_record(), id="f" * 64),
        lambda: dataclasses.replace(_factor_record(), code_checksum="not-a-checksum"),
        lambda: dataclasses.replace(_strategy_parts(MOMENTUM_FACTOR_ID)[0], content_checksum=SHA_A),
    ),
)
def test_noncanonical_factor_and_strategy_identity_cannot_be_written(
    database: Database, factory: object
) -> None:
    with (
        ResearchUnitOfWork(database) as unit,
        pytest.raises(ValueError, match="canonical|checksum"),
    ):
        invalid = factory()  # type: ignore[operator]
        if isinstance(invalid, FactorVersionRecord):
            unit.factors.add_version(invalid)
        else:
            _, links = _strategy_parts(MOMENTUM_FACTOR_ID)
            unit.strategies.add_version(invalid, links)


def test_uow_propagates_context_exception_and_rolls_back(database: Database) -> None:
    record = _factor_record(name="Context rollback")
    with pytest.raises(RuntimeError, match="late failure"):
        with ResearchUnitOfWork(database) as unit:
            unit.factors.add_version(record)
            raise RuntimeError("late failure")
    with ResearchUnitOfWork(database) as unit:
        assert unit.factors.get_version(record.id) is None


def test_promotion_scenario_uses_fixed_registry_strict_evidence_and_canonical_checksum() -> None:
    record = _scenario_record()
    assert record.scenario == "base_open"
    for changes, message in (
        ({"scenario": "agent_scenario"}, "scenario"),
        (
            {
                "execution_protocol_json": {
                    "execution": "next_open",
                    "whole_shares": True,
                    "order_type": "market",
                }
            },
            "schema",
        ),
        ({"costs_json": {"cost_bps": 1.0}}, "cost"),
        ({"delay_sessions": 1}, "delay"),
        ({"capacity_json": {"maximum_adv_participation": 0.9}}, "capacity"),
        (
            {
                "folds_json": {
                    **dict(record.folds_json),
                    "development_folds": (
                        {
                            **dict(record.folds_json["development_folds"][0]),
                            "raw": "provider",
                        },
                    ),
                }
            },
            "fold",
        ),
        ({"metrics_json": {**dict(record.metrics_json), "raw_order": 1}}, "metric"),
        (
            {
                "metrics_json": {
                    **dict(record.metrics_json),
                    "breakeven_cost_multiple": 1_000_000.0,
                }
            },
            "bounds",
        ),
        ({"checksum": SHA_A}, "checksum"),
    ):
        with pytest.raises(ValueError, match=message):
            dataclasses.replace(record, **changes)


@pytest.mark.parametrize(
    ("scenario", "execution", "cost_bps", "delay_sessions"),
    [
        ("base_open", "next_open", 15.0, 0),
        ("cost_30", "next_open", 30.0, 0),
        ("cost_50", "next_open", 50.0, 0),
        ("next_vwap", "next_vwap", 15.0, 0),
        ("delay_one_session", "delayed_open", 15.0, 1),
    ],
)
def test_each_promotion_scenario_has_one_fixed_execution_contract(
    scenario: str, execution: str, cost_bps: float, delay_sessions: int
) -> None:
    record = _scenario_record(scenario=scenario)
    assert record.execution_protocol_json == {"execution": execution, "whole_shares": True}
    assert record.costs_json == {"cost_bps": cost_bps}
    assert record.delay_sessions == delay_sessions
    assert record.capacity_json == {"maximum_adv_participation": 0.05}


def test_scenario_checksum_uses_normalized_numeric_payload() -> None:
    record = _scenario_record()
    normalized = dataclasses.replace(
        record,
        costs_json={"cost_bps": 15},
        capacity_json={"maximum_adv_participation": 0.050},
    )
    assert normalized.checksum == record.checksum
    assert normalized.costs_json == {"cost_bps": 15.0}


def test_today_decision_requires_manual_safe_actions_and_canonical_checksum() -> None:
    record = _decision_record()
    safe_action = {
        "ticker": "AAPL",
        "action": "review",
        "rank": 1,
        "score": 0.8,
        "current_holding": True,
        "target_weight": 0.05,
        "reason_code": "holding_review",
    }
    payload = {"actions": [safe_action], "manual_execution": True}
    valid = dataclasses.replace(
        record,
        decision_json=payload,
        checksum=canonical_checksum(
            {
                "snapshot_id": record.snapshot_id,
                "strategy_version_id": record.strategy_version_id,
                "session": record.session,
                "decision_json": payload,
            }
        ),
    )
    assert valid.decision_json["manual_execution"] is True
    for payload in (
        {"actions": [], "manual_execution": False},
        {"actions": [], "manual_execution": True, "orders": []},
        {"actions": [{**safe_action, "provider_payload": {}}], "manual_execution": True},
        {"actions": [{**safe_action, "credentials": "secret"}], "manual_execution": True},
    ):
        with pytest.raises(ValueError, match="decision|action|manual"):
            dataclasses.replace(record, decision_json=payload)
    with pytest.raises(ValueError, match="checksum"):
        dataclasses.replace(record, checksum=SHA_A)


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        ("created", {"raw": "exception"}),
        ("activation_requested", {"source": "agent"}),
        ("validation_failed", {"exception": "provider traceback"}),
        ("activated", {"activation_id": "a"}),
        (
            "activated",
            {
                "activation_id": "a",
                "effective_snapshot_id": "snapshot-a",
                "effective_signal_batch_id": "batch-a",
                "extra": True,
            },
        ),
    ],
)
def test_strategy_events_reject_arbitrary_or_incomplete_payloads(
    event_type: str, payload: dict[str, object]
) -> None:
    with pytest.raises(ValueError, match="payload"):
        dataclasses.replace(_event_record(), event_type=event_type, payload_json=payload)


def test_backtest_rejection_uses_fixed_reason_details_without_raw_payload() -> None:
    record = _rejection_record(rejection_id="reject-safe", ticker="AAPL", offset=0)
    with pytest.raises(ValueError, match="reason"):
        dataclasses.replace(record, reason_code="broker_rejected")
    with pytest.raises(ValueError, match="details"):
        dataclasses.replace(record, details_json={"raw_provider_response": "secret"})


def test_content_idempotency_ignores_provenance_but_not_canonical_content(
    database: Database,
) -> None:
    factor = _factor_record()
    strategy, links = _strategy_parts(factor.id)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(factor)
        unit.strategies.add_version(strategy, links)
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(
            dataclasses.replace(
                factor, created_by_run_id="retry-run", created_at=NOW + timedelta(days=1)
            )
        )
        unit.strategies.add_version(
            dataclasses.replace(
                strategy, created_by_run_id="retry-run", created_at=NOW + timedelta(days=1)
            ),
            links,
        )
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.factors.get_version(factor.id) == factor
        assert unit.strategies.get_version(strategy.id) == strategy


def test_event_and_activation_idempotency_keys_control_identity(database: Database) -> None:
    event_record = _event_record()
    activation = _activation_record()
    with ResearchUnitOfWork(database) as unit:
        assert unit.activations.add_event(event_record) == event_record
        assert unit.activations.add_activation(activation) == activation
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        resolved_event = unit.activations.add_event(
            dataclasses.replace(
                event_record, id="event-retry", created_at=NOW + timedelta(seconds=1)
            )
        )
        resolved_activation = unit.activations.add_activation(
            dataclasses.replace(
                activation, id="activation-retry", created_at=NOW + timedelta(seconds=1)
            )
        )
        assert resolved_event.id == event_record.id
        assert resolved_activation.id == activation.id
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.activations.get_event(event_record.id) == event_record
        assert unit.activations.get_event("event-retry") is None
        assert unit.activations.get_activation(activation.id) == activation
        assert unit.activations.get_activation("activation-retry") is None
    with ResearchUnitOfWork(database) as unit:
        with pytest.raises(ImmutableRecordConflictError):
            unit.activations.add_event(
                dataclasses.replace(event_record, id="event-conflict", actor_type="user")
            )
        with pytest.raises(ImmutableRecordConflictError):
            unit.activations.add_activation(
                dataclasses.replace(activation, id="activation-conflict", note="Different note.")
            )


def test_uow_invalidates_all_handles_on_exit_and_rejects_cross_thread_use(
    database: Database,
) -> None:
    unit = ResearchUnitOfWork(database)
    with unit:
        factors = unit.factors
        with ThreadPoolExecutor(max_workers=1) as executor:
            error = executor.submit(factors.get_version, MOMENTUM_FACTOR_ID).exception()
        assert isinstance(error, ResearchUnitOfWorkLifecycleError)
    with pytest.raises(ResearchUnitOfWorkLifecycleError, match="not active"):
        factors.get_version(MOMENTUM_FACTOR_ID)
    with pytest.raises(ResearchUnitOfWorkLifecycleError, match="not active"):
        unit.commit()
    with unit:
        assert unit.factors.get_version(MOMENTUM_FACTOR_ID) is not None
        with pytest.raises(ResearchUnitOfWorkLifecycleError, match="not active"):
            factors.get_version(MOMENTUM_FACTOR_ID)


def test_cursor_is_endpoint_bound_and_size_limited(database: Database) -> None:
    factors = tuple(_factor_record(name=f"Cursor {index}") for index in range(3))
    with ResearchUnitOfWork(database) as unit:
        for factor in factors:
            unit.factors.add_version(factor)
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        _, factor_cursor = unit.factors.list_factor_versions(2, None)
        assert factor_cursor is not None
        with pytest.raises(ValueError, match="cursor"):
            unit.strategies.list_strategy_versions(2, factor_cursor)
        with pytest.raises(ValueError, match="cursor"):
            unit.factors.list_factor_versions(2, "a" * 513)
        oversized_id_cursor = (
            base64.urlsafe_b64encode(
                json.dumps(
                    {
                        "v": 1,
                        "kind": "factor",
                        "created_at": "2026-08-17T12:00:00Z",
                        "id": "x" * 65,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            )
            .decode()
            .rstrip("=")
        )
        with pytest.raises(ValueError, match="cursor"):
            unit.factors.list_factor_versions(2, oversized_id_cursor)
