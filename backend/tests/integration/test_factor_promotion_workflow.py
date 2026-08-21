# ruff: noqa: E402
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# The integration test reuses the application-level production fixtures.  Add
# the backend test package before importing them, so the same file can be run
# from either the repository root or the backend directory.
BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.application.test_live_refresh import _active_state, _install_live_coordinator
from tests.application.test_strategy_promotion import _build_promotion_fixture, _QualifiedRunner
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID


def _qualified_live_container(tmp_path: Path) -> tuple[Container, str]:
    service, database, candidate_id, _clock, result = _build_promotion_fixture(
        tmp_path,
        _QualifiedRunner(),
    )
    assert result.persisted is True
    assert all(gate.state == "passed" for gate in result.gates)
    assert service.strategy_detail(candidate_id).activation_eligible is True
    database.engine.dispose()

    container = Container.for_demo(tmp_path / "runtime")
    _install_live_coordinator(container)
    return container, candidate_id


def test_complete_manual_promotion_and_rollback_preserves_history(tmp_path: Path) -> None:
    container, candidate_id = _qualified_live_container(tmp_path)
    try:
        initial = _active_state(container)
        detail = container.promotion.strategy_detail(candidate_id)
        activation = container.promotion.request_activation(
            candidate_id,
            warnings=detail.required_warnings,
            note="Promote the qualified candidate after the next LIVE publication.",
            idempotency_key="integration-activation-1",
        )

        assert activation.state == "pending"
        assert _active_state(container) == initial

        first_snapshot = container.live_publication.run(years=2)
        promoted = _active_state(container)
        assert promoted[0] == first_snapshot.id
        assert promoted[1] == candidate_id
        assert promoted[3] == initial[3] + 1
        stored_activation = container.promotion.get_activation(activation.id)
        assert stored_activation is not None
        assert stored_activation.state == "activated"
        assert stored_activation.effective_snapshot_id == first_snapshot.id

        container.holding_sync.on_portfolio_ready = None
        portfolio = container.portfolios.import_portfolio(
            "Promotion workflow holdings",
            [{"ticker": "AAPL", "shares": 10, "cost_basis": 100}],
            mode=DataMode.LIVE,
            cash_balance_usd=1_000,
        )
        assert portfolio["invalid_tickers"] == []

        candidate_today = container.today.get()
        assert candidate_today["snapshot_id"] == first_snapshot.id
        assert candidate_today["strategy_version_id"] == candidate_id
        candidate_decision_id = str(candidate_today["decision_id"])
        candidate_history = container.today.historical(candidate_decision_id)
        assert candidate_history is not None
        promoted_with_decision = _active_state(container)

        rollback = container.promotion.request_rollback(
            activation.id,
            note="Restore the prior formal baseline.",
            idempotency_key="integration-rollback-1",
        )
        assert rollback.state == "pending"
        assert _active_state(container) == promoted_with_decision

        container.live_publication.coordinator.bars_provider.shift = 1.0
        second_snapshot = container.live_publication.run(years=2)
        restored = _active_state(container)
        assert second_snapshot.id != first_snapshot.id
        assert restored[0] == second_snapshot.id
        assert restored[1] == BASELINE_ID
        assert restored[3] == promoted[3] + 1
        stored_rollback = container.promotion.get_activation(rollback.id)
        assert stored_rollback is not None
        assert stored_rollback.state == "activated"
        assert stored_rollback.rollback_of_activation_id == activation.id

        restored_today = container.today.get()
        assert restored_today["snapshot_id"] == second_snapshot.id
        assert restored_today["strategy_version_id"] == BASELINE_ID
        assert container.today.historical(candidate_decision_id) == candidate_history
    finally:
        container.close()


def test_failed_rollback_publication_keeps_the_complete_promoted_state(tmp_path: Path) -> None:
    container, candidate_id = _qualified_live_container(tmp_path)
    try:
        detail = container.promotion.strategy_detail(candidate_id)
        activation = container.promotion.request_activation(
            candidate_id,
            warnings=detail.required_warnings,
            note="Promote before the rollback failure test.",
            idempotency_key="integration-activation-failure-boundary",
        )
        container.live_publication.run(years=2)
        before = _active_state(container)
        before_today = container.today.get()
        rollback = container.promotion.request_rollback(
            activation.id,
            note="This rollback publication will fail atomically.",
            idempotency_key="integration-rollback-failure-boundary",
        )
        container.live_publication.coordinator.bars_provider.shift = 2.0
        container.live_publication.fail_at = "today_decision"

        with pytest.raises(RuntimeError, match="today_decision"):
            container.live_publication.run(years=2)

        assert _active_state(container) == before
        assert container.today.get()["decision_id"] == before_today["decision_id"]
        stored_rollback = container.promotion.get_activation(rollback.id)
        assert stored_rollback is not None
        assert stored_rollback.state == "pending"
        assert stored_rollback.effective_snapshot_id is None
        assert stored_rollback.effective_signal_batch_id is None
    finally:
        container.close()
