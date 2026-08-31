from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from us_stock_quant.application.personal_accounts import (
    PersonalAccountService,
    _promotion_gates_passed,
)
from us_stock_quant.domain.account_ledger import TransactionType
from us_stock_quant.domain.execution_profile import ShareMode
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    DataSnapshotORM,
    DecisionReadinessAssessmentORM,
    StrategyEvidenceORM,
    StrategyVersionORM,
    TodayDecisionExecutionPlanORM,
    TodayDecisionORM,
)


def _service(path: Path) -> PersonalAccountService:
    database = Database.from_path(path)
    database.initialize()
    return PersonalAccountService(database)


def test_promotion_gate_authority_requires_all_passed_and_exact_checksum() -> None:
    gates = [
        {
            "code": "walk_forward",
            "state": "passed",
            "actual": 0.8,
            "threshold": 0.6,
            "reason": "passed",
        },
        {
            "code": "stress_cost",
            "state": "passed",
            "actual": 0.02,
            "threshold": 0.0,
            "reason": "passed",
        },
    ]
    checksum = hashlib.sha256(
        json.dumps(gates, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    assert _promotion_gates_passed(gates, checksum) is True
    failed = [*gates[:-1], {**gates[-1], "state": "failed"}]
    assert _promotion_gates_passed(failed, checksum) is False
    assert _promotion_gates_passed(gates, "0" * 64) is False
    assert _promotion_gates_passed([], checksum) is False


def test_factor_readiness_requires_every_action_to_have_all_groups() -> None:
    full = {
        "factor_details": {
            "group_scores": {
                "momentum": 1.0,
                "quality": 2.0,
                "value": 3.0,
                "risk": 4.0,
            }
        }
    }
    incomplete = {
        "factor_details": {
            "group_scores": {
                "momentum": 1.0,
                "quality": None,
                "value": 3.0,
                "risk": 4.0,
            }
        }
    }

    assert PersonalAccountService._available_factor_groups({}, [full]) == (
        "momentum",
        "quality",
        "risk",
        "value",
    )
    assert PersonalAccountService._available_factor_groups({}, [full, incomplete]) == (
        "momentum",
        "risk",
        "value",
    )


def test_required_factor_groups_come_from_the_formal_strategy_recipe(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "quant.sqlite3")

    assert service._required_factor_groups("strategy-price-baseline-v2") == (
        "momentum",
        "risk",
    )


@pytest.mark.parametrize(
    ("status", "expected_passed"),
    [("research_only", False), ("paper_ready", True)],
)
def test_baseline_backtest_authority_distinguishes_present_from_qualified(
    tmp_path: Path,
    status: str,
    expected_passed: bool,
) -> None:
    service = _service(tmp_path / "quant.sqlite3")
    now = datetime(2026, 8, 26, tzinfo=UTC)
    with service.database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id="live-snapshot-baseline-evidence",
                mode="live",
                state="fresh",
                latest_session=date(2026, 8, 26),
                manifest_json={},
                checksum="1" * 64,
                active=True,
                created_at=now,
            )
        )
        session.flush()
        session.add(
            BacktestORM(
                id="backtest-baseline-evidence",
                snapshot_id="live-snapshot-baseline-evidence",
                mode="live",
                strategy="price-baseline-v2",
                strategy_version_id="strategy-price-baseline-v2",
                parameters_json={},
                metrics_json={},
                checksum="2" * 64,
                created_at=now,
            )
        )
        session.flush()
        session.add(
            StrategyEvidenceORM(
                backtest_id="backtest-baseline-evidence",
                mode="live",
                strategy="price-baseline-v2",
                status=status,
                evidence_json={"snapshot_id": "live-snapshot-baseline-evidence"},
                checksum="3" * 64,
                created_at=now,
            )
        )

    assert service._formal_backtest_authority(
        "strategy-price-baseline-v2", "live-snapshot-baseline-evidence"
    ) == ("backtest-baseline-evidence", expected_passed)


def test_performance_uses_latest_revision_per_session_and_ignores_future_flows(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "quant.sqlite3")
    account = service.create_account("Performance")
    account_id = str(account["id"])
    service.append_transaction(
        account_id,
        transaction_type=TransactionType.OPENING_CASH,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        amount=Decimal("1000"),
        idempotency_key="opening",
    )
    service.repository.save_daily_snapshot(
        account_id,
        date(2026, 1, 1),
        {
            "total_value": "1000",
            "valuation_state": "complete",
            "benchmark_price": "500",
        },
    )
    service.repository.save_daily_snapshot(
        account_id,
        date(2026, 1, 1),
        {
            "total_value": "1010",
            "valuation_state": "complete",
            "benchmark_price": "505",
        },
    )
    service.append_transaction(
        account_id,
        transaction_type=TransactionType.DEPOSIT,
        occurred_at=datetime(2026, 1, 2, 12, tzinfo=UTC),
        amount=Decimal("100"),
        idempotency_key="deposit",
    )
    service.repository.save_daily_snapshot(
        account_id,
        date(2026, 1, 2),
        {
            "total_value": "1120",
            "valuation_state": "complete",
            "benchmark_price": "510",
        },
    )
    service.append_transaction(
        account_id,
        transaction_type=TransactionType.DEPOSIT,
        occurred_at=datetime(2026, 1, 3, tzinfo=UTC),
        amount=Decimal("999"),
        idempotency_key="future-deposit",
    )

    result = service.performance(account_id)

    assert result["snapshot_count"] == 2
    assert result["time_weighted_return"] == pytest.approx(10 / 1010)
    assert result["benchmark_return"] == pytest.approx(510 / 505 - 1)
    assert result["money_weighted_return"] is not None


def test_performance_reports_zero_beginning_value_as_insufficient_history(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "quant.sqlite3")
    account = service.create_account("Funded later")
    account_id = str(account["id"])
    service.repository.save_daily_snapshot(
        account_id,
        date(2026, 1, 1),
        {"total_value": "0", "valuation_state": "complete"},
    )
    service.append_transaction(
        account_id,
        transaction_type=TransactionType.DEPOSIT,
        occurred_at=datetime(2026, 1, 2, tzinfo=UTC),
        amount=Decimal("1000"),
        idempotency_key="first-funding",
    )
    service.repository.save_daily_snapshot(
        account_id,
        date(2026, 1, 2),
        {"total_value": "1000", "valuation_state": "complete"},
    )

    result = service.performance(account_id)

    assert result["state"] == "insufficient_history"
    assert result["time_weighted_return"] is None
    assert result["limitations"] == [
        "non_positive_beginning_value",
        "money_weighted_return_unavailable",
    ]


def test_opening_position_is_an_external_flow_between_valuations() -> None:
    transactions = (
        {
            "occurred_at": datetime(2026, 1, 2, tzinfo=UTC),
            "type": "opening_position",
            "amount": None,
            "quantity": "2",
            "price": "100",
        },
    )

    assert PersonalAccountService._external_flow_between(
        transactions, date(2026, 1, 1), date(2026, 1, 2)
    ) == Decimal("200")


def test_actual_trade_can_bind_to_immutable_execution_plan_and_reconcile(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "quant.sqlite3")
    account = service.create_account("Reconciled")
    account_id = str(account["id"])
    service.append_transaction(
        account_id,
        transaction_type=TransactionType.OPENING_CASH,
        occurred_at=datetime(2026, 8, 25, tzinfo=UTC),
        amount=Decimal("1000"),
        idempotency_key="opening",
    )
    snapshot = service.repository.save_daily_snapshot(
        account_id,
        date(2026, 8, 25),
        {"total_value": "1000", "valuation_state": "complete"},
    )
    profile = service.save_execution_profile(
        account_id,
        {
            "share_mode": ShareMode.WHOLE.value,
            "quantity_increment": "1",
            "minimum_order_notional": "5",
            "cash_buffer_ratio": "0.05",
            "rebalance_band_ratio": "0.01",
            "fee_fixed": "0",
            "fee_rate": "0",
            "allow_unsettled_sale_proceeds": False,
        },
    )
    now = datetime(2026, 8, 25, 21, tzinfo=UTC)
    # This focused binding test creates the minimum immutable authority graph;
    # live Today consistency itself is covered by the dedicated migration tests.
    with service.database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_today_decisions_insert_consistency")
    with service.database.session_factory.begin() as session:
        session.add_all(
            [
                DataSnapshotORM(
                    id="live-snapshot-reconcile",
                    mode="live",
                    state="fresh",
                    latest_session=date(2026, 8, 25),
                    manifest_json={},
                    checksum="a" * 64,
                    active=True,
                    created_at=now,
                ),
                StrategyVersionORM(
                    id="strategy-reconcile",
                    parent_version_id=None,
                    target_size=10,
                    rebalance_rule="weekly",
                    hard_risk_policy_id="northstar-hard-risk-v1",
                    created_by_run_id=None,
                    content_checksum="b" * 64,
                    created_at=now,
                ),
            ]
        )
        session.flush()
        session.add(
            TodayDecisionORM(
                id="today-reconcile",
                snapshot_id="live-snapshot-reconcile",
                strategy_version_id="strategy-reconcile",
                mode="live",
                session=date(2026, 8, 25),
                decision_json={},
                checksum="c" * 64,
                created_at=now,
                schema_version=1,
                portfolio_id=None,
                portfolio_checksum=None,
                capital_evidence_checksum=None,
            )
        )
        session.add(
            DecisionReadinessAssessmentORM(
                id="readiness-reconcile",
                checksum="d" * 64,
                policy_version="decision-readiness-v1",
                state="manual_actionable",
                capital_state="immature",
                reason_codes_json=[],
                missing_factor_groups_json=[],
                authority_json={},
                created_at=now,
            )
        )
        session.flush()
        session.add(
            TodayDecisionExecutionPlanORM(
                id="execution-plan-reconcile",
                decision_id="today-reconcile",
                readiness_assessment_id="readiness-reconcile",
                account_id=account_id,
                account_snapshot_id=str(snapshot["id"]),
                execution_profile_id=str(profile["id"]),
                price_snapshot_id="live-snapshot-reconcile",
                recommendations_json=[
                    {
                        "ticker": "AAPL",
                        "executable_side": "buy",
                        "executable_shares": 2.0,
                        "executable_notional": 200.0,
                    }
                ],
                checksum="e" * 64,
                created_at=now,
            )
        )

    transaction = service.append_transaction(
        account_id,
        transaction_type=TransactionType.BUY,
        occurred_at=datetime(2026, 8, 26, 14, tzinfo=UTC),
        ticker="AAPL",
        quantity=Decimal("1"),
        price=Decimal("101"),
        idempotency_key="actual-aapl",
        execution_plan_id="execution-plan-reconcile",
    )
    result = service.reconciliation(account_id)

    assert transaction["metadata"]["execution_binding"]["execution_plan_id"] == (
        "execution-plan-reconcile"
    )
    assert result["bound_trade_count"] == 1
    assert result["unbound_trade_count"] == 0
    assert result["items"][0]["recommended_quantity"] == "2.0"
    assert result["items"][0]["actual_quantity"] == "1"
    assert result["items"][0]["quantity_variance"] == "-1.0"
    assert result["items"][0]["actual_notional"] == "101"
