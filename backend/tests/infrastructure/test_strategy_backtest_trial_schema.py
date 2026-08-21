from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_trials import StrategyDsrEvidence
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    BacktestScenarioPartitionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    ResearchUnitOfWork,
    StrategyBacktestTrialCompletionRecord,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _migration_config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_strategy_trial_and_partition_authority_tables_are_durable(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()

    assert StrategyBacktestTrialORM.__tablename__ == "strategy_backtest_trials"
    assert StrategyBacktestTrialCompletionORM.__tablename__ == (
        "strategy_backtest_trial_completions"
    )
    assert BacktestScenarioPartitionORM.__tablename__ == "backtest_scenario_partitions"
    with database.engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
    assert {
        "strategy_backtest_trials",
        "strategy_backtest_trial_completions",
        "backtest_scenario_partitions",
    } <= tables


def test_0014_upgrade_downgrade_reupgrade_runtime_audit_and_immutability(
    tmp_path: Path,
) -> None:
    path = tmp_path / "migration.sqlite3"
    migration = _migration_config(path)
    command.upgrade(migration, "20260818_0013")
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    tables = set(inspect(engine).get_table_names())
    assert {
        "strategy_backtest_trials",
        "strategy_backtest_trial_completions",
        "backtest_scenario_partitions",
    } <= tables
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO strategy_backtest_trials "
                "(sequence,id,run_id,strategy_version_id,formal_strategy_version_id,"
                "active_strategy_event_id,active_strategy_lock_version,context_snapshot_id,"
                "protocol,semantic_checksum,strategy_content_checksum,"
                "formal_strategy_content_checksum,context_checksum,input_checksum,"
                "evidence_checksum,formal_evidence_checksum,reservation_checksum,created_at) "
                "VALUES (1,'trial-1',NULL,'strategy-price-baseline-v2',"
                "'strategy-price-baseline-v2',(SELECT activation_event_id FROM active_strategy "
                "WHERE mode='live'),1,'context-1','promotion',:a,:b,:c,:d,:e,:f,:g,:h,"
                "CURRENT_TIMESTAMP)"
            ),
            {letter: letter * 64 for letter in "abcdefgh"},
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE strategy_backtest_trials SET context_checksum=:value"),
            {"value": "1" * 64},
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(text("DELETE FROM strategy_backtest_trials"))
    engine.dispose()

    command.downgrade(migration, "20260818_0013")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert not inspect(engine).has_table("strategy_backtest_trials")
    engine.dispose()

    command.upgrade(migration, "head")
    runtime = Database.from_path(path)
    runtime.initialize()
    with runtime.engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "20260821_0016"
        )
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []


def test_0014_rejects_malformed_all_present_schema_without_mutating_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "malformed.sqlite3"
    migration = _migration_config(path)
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE strategy_backtest_trial_completions "
            "RENAME TO malformed_strategy_backtest_trial_completions"
        )
        connection.exec_driver_sql(
            "CREATE TABLE strategy_backtest_trial_completions (trial_id TEXT PRIMARY KEY)"
        )
        connection.exec_driver_sql("UPDATE alembic_version SET version_num='20260818_0013'")
    engine.dispose()

    with pytest.raises(RuntimeError, match="schema"):
        command.upgrade(migration, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert [
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(strategy_backtest_trial_completions)"
            )
        ] == ["trial_id"]
        assert (
            connection.exec_driver_sql(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
                "AND name LIKE 'trg_strategy_backtest_trial_completions_%'"
            ).scalar_one()
            == 2
        )
    engine.dispose()


def test_runtime_initialize_rejects_partial_or_malformed_0014_schema(
    tmp_path: Path,
) -> None:
    malformed_path = tmp_path / "runtime-malformed.sqlite3"
    malformed = Database.from_path(malformed_path)
    malformed.initialize()
    with malformed.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_strategy_backtest_trials_update_immutable")
        connection.exec_driver_sql(
            "CREATE TRIGGER trg_strategy_backtest_trials_update_immutable "
            "BEFORE UPDATE ON strategy_backtest_trials BEGIN SELECT 1; END"
        )
    with pytest.raises(RuntimeError, match="schema"):
        Database.from_path(malformed_path).initialize()

    partial_path = tmp_path / "runtime-partial.sqlite3"
    partial = Database.from_path(partial_path)
    partial.initialize()
    with partial.engine.begin() as connection:
        for trigger in connection.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name='strategy_backtest_trial_completions'"
        ).scalars():
            connection.exec_driver_sql(f"DROP TRIGGER {trigger}")
        connection.exec_driver_sql("DROP TABLE strategy_backtest_trial_completions")
    with pytest.raises(RuntimeError, match="partial"):
        Database.from_path(partial_path).initialize()


def test_runtime_initialize_rejects_semantically_different_0014_index_sql(
    tmp_path: Path,
) -> None:
    path = tmp_path / "runtime-index.sqlite3"
    database = Database.from_path(path)
    database.initialize()
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX ix_strategy_backtest_trials_context_snapshot_id")
        connection.exec_driver_sql(
            "CREATE INDEX ix_strategy_backtest_trials_context_snapshot_id "
            "ON strategy_backtest_trials (context_snapshot_id DESC)"
        )

    with pytest.raises(RuntimeError, match="indexes"):
        Database.from_path(path).initialize()


def _reserve_trial(
    database: Database,
    *,
    context_id: str,
    input_checksum: str,
):  # type: ignore[no-untyped-def]
    with ResearchUnitOfWork(database) as unit:
        assert unit.session is not None
        unit.session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        active = unit.session.get(ActiveStrategyORM, "live")
        assert active is not None
        record = unit.backtests.reserve_strategy_trial(
            run_id=None,
            strategy_version_id=BASELINE_ID,
            formal_strategy_version_id=BASELINE_ID,
            active_strategy_event_id=active.activation_event_id,
            active_strategy_lock_version=active.lock_version,
            context_snapshot_id=context_id,
            strategy_content_checksum="a" * 64,
            formal_strategy_content_checksum="b" * 64,
            context_checksum="c" * 64,
            input_checksum=input_checksum,
            evidence_checksum="e" * 64,
            formal_evidence_checksum="f" * 64,
            created_at=datetime(2026, 8, 19, 12, tzinfo=UTC),
        )
        unit.commit()
        return record


def _trial_database(tmp_path: Path) -> tuple[Database, str]:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    now = datetime(2026, 8, 19, 12, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="trial-run",
                mode="live",
                question="trial ledger",
                max_rounds=3,
                include_trading_reports=False,
                state="succeeded",
                current_node="completed",
                completed_rounds=3,
                runtime_round_offset=3,
                formal_state="completed",
                execution_owner_id=None,
                execution_fence=0,
                context_id=None,
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                formal_factor_version_ids_json=None,
                formal_evaluation_ids_json=None,
                formal_strategy_version_id=BASELINE_ID,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="trial-context",
                run_id="trial-run",
                checksum="c" * 64,
                relative_path="trial/context.json",
                manifest_json={},
                created_at=now,
            )
        )
    return database, "trial-context"


def _completion(trial, *, status: str, reason_code: str | None, offset: int = 0):  # type: ignore[no-untyped-def]
    payload = {
        "authority": "northstar-strategy-backtest-trial-completion-v1",
        "trial_id": trial.id,
        "reservation_checksum": trial.reservation_checksum,
        "status": status,
        "reason_code": reason_code,
        "scenario_results_checksum": "1" * 64,
        "gates_checksum": "2" * 64,
        "strategy_content_checksum": trial.strategy_content_checksum,
        "context_checksum": trial.context_checksum,
        "input_checksum": trial.input_checksum,
        "evidence_checksum": trial.evidence_checksum,
        "formal_evidence_checksum": trial.formal_evidence_checksum,
        "dsr_evidence": {
            "formula": "strategy-dsr-v1",
            "status": "unavailable",
            "trial_count": trial.sequence,
        },
    }
    return StrategyBacktestTrialCompletionRecord(
        trial_id=trial.id,
        status=status,
        reason_code=reason_code,
        scenario_results_checksum="1" * 64,
        gates_checksum="2" * 64,
        strategy_content_checksum=trial.strategy_content_checksum,
        context_checksum=trial.context_checksum,
        input_checksum=trial.input_checksum,
        evidence_checksum=trial.evidence_checksum,
        formal_evidence_checksum=trial.formal_evidence_checksum,
        dsr_evidence=StrategyDsrEvidence.from_json(payload["dsr_evidence"]),
        completion_checksum=canonical_checksum(payload),
        completed_at=datetime(2026, 8, 19, 13, tzinfo=UTC) + timedelta(seconds=offset),
    )


def test_trial_reservation_is_restart_and_concurrency_idempotent(tmp_path: Path) -> None:
    database, context_id = _trial_database(tmp_path)
    database_path = Path(str(database.engine.url.database))

    def reserve(_index: int):  # type: ignore[no-untyped-def]
        restarted = Database.from_path(database_path)
        return _reserve_trial(restarted, context_id=context_id, input_checksum="d" * 64)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(reserve, range(2))

    assert first == second
    assert first.sequence == 1
    with database.session_factory() as session:
        assert session.query(StrategyBacktestTrialORM).count() == 1


def test_failed_unavailable_null_and_abandoned_attempts_all_advance_trial_count(
    tmp_path: Path,
) -> None:
    database, context_id = _trial_database(tmp_path)
    reasons = (
        ("failed", "execution_failed"),
        ("unavailable", "mandatory_scenario_unavailable"),
        ("failed", "mandatory_metric_unavailable"),
        ("abandoned", "abandoned"),
    )
    trials = []
    for index, (status, reason) in enumerate(reasons, start=1):
        trial = _reserve_trial(
            database,
            context_id=context_id,
            input_checksum=f"{index}" * 64,
        )
        completion = _completion(trial, status=status, reason_code=reason)
        with ResearchUnitOfWork(database) as unit:
            unit.backtests.complete_strategy_trial(completion)
            unit.commit()
        trials.append(trial)

    assert [trial.sequence for trial in trials] == [1, 2, 3, 4]
    with database.session_factory() as session:
        assert session.query(StrategyBacktestTrialORM).count() == 4
        assert session.query(StrategyBacktestTrialCompletionORM).count() == 4


def test_trial_completion_is_exactly_bound_and_restart_idempotent(tmp_path: Path) -> None:
    database, context_id = _trial_database(tmp_path)
    trial = _reserve_trial(
        database,
        context_id=context_id,
        input_checksum="d" * 64,
    )
    first = _completion(trial, status="failed", reason_code="execution_failed")
    retried = _completion(
        trial,
        status="failed",
        reason_code="execution_failed",
        offset=10,
    )
    restarted = Database.from_path(Path(str(database.engine.url.database)))
    with ResearchUnitOfWork(restarted) as unit:
        stored = unit.backtests.complete_strategy_trial(first)
        unit.commit()
    with ResearchUnitOfWork(restarted) as unit:
        assert unit.backtests.complete_strategy_trial(retried) == stored
        unit.commit()

    corrupted = StrategyBacktestTrialCompletionRecord(
        trial_id=first.trial_id,
        status=first.status,
        reason_code=first.reason_code,
        scenario_results_checksum="9" * 64,
        gates_checksum=first.gates_checksum,
        strategy_content_checksum=first.strategy_content_checksum,
        context_checksum=first.context_checksum,
        input_checksum=first.input_checksum,
        evidence_checksum=first.evidence_checksum,
        formal_evidence_checksum=first.formal_evidence_checksum,
        dsr_evidence=first.dsr_evidence,
        completion_checksum=first.completion_checksum,
        completed_at=first.completed_at,
    )
    with ResearchUnitOfWork(restarted) as unit, pytest.raises(ValueError, match="checksum"):
        unit.backtests.complete_strategy_trial(corrupted)


def test_trial_completion_rejects_loose_or_forged_dsr_evidence(tmp_path: Path) -> None:
    database, context_id = _trial_database(tmp_path)
    trial = _reserve_trial(database, context_id=context_id, input_checksum="d" * 64)
    base = _completion(trial, status="failed", reason_code="execution_failed")

    forged = base.dsr_evidence.to_json()
    forged["probability"] = 0.99
    with pytest.raises(ValueError, match="DSR"):
        StrategyBacktestTrialCompletionRecord(
            trial_id=base.trial_id,
            status=base.status,
            reason_code=base.reason_code,
            scenario_results_checksum=base.scenario_results_checksum,
            gates_checksum=base.gates_checksum,
            strategy_content_checksum=base.strategy_content_checksum,
            context_checksum=base.context_checksum,
            input_checksum=base.input_checksum,
            evidence_checksum=base.evidence_checksum,
            formal_evidence_checksum=base.formal_evidence_checksum,
            dsr_evidence=StrategyDsrEvidence.from_json(forged),
            completion_checksum=base.completion_checksum,
            completed_at=base.completed_at,
        )
