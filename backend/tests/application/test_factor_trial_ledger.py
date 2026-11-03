from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from us_stock_quant.application.factor_research import AgentTrialLedger
from us_stock_quant.application.strategy_compiler import decode_agent_proposal
from us_stock_quant.domain.research_protocol import FactorRecipe, FactorSource, canonical_factor_id
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    AgentTrialAttemptCompletionORM,
    AgentTrialAttemptORM,
    AgentTrialProposalORM,
    FactorTrialFamilyORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)


def proposal_payload(
    period: int = 20,
    *,
    family: str = "momentum",
    name: str | None = None,
) -> dict[str, object]:
    recipe = FactorRecipe.create(
        name=name or f"Momentum {period}",
        family=family,
        source_dependencies=(FactorSource.PRICE_VOLUME,),
        expression={
            "operator": "return",
            "input": {"operator": "column", "name": "adjusted_close"},
            "period": period,
        },
        observation_policy={"as_of": "session_close", "lag_sessions": 1, "missing": None},
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=None,
    )
    return {
        "factor_recipes": [recipe.to_json()],
        "factor_weights": {canonical_factor_id(recipe): 1.0},
        "target_size": 15,
        "rebalance_rule": "weekly",
        "conclusion": f"Test the {period}-session factor.",
    }


def database_with_context(path: Path) -> Database:
    database = Database.from_path(path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Research every bounded trial.",
                max_rounds=8,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    return database


def test_every_trial_is_reserved_before_proposal_and_next_turn_cannot_bypass_open_attempt(
    tmp_path: Path,
) -> None:
    database = database_with_context(tmp_path / "ledger.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        first = ledger.reserve("quant-run-1", "context-1", 1)
        assert ledger.reserve("quant-run-1", "context-1", 1) == first
        with pytest.raises(ValueError, match="open Agent trial"):
            ledger.reserve("quant-run-1", "context-1", 2)

        proposal = decode_agent_proposal(proposal_payload())
        ledger.record_proposal(first.id, proposal)
        completion = ledger.complete(first.id, verdict="REVERT")
        assert completion.sequence == 1
        assert completion.verdict == "REVERT"
        second = ledger.reserve("quant-run-1", "context-1", 2)
        assert second.sequence == 2

        with database.session_factory() as session:
            assert session.query(AgentTrialAttemptORM).count() == 2
            assert session.query(AgentTrialProposalORM).count() == 1
            assert session.query(AgentTrialAttemptCompletionORM).count() == 1
    finally:
        database.engine.dispose()


def test_batch_reservation_atomically_preregisters_ten_contiguous_trials(
    tmp_path: Path,
) -> None:
    database = database_with_context(tmp_path / "batch-reserve.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        reservations = ledger.reserve_batch("quant-run-1", "context-1", count=10)
        assert tuple(item.sequence for item in reservations) == tuple(range(1, 11))
        assert ledger.reserve_batch("quant-run-1", "context-1", count=10) == reservations
        assert len({item.id for item in reservations}) == 10
        with database.session_factory() as session:
            assert session.query(AgentTrialAttemptORM).count() == 10
        with pytest.raises(ValueError, match="open Agent trial"):
            ledger.reserve("quant-run-1", "context-1", 11)
    finally:
        database.engine.dispose()


def test_batch_reservation_rejects_partial_prior_state_without_adding_rows(
    tmp_path: Path,
) -> None:
    database = database_with_context(tmp_path / "batch-reserve-partial.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        ledger.reserve("quant-run-1", "context-1", 1)
        with pytest.raises(ValueError, match="partial Agent trial batch"):
            ledger.reserve_batch("quant-run-1", "context-1", count=10)
        with database.session_factory() as session:
            assert session.query(AgentTrialAttemptORM).count() == 1
    finally:
        database.engine.dispose()


def test_stale_execution_fence_rejects_late_agent_callback_after_takeover(tmp_path: Path) -> None:
    database = database_with_context(tmp_path / "stale-fence.sqlite3")
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.execution_owner_id = "owner-one"
        run.execution_fence = 1
    stale = AgentTrialLedger(
        database,
        clock=lambda: datetime(2026, 8, 18, tzinfo=UTC),
        execution_owner_id="owner-one",
        execution_fence=1,
    )
    try:
        attempt = stale.reserve("quant-run-1", "context-1", 1)
        with database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None
            run.execution_owner_id = "owner-two"
            run.execution_fence = 2

        with pytest.raises(RuntimeError, match="stale.*fence"):
            stale.record_proposal(attempt.id, proposal_payload())
        with pytest.raises(RuntimeError, match="stale.*fence"):
            stale.fail(attempt.id, code="agent_runtime_failed")
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("verdict", ["KEEP", "REVERT", "CRASH"])
def test_trial_completion_is_exact_idempotent_and_counts_every_runtime_verdict(
    tmp_path: Path, verdict: str
) -> None:
    database = database_with_context(tmp_path / f"{verdict}.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        attempt = ledger.reserve("quant-run-1", "context-1", 1)
        proposal = decode_agent_proposal(proposal_payload())
        assert ledger.record_proposal(attempt.id, proposal).proposal == proposal
        first = ledger.complete(attempt.id, verdict=verdict)
        assert ledger.complete(attempt.id, verdict=verdict) == first
        with pytest.raises(ValueError, match="immutable Agent trial completion"):
            ledger.complete(attempt.id, verdict="CRASH" if verdict != "CRASH" else "KEEP")
        assert len(ledger.completed_trials("context-1")) == 1
    finally:
        database.engine.dispose()


def test_invalid_or_failed_agent_attempt_closes_with_fixed_safe_evidence(tmp_path: Path) -> None:
    database = database_with_context(tmp_path / "failed.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        attempt = ledger.reserve("quant-run-1", "context-1", 1)
        completion = ledger.fail(attempt.id, code="agent_response_invalid")

        assert completion.verdict == "FAILED"
        assert completion.safe_error_code == "agent_response_invalid"
        assert "model" not in str(completion).lower()
        assert ledger.fail(attempt.id, code="agent_response_invalid") == completion
        with pytest.raises(ValueError, match="immutable Agent trial completion"):
            ledger.fail(attempt.id, code="agent_provider_failed")
    finally:
        database.engine.dispose()


def test_trial_completion_batch_rolls_back_earlier_write_on_late_conflict(
    tmp_path: Path,
) -> None:
    database = database_with_context(tmp_path / "batch-conflict.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        first = ledger.reserve("quant-run-1", "context-1", 1)
        ledger.record_proposal(first.id, proposal_payload(20))
        ledger.complete(first.id, verdict="KEEP")
        second = ledger.reserve("quant-run-1", "context-1", 2)
        ledger.record_proposal(second.id, proposal_payload(21))

        with pytest.raises(ValueError, match="immutable Agent trial completion"):
            ledger.complete_batch(
                (
                    (second.id, "REVERT"),
                    (first.id, "REVERT"),
                )
            )

        with pytest.raises(KeyError):
            ledger.completion(second.id)
        assert ledger.completion(first.id).verdict == "KEEP"
        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None
            assert run.runtime_round_offset == 1
    finally:
        database.engine.dispose()


def test_proposal_integrity_race_never_accepts_different_persisted_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = database_with_context(tmp_path / "proposal-race.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        attempt = ledger.reserve("quant-run-1", "context-1", 1)
        ledger.record_proposal(attempt.id, proposal_payload(20))

        class IntegrityRace:
            def __enter__(self):  # type: ignore[no-untyped-def]
                raise IntegrityError("INSERT agent_trial_proposals", {}, RuntimeError("race"))

            def __exit__(self, *_args: object) -> None:
                return None

        monkeypatch.setattr(database.session_factory, "begin", lambda: IntegrityRace())
        with pytest.raises(ValueError, match="immutable Agent trial proposal conflict"):
            ledger.record_proposal(attempt.id, proposal_payload(21))
    finally:
        database.engine.dispose()


def test_all_trial_write_entries_reject_a_cancelled_run_without_new_rows(tmp_path: Path) -> None:
    database = database_with_context(tmp_path / "cancelled-writes.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        attempt = ledger.reserve("quant-run-1", "context-1", 1)
        with database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None
            run.state = "cancelled"

        with pytest.raises(RuntimeError, match="not active"):
            ledger.record_proposal(attempt.id, proposal_payload())
        with pytest.raises(RuntimeError, match="not active"):
            ledger.fail(attempt.id)
        with pytest.raises(RuntimeError, match="not active"):
            ledger.reserve("quant-run-1", "context-1", 2)

        with database.session_factory() as session:
            assert session.query(AgentTrialAttemptORM).count() == 1
            assert session.query(AgentTrialProposalORM).count() == 0
            assert session.query(AgentTrialAttemptCompletionORM).count() == 0
    finally:
        database.engine.dispose()


def test_semantic_family_counts_renames_and_parameter_variants_as_trials(
    tmp_path: Path,
) -> None:
    database = database_with_context(tmp_path / "semantic-families.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        first = ledger.reserve("quant-run-1", "context-1", 1)
        ledger.record_proposal(
            first.id,
            proposal_payload(20, family="Momentum", name="First label"),
        )
        ledger.complete(first.id, verdict="REVERT")
        second = ledger.reserve("quant-run-1", "context-1", 2)
        ledger.record_proposal(
            second.id,
            proposal_payload(21, family=" momentum ", name="Renamed label"),
        )

        assert ledger.family_trial_count("MOMENTUM") == 2
        trials = ledger.family_trials("momentum")
        assert tuple(trial.attempt_id for trial in trials) == (first.id, second.id)
        assert all(trial.family == "momentum" for trial in trials)
    finally:
        database.engine.dispose()


def test_semantic_family_is_written_atomically_with_proposal(tmp_path: Path) -> None:
    database = database_with_context(tmp_path / "family-atomic.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        attempt = ledger.reserve("quant-run-1", "context-1", 1)

        ledger.record_proposal(attempt.id, proposal_payload())

        with database.session_factory() as session:
            assert session.query(AgentTrialProposalORM).count() == 1
            assert session.query(FactorTrialFamilyORM).count() == 1
    finally:
        database.engine.dispose()


def test_semantic_family_read_rejects_tampered_checksum(tmp_path: Path) -> None:
    database = database_with_context(tmp_path / "family-tamper.sqlite3")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        attempt = ledger.reserve("quant-run-1", "context-1", 1)
        ledger.record_proposal(attempt.id, proposal_payload())
        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER trg_factor_trial_families_update_immutable")
            connection.exec_driver_sql(
                "UPDATE factor_trial_families SET semantic_checksum = '" + "f" * 64 + "'"
            )

        with pytest.raises(ValueError, match="factor trial family authority is invalid"):
            ledger.family_trials("momentum")
    finally:
        database.engine.dispose()
