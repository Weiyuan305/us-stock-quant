from __future__ import annotations

import hashlib
import inspect as python_inspect
import json
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.domain import factors as factor_module
from us_stock_quant.domain import statistics as statistics_module
from us_stock_quant.infrastructure import factor_research_runtime_schema_v0013 as schema_v0013
from us_stock_quant.infrastructure import factor_research_schema_v0011 as schema_v0011
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import Base

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260814_0010"
HEAD_REVISION = "20260826_0021"

NEW_TABLES = {
    "factor_versions",
    "factor_evaluations",
    "strategy_versions",
    "strategy_version_factors",
    "backtest_scenarios",
    "backtest_rejections",
    "strategy_version_events",
    "strategy_activations",
    "active_strategy",
    "today_decisions",
}

EXPECTED_FOREIGN_KEYS = {
    "factor_versions": {
        (("parent_factor_version_id",), "factor_versions", ("id",), "RESTRICT"),
        (("created_by_run_id",), "quant_research_runs", ("id",), "RESTRICT"),
    },
    "factor_evaluations": {
        (("factor_version_id",), "factor_versions", ("id",), "RESTRICT"),
        (("context_snapshot_id",), "research_context_snapshots", ("id",), "RESTRICT"),
    },
    "strategy_versions": {
        (("parent_version_id",), "strategy_versions", ("id",), "RESTRICT"),
        (("created_by_run_id",), "quant_research_runs", ("id",), "RESTRICT"),
    },
    "strategy_version_factors": {
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
        (("factor_version_id",), "factor_versions", ("id",), "RESTRICT"),
    },
    "backtest_scenarios": {
        (("backtest_id",), "backtests", ("id",), "RESTRICT"),
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
    },
    "backtest_rejections": {
        (("scenario_id",), "backtest_scenarios", ("id",), "RESTRICT"),
    },
    "strategy_version_events": {
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
    },
    "strategy_activations": {
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
        (("replaced_strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
        (("request_event_id",), "strategy_version_events", ("id",), "RESTRICT"),
        (("effective_snapshot_id",), "data_snapshots", ("id",), "RESTRICT"),
        (("effective_signal_batch_id",), "signal_batches", ("id",), "RESTRICT"),
        (("rollback_of_activation_id",), "strategy_activations", ("id",), "RESTRICT"),
    },
    "active_strategy": {
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
        (("activation_event_id",), "strategy_version_events", ("id",), "RESTRICT"),
    },
    "today_decisions": {
        (("snapshot_id",), "data_snapshots", ("id",), "RESTRICT"),
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
        (("portfolio_id",), "portfolios", ("id",), "RESTRICT"),
    },
    "backtests": {
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
    },
    "screenings": {
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
    },
    "signal_batches": {
        (("strategy_version_id",), "strategy_versions", ("id",), "RESTRICT"),
    },
}

EXPECTED_UNIQUES = {
    "factor_evaluations": {"uq_factor_evaluation_checksum"},
    "strategy_versions": {"uq_strategy_version_content_checksum"},
    "strategy_version_factors": {"uq_strategy_version_factor"},
    "backtest_scenarios": {"uq_backtest_scenario_checksum"},
    "strategy_version_events": {"uq_strategy_version_event_idempotency"},
    "strategy_activations": {"uq_strategy_activation_idempotency"},
    "today_decisions": {"uq_today_decision_checksum"},
}

EXPECTED_CHECKS = {
    "factor_versions": {"ck_factor_version_direction", "ck_factor_version_horizon"},
    "factor_evaluations": {"ck_factor_evaluation_verdict"},
    "strategy_versions": {
        "ck_strategy_version_target_size",
        "ck_strategy_version_rebalance_rule",
        "ck_strategy_version_hard_risk",
    },
    "strategy_version_factors": {
        "ck_strategy_factor_weight",
        "ck_strategy_factor_direction",
    },
    "backtest_scenarios": {
        "ck_backtest_scenario_protocol",
        "ck_backtest_scenario_sessions",
        "ck_backtest_scenario_delay",
    },
    "backtest_rejections": {
        "ck_backtest_rejection_action",
        "ck_backtest_rejection_requested_shares",
        "ck_backtest_rejection_sessions",
    },
    "strategy_version_events": {
        "ck_strategy_version_event_live",
        "ck_strategy_version_event_type",
    },
    "strategy_activations": {
        "ck_strategy_activation_live",
        "ck_strategy_activation_outcome",
        "ck_strategy_activation_state",
    },
    "active_strategy": {"ck_active_strategy_live", "ck_active_strategy_lock_version"},
    "today_decisions": {"ck_today_decision_live", "ck_today_decision_version_identity"},
}

EXPECTED_INDEXES = {
    "factor_versions": {
        "ix_factor_versions_family",
        "ix_factor_versions_created_at",
    },
    "factor_evaluations": {
        "ix_factor_evaluations_factor_version_id",
        "ix_factor_evaluations_context_snapshot_id",
        "ix_factor_evaluations_verdict",
        "ix_factor_evaluations_created_at",
    },
    "strategy_versions": {"ix_strategy_versions_created_at"},
    "strategy_version_factors": {
        "ix_strategy_version_factors_strategy_version_id",
        "ix_strategy_version_factors_factor_version_id",
    },
    "backtest_scenarios": {
        "ix_backtest_scenarios_backtest_id",
        "ix_backtest_scenarios_strategy_version_id",
        "ix_backtest_scenarios_created_at",
        "uq_backtest_scenarios_promotion_identity",
    },
    "backtest_rejections": {"ix_backtest_rejections_scenario_id"},
    "strategy_version_events": {
        "ix_strategy_version_events_strategy_version_id",
        "ix_strategy_version_events_event_type",
        "ix_strategy_version_events_created_at",
    },
    "strategy_activations": {
        "ix_strategy_activations_strategy_version_id",
        "ix_strategy_activations_state",
        "ix_strategy_activations_created_at",
        "uq_strategy_activation_pending_mode",
    },
    "active_strategy": set(),
    "today_decisions": {
        "ix_today_decisions_snapshot_id",
        "ix_today_decisions_strategy_version_id",
        "ix_today_decisions_created_at",
        "ix_today_decisions_portfolio_id",
        "uq_today_decision_v1_identity",
        "uq_today_decision_v2_identity",
    },
    "backtests": {"ix_backtests_strategy_version_id"},
    "screenings": {"ix_screenings_strategy_version_id"},
    "signal_batches": {"ix_signal_batches_strategy_version_id"},
}

APPEND_ONLY_TABLES = (
    "factor_versions",
    "factor_evaluations",
    "strategy_versions",
    "strategy_version_factors",
    "backtest_scenarios",
    "backtest_rejections",
    "strategy_version_events",
    "today_decisions",
)

MOMENTUM_FACTOR_ID = "f237d05248db7807452b711da717feafcdf7271a81b3716510f26719d08ab02e"
RISK_FACTOR_ID = "97b462d2271ee42d87f39eb829e49de0a81ec7b41fe9caa99f0048a49b23ba43"
BASELINE_STRATEGY_CHECKSUM = "e3275ab5421673d4c2b5f938ae79434d0a33e4b3fab6a50dcd77621c6fac2f4f"
PRICE_STRATEGY_CODE_CHECKSUM = "b76a00a57159d12799dbb55abb0766558965745b4a74b50d7f0e082d488be759"
OBSERVATION_POLICY = {"as_of": "session_close", "lag_sessions": 1, "missing": None}
MOMENTUM_RECIPE = {
    "name": "Price momentum",
    "family": "momentum",
    "source_dependencies": ["price_volume"],
    "expression": {
        "operator": "weighted_sum",
        "terms": [
            {"weight": 0.6, "input": {"operator": "column", "name": "momentum_12_1"}},
            {"weight": 0.4, "input": {"operator": "column", "name": "momentum_6_1"}},
        ],
    },
    "observation_policy": OBSERVATION_POLICY,
    "expected_direction": 1,
    "primary_horizon": 20,
    "parent_factor_version_id": None,
}
RISK_RECIPE = {
    "name": "Price risk",
    "family": "risk",
    "source_dependencies": ["price_volume", "market"],
    "expression": {
        "operator": "weighted_sum",
        "terms": [
            {
                "weight": 0.4,
                "input": {"operator": "column", "name": "volatility_63d_score"},
            },
            {
                "weight": 0.35,
                "input": {"operator": "column", "name": "max_drawdown_252d_score"},
            },
            {
                "weight": 0.25,
                "input": {"operator": "column", "name": "beta_252d_score"},
            },
        ],
    },
    "observation_policy": OBSERVATION_POLICY,
    "expected_direction": 1,
    "primary_horizon": 20,
    "parent_factor_version_id": None,
}


def _independent_checksum(payload: object) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def _engine(path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    return engine


def _upgrade(path: Path, revision: str = "head") -> Engine:
    command.upgrade(_config(path), revision)
    if revision == PREVIOUS_REVISION:
        plain_engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
        with plain_engine.begin() as connection:
            operations = Operations(MigrationContext.configure(connection))
            for table in ("backtests", "screenings", "signal_batches"):
                columns = {column["name"] for column in inspect(connection).get_columns(table)}
                if "strategy_version_id" in columns:
                    indexes = {index["name"] for index in inspect(connection).get_indexes(table)}
                    version_index = f"ix_{table}_strategy_version_id"
                    if version_index in indexes:
                        operations.drop_index(version_index, table_name=table)
                    with operations.batch_alter_table(table, recreate="always") as batch:
                        batch.drop_column("strategy_version_id")
            for table in (
                "today_decisions",
                "active_strategy",
                "strategy_activations",
                "strategy_version_events",
                "backtest_rejections",
                "backtest_scenarios",
                "strategy_version_factors",
                "factor_evaluations",
                "strategy_versions",
                "factor_versions",
            ):
                connection.exec_driver_sql(f'DROP TABLE IF EXISTS "{table}"')
        plain_engine.dispose()
    return _engine(path)


def _foreign_key_signature(engine: Engine, table: str) -> set[tuple[object, ...]]:
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(f'PRAGMA foreign_key_list("{table}")').all()
    return {((row[3],), row[2], (row[4],), row[6]) for row in rows}


def _schema_and_rows(
    connection: Connection, table: str
) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    schema = (
        connection.execute(
            text(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE name = :table OR tbl_name = :table ORDER BY type, name"
            ),
            {"table": table},
        )
        .tuples()
        .all()
    )
    rows = connection.exec_driver_sql(f'SELECT * FROM "{table}" ORDER BY rowid').tuples().all()
    return [tuple(row) for row in schema], [tuple(row) for row in rows]


def _seed_legacy_rows(connection: Connection) -> None:
    connection.exec_driver_sql(
        "INSERT INTO data_snapshots "
        "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) "
        "VALUES ('snapshot','live','fresh','2026-08-17','{}','snapshot',1,'2026-08-17')"
    )
    connection.exec_driver_sql(
        "INSERT INTO backtests "
        "(id,snapshot_id,mode,strategy,parameters_json,metrics_json,checksum,created_at) "
        "VALUES ('legacy-backtest','snapshot','live','price-baseline-v2','{}','{}',"
        "'legacy-backtest','2026-08-17')"
    )
    connection.exec_driver_sql(
        "INSERT INTO screenings "
        "(id,snapshot_id,mode,session,strategy,payload_json,idempotency_key,created_at) "
        "VALUES ('legacy-screening','snapshot','live','2026-08-17','price-baseline-v2','{}',"
        "'legacy-screening','2026-08-17')"
    )
    connection.exec_driver_sql(
        "INSERT INTO signal_batches "
        "(id,batch_key,strategy,session,snapshot_id,mode,parameters_checksum,created_at) "
        "VALUES ('legacy-batch','legacy-batch','price-baseline-v2','2026-08-17','snapshot',"
        "'live','legacy','2026-08-17')"
    )


def _seed_candidate_strategy(connection: Connection, suffix: str) -> None:
    connection.execute(
        text(
            "INSERT INTO strategy_versions "
            "(id,parent_version_id,target_size,rebalance_rule,hard_risk_policy_id,"
            "created_by_run_id,content_checksum,created_at) "
            "VALUES (:id,NULL,20,'monthly','northstar-hard-risk-v1',NULL,:checksum,'2026-08-17')"
        ),
        {"id": f"strategy-{suffix}", "checksum": suffix * 64},
    )


def _seed_strategy_event(
    connection: Connection,
    *,
    event_id: str,
    strategy_id: str,
    event_type: str,
    payload_json: str = "{}",
    created_at: str = "2026-08-17 03:00:00",
) -> None:
    connection.execute(
        text(
            "INSERT INTO strategy_version_events "
            "(id,strategy_version_id,mode,event_type,actor_type,actor_id,payload_json,"
            "idempotency_key,created_at) VALUES "
            "(:id,:strategy,'live',:event_type,'user','reviewer',:payload,:id,:created_at)"
        ),
        {
            "id": event_id,
            "strategy": strategy_id,
            "event_type": event_type,
            "payload": payload_json,
            "created_at": created_at,
        },
    )


def _seed_pending_activation(connection: Connection, suffix: str) -> None:
    _seed_strategy_event(
        connection,
        event_id=f"request-{suffix}",
        strategy_id=f"strategy-{suffix}",
        event_type="activation_requested",
    )
    _insert_pending_activation(
        connection,
        activation_id=f"pending-{suffix}",
        strategy_id=f"strategy-{suffix}",
        replaced_strategy_id="strategy-price-baseline-v2",
        request_event_id=f"request-{suffix}",
        evidence_checksum=suffix * 64,
    )


def _insert_pending_activation(
    connection: Connection,
    *,
    activation_id: str,
    strategy_id: str,
    replaced_strategy_id: str,
    request_event_id: str,
    evidence_checksum: str,
    rollback_of_activation_id: str | None = None,
) -> None:
    connection.execute(
        text(
            "INSERT INTO strategy_activations "
            "(id,mode,strategy_version_id,replaced_strategy_version_id,request_event_id,"
            "approved_by,approved_at,evidence_checksum,effective_snapshot_id,"
            "effective_signal_batch_id,rollback_of_activation_id,state,warnings_json,note,"
            "idempotency_key,safe_error_json,created_at,activated_at) VALUES "
            "(:id,'live',:strategy,:replaced,:request,'reviewer',"
            "'2026-08-17',:evidence,NULL,NULL,:rollback_of,'pending','[]','approve',:id,NULL,"
            "'2026-08-17',NULL)"
        ),
        {
            "id": activation_id,
            "strategy": strategy_id,
            "replaced": replaced_strategy_id,
            "request": request_event_id,
            "evidence": evidence_checksum,
            "rollback_of": rollback_of_activation_id,
        },
    )


def _seed_live_activation_graph(
    connection: Connection,
    suffix: str,
    *,
    strategy_id: str | None = None,
) -> None:
    connection.execute(
        text(
            "INSERT INTO data_snapshots "
            "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
            "(:snapshot,'live','fresh','2026-08-17','{}',:snapshot,0,'2026-08-17')"
        ),
        {"snapshot": f"snapshot-{suffix}"},
    )
    connection.execute(
        text(
            "INSERT INTO signal_batches "
            "(id,batch_key,strategy,strategy_version_id,session,snapshot_id,mode,"
            "parameters_checksum,created_at) VALUES "
            "(:batch,:batch,'price-baseline-v2',:strategy,'2026-08-17',:snapshot,'live',"
            ":batch,'2026-08-17')"
        ),
        {
            "batch": f"batch-{suffix}",
            "strategy": strategy_id or f"strategy-{suffix}",
            "snapshot": f"snapshot-{suffix}",
        },
    )


def _precreate_current_0011_schema(path: Path) -> Engine:
    engine = _upgrade(path, PREVIOUS_REVISION)
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        for table in ("backtests", "screenings", "signal_batches"):
            connection.exec_driver_sql(
                f'ALTER TABLE "{table}" ADD COLUMN strategy_version_id VARCHAR(64) '
                "REFERENCES strategy_versions (id) ON DELETE RESTRICT"
            )
            connection.exec_driver_sql(
                f'CREATE INDEX ix_{table}_strategy_version_id ON "{table}" (strategy_version_id)'
            )
    return engine


def _seed_append_only_graph(connection: Connection) -> None:
    factor_id = connection.exec_driver_sql(
        "SELECT id FROM factor_versions ORDER BY id LIMIT 1"
    ).scalar_one()
    connection.exec_driver_sql(
        "INSERT INTO quant_research_runs "
        "(id,mode,question,max_rounds,include_trading_reports,state,current_node,completed_rounds,"
        "runtime_round_offset,formal_state,"
        "execution_owner_id,execution_fence,context_id,campaign_id,stop_reason,error_json,"
        "report_json,created_at,updated_at) VALUES "
        "('immutable-run','live','test',3,0,'running','formalizing',3,3,'formalizing',NULL,0,"
        "'immutable-context',NULL,NULL,"
        "NULL,NULL,'2026-08-17','2026-08-17')"
    )
    connection.exec_driver_sql(
        "INSERT INTO research_context_snapshots "
        "(id,run_id,checksum,relative_path,manifest_json,created_at) VALUES "
        "('immutable-context','immutable-run','context','context.json','{}','2026-08-17')"
    )
    connection.execute(
        text(
            "INSERT INTO factor_evaluations "
            "(id,factor_version_id,context_snapshot_id,data_manifest_checksum,judge_policy_version,"
            "metrics_json,gates_json,artifacts_manifest_json,verdict,checksum,created_at) VALUES "
            "('immutable-evaluation',:factor_id,'immutable-context',:manifest,"
            "'factor-promotion-v1','{}','[]','{}','qualified',:checksum,'2026-08-17')"
        ),
        {"factor_id": factor_id, "manifest": "m" * 64, "checksum": "e" * 64},
    )
    connection.exec_driver_sql(
        "INSERT INTO data_snapshots "
        "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
        "('immutable-snapshot','live','fresh','2026-08-17','{}','immutable-snapshot',0,"
        "'2026-08-17')"
    )
    connection.exec_driver_sql(
        "INSERT INTO backtests "
        "(id,snapshot_id,mode,strategy,parameters_json,metrics_json,checksum,created_at,"
        "strategy_version_id) VALUES "
        "('immutable-backtest','immutable-snapshot','live','price-baseline-v2','{}','{}',"
        "'immutable-backtest','2026-08-17','strategy-price-baseline-v2')"
    )
    connection.exec_driver_sql(
        "INSERT INTO backtest_scenarios "
        "(id,backtest_id,strategy_version_id,protocol,scenario,execution_protocol_json,"
        "start_session,end_session,folds_json,costs_json,delay_sessions,capacity_json,"
        "metrics_json,checksum,created_at) VALUES "
        "('immutable-scenario','immutable-backtest','strategy-price-baseline-v2','promotion',"
        "'base_open','{}','2026-01-01','2026-08-17','[]','{}',0,'{}','{}',"
        "'immutable-scenario','2026-08-17')"
    )
    connection.exec_driver_sql(
        "INSERT INTO backtest_rejections "
        "(id,scenario_id,signal_session,execution_session,ticker,action,requested_shares,"
        "reason_code,details_json,created_at) VALUES "
        "('immutable-rejection','immutable-scenario','2026-08-14','2026-08-17','AAPL','buy',1,"
        "'adv_participation_exceeded','{}','2026-08-17')"
    )
    connection.exec_driver_sql(
        "INSERT INTO today_decisions "
        "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
        "VALUES "
        "('immutable-today','immutable-snapshot','strategy-price-baseline-v2','live','2026-08-17',"
        "'{}','immutable-today','2026-08-17')"
    )


def test_upgrade_builds_every_table_constraint_and_nullable_legacy_link(tmp_path: Path) -> None:
    path = tmp_path / "schema.sqlite3"
    engine = _upgrade(path, PREVIOUS_REVISION)
    with engine.begin() as connection:
        _seed_legacy_rows(connection)
    engine.dispose()

    command.upgrade(_config(path), "head")
    engine = _engine(path)
    inspector = inspect(engine)

    assert set(inspector.get_table_names()) >= NEW_TABLES
    for table, expected in EXPECTED_FOREIGN_KEYS.items():
        actual = _foreign_key_signature(engine, table)
        if table in {"backtests", "screenings", "signal_batches"}:
            assert expected <= actual
        else:
            assert actual == expected
    for table, expected in EXPECTED_UNIQUES.items():
        assert {item["name"] for item in inspector.get_unique_constraints(table)} == expected
    for table, expected in EXPECTED_CHECKS.items():
        assert {item["name"] for item in inspector.get_check_constraints(table)} == expected
    for table, expected in EXPECTED_INDEXES.items():
        actual = {item["name"] for item in inspector.get_indexes(table)}
        if table in {"backtests", "screenings", "signal_batches"}:
            assert expected <= actual
        else:
            assert actual == expected

    for table in ("backtests", "screenings", "signal_batches"):
        column = next(
            item for item in inspector.get_columns(table) if item["name"] == "strategy_version_id"
        )
        assert column["nullable"] is True
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert (
            connection.exec_driver_sql(
                "SELECT strategy_version_id FROM backtests WHERE id='legacy-backtest'"
            ).scalar_one()
            is None
        )
        assert (
            connection.exec_driver_sql(
                "SELECT strategy_version_id FROM screenings WHERE id='legacy-screening'"
            ).scalar_one()
            is None
        )
        assert (
            connection.exec_driver_sql(
                "SELECT strategy_version_id FROM signal_batches WHERE id='legacy-batch'"
            ).scalar_one()
            is None
        )
        assert connection.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar_one() == (HEAD_REVISION)
    engine.dispose()


def test_0013_upgrades_true_0012_runtime_schema_and_installs_immutable_authority(
    tmp_path: Path,
) -> None:
    path = tmp_path / "runtime-authority.sqlite3"
    command.upgrade(_config(path), "20260818_0012")
    engine = _engine(path)
    runtime_tables = (
        "factor_judge_attempt_failures",
        "autoquant_workspace_publications",
        "autoquant_continuation_sessions",
        "autoquant_continuations",
        "factor_candidate_lock_completions",
        "factor_candidate_locks",
        "factor_development_evaluations",
        "agent_trial_attempt_completions",
        "agent_trial_proposals",
        "agent_trial_attempts",
    )
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        for table in runtime_tables:
            connection.exec_driver_sql(f'DROP TABLE "{table}"')
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table("quant_research_runs", recreate="always") as batch:
            batch.drop_constraint("ck_quant_research_run_execution_fence", type_="check")
            batch.drop_constraint("ck_quant_research_run_formal_state", type_="check")
            batch.drop_constraint("ck_quant_research_run_runtime_offset", type_="check")
            batch.drop_constraint("ck_quant_research_run_state", type_="check")
            batch.drop_column("formal_strategy_version_id")
            batch.drop_column("formal_evaluation_ids_json")
            batch.drop_column("formal_factor_version_ids_json")
            batch.drop_column("formal_state")
            batch.drop_column("runtime_round_offset")
            batch.drop_column("execution_fence")
            batch.drop_column("execution_owner_id")
            batch.create_check_constraint(
                "ck_quant_research_run_state",
                "state IN ('queued', 'running', 'awaiting_approval', 'paused', "
                "'stopped_early', 'succeeded', 'rejected', 'cancelled', 'failed')",
            )
        with operations.batch_alter_table("runs", recreate="always") as batch:
            batch.drop_column("completed_at")
        legacy_report = json.dumps(
            {
                "conclusion": "Legacy bounded conclusion.",
                "shadow_strategy_id": "shadow-legacy",
            }
        )
        connection.execute(
            text(
                "INSERT INTO quant_research_runs "
                "(id,mode,question,max_rounds,include_trading_reports,state,current_node,"
                "completed_rounds,context_id,campaign_id,stop_reason,error_json,report_json,"
                "created_at,updated_at) VALUES "
                "(:id,'live','Legacy report',3,0,'stopped_early','complete',1,NULL,NULL,"
                "'legacy stop',NULL,:report,:created_at,:updated_at)"
            ),
            {
                "id": "legacy-quant-report",
                "report": legacy_report,
                "created_at": "2026-08-17 00:00:00.000000",
                "updated_at": "2026-08-17 00:00:00.000000",
            },
        )
        connection.execute(
            text(
                "INSERT INTO quant_research_timeline "
                "(id,run_id,sequence,node,state,title,detail,evidence_json,occurred_at) VALUES "
                "('legacy-timeline','legacy-quant-report',1,'agent','completed',"
                "'Legacy evidence','Must survive the parent-table rebuild',:evidence,:occurred_at)"
            ),
            {
                "evidence": json.dumps({"source": "persisted-0010"}),
                "occurred_at": "2026-08-17 00:00:00.000000",
            },
        )
    engine.dispose()

    command.upgrade(_config(path), HEAD_REVISION)
    engine = _engine(path)
    inspector = inspect(engine)
    assert set(runtime_tables) <= set(inspector.get_table_names())
    assert {
        "formal_factor_version_ids_json",
        "formal_evaluation_ids_json",
        "formal_strategy_version_id",
        "runtime_round_offset",
        "formal_state",
        "execution_owner_id",
        "execution_fence",
    } <= {item["name"] for item in inspector.get_columns("quant_research_runs")}
    assert "completed_at" in {item["name"] for item in inspector.get_columns("runs")}
    with engine.connect() as connection:
        triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
        persisted_report = connection.exec_driver_sql(
            "SELECT report_json FROM quant_research_runs WHERE id='legacy-quant-report'"
        ).scalar_one()
        assert persisted_report == legacy_report
        assert json.loads(
            connection.exec_driver_sql(
                "SELECT report_json FROM quant_research_runs WHERE id='legacy-quant-report'"
            ).scalar_one()
        ) == {
            "conclusion": "Legacy bounded conclusion.",
            "shadow_strategy_id": "shadow-legacy",
        }
        assert connection.exec_driver_sql(
            "SELECT run_id,sequence,node,state,title,detail,evidence_json "
            "FROM quant_research_timeline WHERE id='legacy-timeline'"
        ).one() == (
            "legacy-quant-report",
            1,
            "agent",
            "completed",
            "Legacy evidence",
            "Must survive the parent-table rebuild",
            json.dumps({"source": "persisted-0010"}),
        )
    for table in runtime_tables:
        assert f"trg_{table}_update_immutable" in triggers
        assert f"trg_{table}_delete_immutable" in triggers
    engine.dispose()

    command.downgrade(_config(path), "20260818_0012")
    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT report_json FROM quant_research_runs WHERE id='legacy-quant-report'"
            ).scalar_one()
            == legacy_report
        )
    engine.dispose()
    command.upgrade(_config(path), HEAD_REVISION)
    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT report_json FROM quant_research_runs WHERE id='legacy-quant-report'"
            ).scalar_one()
            == legacy_report
        )
    engine.dispose()


def test_0013_current_schema_shortcut_rejects_malformed_same_named_authority_unchanged(
    tmp_path: Path,
) -> None:
    path = tmp_path / "malformed-current.sqlite3"
    command.upgrade(_config(path), HEAD_REVISION)
    engine = _engine(path)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX ix_agent_trial_attempts_run_id")
        connection.exec_driver_sql("UPDATE alembic_version SET version_num='20260818_0012'")
        before_tables = tuple(
            connection.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).all()
        )
    engine.dispose()

    with pytest.raises(RuntimeError, match="current ORM parity"):
        command.upgrade(_config(path), HEAD_REVISION)

    engine = _engine(path)
    with engine.connect() as connection:
        after_tables = tuple(
            connection.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).all()
        )
        assert after_tables == before_tables
        assert (
            connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
            == "20260818_0012"
        )
    engine.dispose()


@pytest.mark.parametrize(
    "mutation",
    [
        "default",
        "computed",
        "collation",
        "run_collation",
        "judge_collation",
        "foreign_key",
        "extra_trigger",
        "partial_index",
        "orphan",
    ],
)
def test_0013_current_schema_shortcut_exact_audit_rejects_hidden_ddl_and_orphans_unchanged(
    tmp_path: Path,
    mutation: str,
) -> None:
    path = tmp_path / f"malformed-current-{mutation}.sqlite3"
    command.upgrade(_config(path), HEAD_REVISION)
    engine = _engine(path)
    with engine.connect() as connection:
        if mutation in {
            "default",
            "computed",
            "collation",
            "run_collation",
            "judge_collation",
            "foreign_key",
        }:
            table = {
                "run_collation": "quant_research_runs",
                "judge_collation": "factor_judge_attempts",
            }.get(mutation, "autoquant_continuations")
            ddl = connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            ).scalar_one()
            replacements = {
                "default": (
                    "workspace_relative VARCHAR(512) NOT NULL",
                    "workspace_relative VARCHAR(512) NOT NULL DEFAULT 'unsafe'",
                ),
                "computed": (
                    "prepared_at DATETIME NOT NULL",
                    "prepared_at DATETIME NOT NULL, injected INTEGER AS (generation + 1)",
                ),
                "collation": (
                    "workspace_relative VARCHAR(512) NOT NULL",
                    "workspace_relative VARCHAR(512) COLLATE NOCASE NOT NULL",
                ),
                "run_collation": (
                    "question VARCHAR(2000) NOT NULL",
                    "question VARCHAR(2000) COLLATE NOCASE NOT NULL",
                ),
                "judge_collation": (
                    "idempotency_key VARCHAR(64) NOT NULL",
                    "idempotency_key VARCHAR(64) COLLATE NOCASE NOT NULL",
                ),
                "foreign_key": (
                    "FOREIGN KEY(run_id) REFERENCES quant_research_runs (id) ON DELETE RESTRICT",
                    "FOREIGN KEY(run_id) REFERENCES quant_research_runs (id) "
                    "ON UPDATE CASCADE ON DELETE RESTRICT",
                ),
            }
            source, target = replacements[mutation]
            assert source in ddl
            connection.exec_driver_sql("PRAGMA writable_schema=ON")
            connection.exec_driver_sql(
                "UPDATE sqlite_master SET sql=? WHERE type='table' AND name=?",
                (ddl.replace(source, target), table),
            )
            connection.exec_driver_sql("PRAGMA writable_schema=OFF")
            connection.commit()
        elif mutation == "extra_trigger":
            connection.exec_driver_sql(
                "CREATE TRIGGER trg_autoquant_continuations_extra_immutable "
                "BEFORE INSERT ON autoquant_continuations BEGIN SELECT 1; END"
            )
            connection.commit()
        elif mutation == "partial_index":
            connection.exec_driver_sql("DROP INDEX ix_autoquant_continuations_run_id")
            connection.exec_driver_sql(
                "CREATE INDEX ix_autoquant_continuations_run_id "
                "ON autoquant_continuations (run_id) WHERE round_offset > 0"
            )
            connection.commit()
        else:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.exec_driver_sql(
                "INSERT INTO autoquant_continuations "
                "(id,run_id,context_snapshot_id,round_offset,generation,workspace_relative,"
                "staging_relative,boundary_checksum,prepared_at) VALUES "
                "('orphan-continuation','missing-run','missing-context',0,1,'workspace',"
                "'.workspace.staging',"
                "'ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff',"
                "'2026-08-18')"
            )
            connection.commit()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.exec_driver_sql("UPDATE alembic_version SET version_num='20260818_0012'")
        connection.commit()
        before_schema = tuple(
            connection.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).all()
        )
        before_rows = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM autoquant_continuations"
        ).scalar_one()
    engine.dispose()

    with pytest.raises(RuntimeError, match="current ORM parity"):
        command.upgrade(_config(path), HEAD_REVISION)

    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            tuple(
                connection.exec_driver_sql(
                    "SELECT type,name,sql FROM sqlite_master "
                    "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
                ).all()
            )
            == before_schema
        )
        assert (
            connection.exec_driver_sql("SELECT COUNT(*) FROM autoquant_continuations").scalar_one()
            == before_rows
        )
        assert (
            connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
            == "20260818_0012"
        )
    engine.dispose()


def test_upgrade_seeds_exact_live_baseline_recipe_events_activation_and_pointer(
    tmp_path: Path,
) -> None:
    path = tmp_path / "baseline.sqlite3"
    engine = _upgrade(path)
    with engine.connect() as connection:
        factor_rows = (
            connection.execute(
                text(
                    "SELECT id,name,family,source_dependencies_json,expression_json,"
                    "observation_policy_json,expected_direction,primary_horizon,"
                    "parent_factor_version_id,code_checksum FROM factor_versions ORDER BY id"
                )
            )
            .mappings()
            .all()
        )
        assert len(factor_rows) == 2
        factor_payloads = {
            row["id"]: {
                "name": row["name"],
                "family": row["family"],
                "source_dependencies": json.loads(row["source_dependencies_json"]),
                "expression": json.loads(row["expression_json"]),
                "observation_policy": json.loads(row["observation_policy_json"]),
                "expected_direction": row["expected_direction"],
                "primary_horizon": row["primary_horizon"],
                "parent_factor_version_id": row["parent_factor_version_id"],
            }
            for row in factor_rows
        }
        assert factor_payloads == {
            MOMENTUM_FACTOR_ID: MOMENTUM_RECIPE,
            RISK_FACTOR_ID: RISK_RECIPE,
        }
        assert MOMENTUM_FACTOR_ID == _independent_checksum(MOMENTUM_RECIPE)
        assert RISK_FACTOR_ID == _independent_checksum(RISK_RECIPE)
        assert {row["code_checksum"] for row in factor_rows} == {PRICE_STRATEGY_CODE_CHECKSUM}

        strategy = (
            connection.execute(
                text("SELECT * FROM strategy_versions WHERE id='strategy-price-baseline-v2'")
            )
            .mappings()
            .one()
        )
        links = (
            connection.execute(
                text(
                    "SELECT factor_version_id,weight,direction,transform_json,missing_policy_json "
                    "FROM strategy_version_factors WHERE strategy_version_id=:id "
                    "ORDER BY factor_version_id"
                ),
                {"id": strategy["id"]},
            )
            .mappings()
            .all()
        )
        strategy_payload = {
            "factors": [
                {
                    "factor_version_id": link["factor_version_id"],
                    "weight": link["weight"],
                    "direction": link["direction"],
                }
                for link in links
            ],
            "target_size": strategy["target_size"],
            "rebalance_rule": strategy["rebalance_rule"],
            "hard_risk_policy_id": strategy["hard_risk_policy_id"],
        }

        assert strategy["parent_version_id"] is None
        assert strategy["created_by_run_id"] is None
        assert strategy["content_checksum"] == BASELINE_STRATEGY_CHECKSUM
        assert BASELINE_STRATEGY_CHECKSUM == _independent_checksum(strategy_payload)
        assert {(row["family"], row["name"]) for row in factor_rows} == {
            ("momentum", "Price momentum"),
            ("risk", "Price risk"),
        }
        assert sorted(link["weight"] for link in links) == [0.35, 0.65]
        assert {link["direction"] for link in links} == {1}
        assert all(json.loads(link["transform_json"]) == {"operator": "identity"} for link in links)
        assert all(json.loads(link["missing_policy_json"]) == {"missing": None} for link in links)
        assert connection.execute(
            text(
                "SELECT event_type FROM strategy_version_events "
                "WHERE strategy_version_id=:id ORDER BY created_at,id"
            ),
            {"id": strategy["id"]},
        ).scalars().all() == ["created", "activated"]
        activation = (
            connection.execute(
                text("SELECT * FROM strategy_activations WHERE strategy_version_id=:id"),
                {"id": strategy["id"]},
            )
            .mappings()
            .one()
        )
        assert activation["state"] == "activated"
        assert activation["replaced_strategy_version_id"] is None
        pointer = (
            connection.execute(text("SELECT * FROM active_strategy WHERE mode='live'"))
            .mappings()
            .one()
        )
        assert pointer["strategy_version_id"] == strategy["id"]
        assert pointer["activation_event_id"] == "event-price-baseline-v2-activated"
        assert pointer["lock_version"] == 1
        assert (
            connection.exec_driver_sql("SELECT COUNT(*) FROM strategy_versions").scalar_one() == 1
        )
        assert (
            connection.exec_driver_sql("SELECT COUNT(*) FROM strategy_activations").scalar_one()
            == 1
        )
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM active_strategy").scalar_one() == 1
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM today_decisions").scalar_one() == 0
    engine.dispose()


@pytest.mark.parametrize(
    "table_name",
    [
        "factor_versions",
        "strategy_versions",
        "strategy_version_factors",
        "strategy_version_events",
        "strategy_activations",
    ],
)
def test_canonical_seed_audit_rejects_tamper_of_every_immutable_column(
    tmp_path: Path, table_name: str
) -> None:
    probe_engine = _upgrade(tmp_path / f"seed-columns-{table_name}.sqlite3")
    with probe_engine.connect() as connection:
        table = sa.Table(table_name, sa.MetaData(), autoload_with=connection)
        column_names = [column.name for column in table.columns]
    probe_engine.dispose()

    for column_name in column_names:
        path = tmp_path / f"seed-tamper-{table_name}-{column_name}.sqlite3"
        engine = _upgrade(path)
        with engine.connect() as connection:
            connection.commit()
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
            connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS trg_{table_name}_update_immutable")
            if table_name == "strategy_activations":
                connection.exec_driver_sql(
                    "DROP TRIGGER IF EXISTS trg_strategy_activations_update_transition"
                )
                connection.exec_driver_sql(
                    "DROP TRIGGER IF EXISTS trg_strategy_activations_update_consistency"
                )
            table = sa.Table(table_name, sa.MetaData(), autoload_with=connection)
            row = connection.execute(sa.select(table).limit(1)).mappings().one()
            column = table.c[column_name]
            current = row[column_name]
            if isinstance(column.type, sa.JSON):
                tampered: object = ["tampered"] if isinstance(current, list) else {"tampered": True}
            elif isinstance(column.type, sa.DateTime):
                tampered = datetime(2026, 8, 18, 12, 0, 0)
            elif isinstance(column.type, sa.Float):
                tampered = float(current or 0) + 0.125
            elif isinstance(column.type, sa.Integer):
                tampered = int(current or 0) + 100
            else:
                tampered = f"{current or ''}tampered"
            primary_key = {key.name: row[key.name] for key in table.primary_key.columns}
            where = sa.and_(*(table.c[key] == value for key, value in primary_key.items()))
            connection.execute(table.update().where(where).values({column_name: tampered}))
            connection.commit()
            assert not schema_v0011._baseline_is_canonical(connection), (
                table_name,
                column_name,
            )
        engine.dispose()

        with pytest.raises(RuntimeError, match="factor research schema"):
            Database.from_path(path).initialize()


def test_canonical_pointer_audit_rejects_any_additional_active_strategy_row(
    tmp_path: Path,
) -> None:
    path = tmp_path / "extra-active-pointer.sqlite3"
    engine = _upgrade(path)
    with engine.connect() as connection:
        connection.commit()
        connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
        connection.exec_driver_sql(
            "INSERT INTO active_strategy "
            "(mode,strategy_version_id,activation_event_id,lock_version,updated_at) VALUES "
            "('demo','strategy-price-baseline-v2','event-price-baseline-v2-activated',1,"
            "'2026-08-17')"
        )
        connection.commit()
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM active_strategy").scalar_one() == 2
        assert not schema_v0011._baseline_is_canonical(connection)
    engine.dispose()

    with pytest.raises(RuntimeError, match="canonical seed or triggers"):
        Database.from_path(path).initialize()


def test_price_strategy_checksum_covers_frozen_implementation_dependency_manifest() -> None:
    implementation_manifest = {
        "manifest_version": 1,
        "functions": {
            "factors._score_column": python_inspect.getsource(factor_module._score_column),
            "factors.score_price_strategy": python_inspect.getsource(
                factor_module.score_price_strategy
            ),
            "statistics.percentile_score": python_inspect.getsource(
                statistics_module.percentile_score
            ),
            "statistics.weighted_available_score": python_inspect.getsource(
                statistics_module.weighted_available_score
            ),
            "statistics.winsorize_series": python_inspect.getsource(
                statistics_module.winsorize_series
            ),
        },
        "constants": {
            "MOMENTUM_WEIGHTS": factor_module.MOMENTUM_WEIGHTS,
            "RISK_WEIGHTS": factor_module.RISK_WEIGHTS,
        },
    }
    assert schema_v0011.PRICE_STRATEGY_IMPLEMENTATION_MANIFEST_V1 == {
        "manifest_version": 1,
        "functions": tuple(implementation_manifest["functions"]),
        "constants": tuple(implementation_manifest["constants"]),
    }
    derived = _independent_checksum(implementation_manifest)
    assert derived == PRICE_STRATEGY_CODE_CHECKSUM

    implementation_manifest["functions"]["statistics.percentile_score"] += "\n# changed"
    assert _independent_checksum(implementation_manifest) != PRICE_STRATEGY_CODE_CHECKSUM


def test_historical_0011_uses_frozen_schema_when_current_orm_has_future_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "frozen-v0011.sqlite3"
    command.upgrade(_config(path), PREVIOUS_REVISION)

    future_metadata = sa.MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(future_metadata)
    future_metadata.tables["factor_versions"].append_column(
        sa.Column("future_runtime_note", sa.String(32), nullable=True)
    )
    monkeypatch.setattr(Base, "metadata", future_metadata)

    command.upgrade(_config(path), "head")
    engine = _engine(path)
    assert "future_runtime_note" not in {
        column["name"] for column in inspect(engine).get_columns("factor_versions")
    }
    engine.dispose()

    with pytest.raises(RuntimeError, match="current ORM parity"):
        Database.from_path(path).initialize()

    migration_source = (
        BACKEND_ROOT / "alembic/versions/20260817_0011_factor_research_promotion.py"
    ).read_text(encoding="utf-8")
    assert "infrastructure.orm import Base" not in migration_source


def test_0011_accepts_an_exact_canonical_schema_precreated_before_revision_marker(
    tmp_path: Path,
) -> None:
    path = tmp_path / "canonical-before-0011.sqlite3"
    command.upgrade(_config(path), PREVIOUS_REVISION)
    engine = _engine(path)
    with engine.begin() as connection:
        schema_v0011.bootstrap_factor_research_schema_v0011(
            connection,
            allow_unseeded=True,
        )
        assert schema_v0011.factor_research_schema_state(connection) == "canonical"
    engine.dispose()

    command.upgrade(_config(path), "head")

    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
            == HEAD_REVISION
        )
        assert (
            connection.exec_driver_sql(
                "SELECT strategy_version_id FROM active_strategy WHERE mode='live'"
            ).scalar_one()
            == "strategy-price-baseline-v2"
        )
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()


def test_historical_0013_schema_has_no_live_orm_metadata_dependency() -> None:
    schema_source = (
        BACKEND_ROOT / "src/us_stock_quant/infrastructure/factor_research_runtime_schema_v0013.py"
    ).read_text(encoding="utf-8")
    migration_source = (
        BACKEND_ROOT / "alembic/versions/20260818_0013_factor_research_runtime_authority.py"
    ).read_text(encoding="utf-8")

    assert "infrastructure.orm import Base" not in schema_source
    assert ".to_metadata(" not in schema_source
    assert "V0013_METADATA" not in migration_source


def test_historical_0013_metadata_is_unchanged_by_future_live_orm_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib

    from us_stock_quant.infrastructure import factor_research_runtime_schema_v0013

    future_metadata = sa.MetaData()
    for table in Base.metadata.tables.values():
        table.to_metadata(future_metadata)
    future_metadata.tables["autoquant_continuations"].append_column(
        sa.Column("future_runtime_note", sa.String(32), nullable=True)
    )
    monkeypatch.setattr(Base, "metadata", future_metadata)

    frozen = importlib.reload(factor_research_runtime_schema_v0013)

    assert "future_runtime_note" not in frozen.V0013_METADATA.tables["autoquant_continuations"].c


def test_historical_0013_freezes_the_full_0010_research_context_snapshot_schema() -> None:
    table = schema_v0013.V0013_METADATA.tables["research_context_snapshots"]

    assert tuple(
        (
            column.name,
            str(column.type),
            column.nullable,
            column.primary_key,
            column.default,
            column.server_default,
        )
        for column in table.columns
    ) == (
        ("id", "VARCHAR(64)", False, True, None, None),
        ("run_id", "VARCHAR(64)", False, False, None, None),
        ("checksum", "VARCHAR(64)", False, False, None, None),
        ("relative_path", "TEXT", False, False, None, None),
        ("manifest_json", "JSON", False, False, None, None),
        ("created_at", "DATETIME", False, False, None, None),
    )
    assert {
        (
            tuple(foreign_key.parent.name for foreign_key in constraint.elements),
            constraint.referred_table.name,
            tuple(foreign_key.column.name for foreign_key in constraint.elements),
            constraint.ondelete,
        )
        for constraint in table.foreign_key_constraints
    } == {(("run_id",), "quant_research_runs", ("id",), "CASCADE")}
    assert {
        (constraint.name, tuple(column.name for column in constraint.columns))
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    } == {("uq_research_context_run", ("run_id",))}
    assert {
        (index.name, tuple(column.name for column in index.columns), index.unique)
        for index in table.indexes
    } == {("ix_research_context_snapshots_run_id", ("run_id",), False)}


@pytest.mark.parametrize(
    "damage",
    [
        "column_type",
        "column_default",
        "column_nullability",
        "primary_key",
        "foreign_key",
        "index",
        "table_sql",
    ],
)
def test_0013_context_snapshot_exact_audit_rejects_every_schema_dimension_unchanged(
    tmp_path: Path,
    damage: str,
) -> None:
    path = tmp_path / f"context-snapshot-audit-{damage}.sqlite3"
    command.upgrade(_config(path), HEAD_REVISION)
    engine = _engine(path)
    with engine.connect() as connection:
        if damage == "index":
            connection.exec_driver_sql("DROP INDEX ix_research_context_snapshots_run_id")
        else:
            ddl = connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name='research_context_snapshots'"
            ).scalar_one()
            source, target = {
                "column_type": ("checksum VARCHAR(64) NOT NULL", "checksum VARCHAR(63) NOT NULL"),
                "column_default": (
                    "checksum VARCHAR(64) NOT NULL",
                    "checksum VARCHAR(64) DEFAULT 'unsafe' NOT NULL",
                ),
                "column_nullability": (
                    "checksum VARCHAR(64) NOT NULL",
                    "checksum VARCHAR(64)",
                ),
                "primary_key": ("PRIMARY KEY (id)", "PRIMARY KEY (id, run_id)"),
                "foreign_key": (
                    "FOREIGN KEY(run_id) REFERENCES quant_research_runs (id) ON DELETE CASCADE",
                    "FOREIGN KEY(run_id) REFERENCES quant_research_runs (id) ON DELETE RESTRICT",
                ),
                "table_sql": (
                    "relative_path TEXT NOT NULL",
                    "relative_path TEXT COLLATE NOCASE NOT NULL",
                ),
            }[damage]
            assert source in ddl
            connection.exec_driver_sql("PRAGMA writable_schema=ON")
            connection.exec_driver_sql(
                "UPDATE sqlite_master SET sql=? WHERE type='table' "
                "AND name='research_context_snapshots'",
                (ddl.replace(source, target),),
            )
            connection.exec_driver_sql("PRAGMA writable_schema=OFF")
        connection.exec_driver_sql("UPDATE alembic_version SET version_num='20260818_0012'")
        connection.commit()
        before = tuple(
            connection.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).all()
        )
    engine.dispose()

    with pytest.raises(RuntimeError, match="current ORM parity"):
        command.upgrade(_config(path), HEAD_REVISION)

    engine = _engine(path)
    with engine.connect() as connection:
        after = tuple(
            connection.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).all()
        )
        assert after == before
    engine.dispose()


def test_unique_checks_pending_pointer_and_today_decision_boundaries(tmp_path: Path) -> None:
    path = tmp_path / "boundaries.sqlite3"
    engine = _upgrade(path)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO data_snapshots "
            "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) "
            "VALUES ('new-snapshot','live','fresh','2026-08-17','{}','new-snapshot',0,'2026-08-17')"
        )
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        connection.exec_driver_sql(
            "INSERT INTO strategy_version_events "
            "(id,strategy_version_id,mode,event_type,actor_type,actor_id,payload_json,"
            "idempotency_key,created_at) VALUES "
            "('request-a','strategy-a','live','activation_requested','user','user','{}',"
            "'request-a','2026-08-17')"
        )
        connection.exec_driver_sql(
            "INSERT INTO strategy_activations "
            "(id,mode,strategy_version_id,replaced_strategy_version_id,request_event_id,"
            "approved_by,approved_at,evidence_checksum,effective_snapshot_id,"
            "effective_signal_batch_id,rollback_of_activation_id,state,warnings_json,note,"
            "idempotency_key,safe_error_json,created_at,activated_at) VALUES "
            "('pending-a','live','strategy-a','strategy-price-baseline-v2','request-a','user',"
            "'2026-08-17','evidence',NULL,NULL,NULL,'pending','[]','approve','pending-a',NULL,"
            "'2026-08-17',NULL)"
        )

    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO strategy_versions "
            "(id,parent_version_id,target_size,rebalance_rule,hard_risk_policy_id,"
            "created_by_run_id,content_checksum,created_at) VALUES "
            "('strategy-duplicate',NULL,20,'monthly','northstar-hard-risk-v1',NULL,"
            "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO strategy_activations "
            "(id,mode,strategy_version_id,replaced_strategy_version_id,request_event_id,"
            "approved_by,approved_at,evidence_checksum,effective_snapshot_id,"
            "effective_signal_batch_id,rollback_of_activation_id,state,warnings_json,note,"
            "idempotency_key,safe_error_json,created_at,activated_at) VALUES "
            "('pending-b','live','strategy-b','strategy-price-baseline-v2','request-a','user',"
            "'2026-08-17','evidence',NULL,NULL,NULL,'pending','[]','approve','pending-b',NULL,"
            "'2026-08-17',NULL)"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO active_strategy "
            "(mode,strategy_version_id,activation_event_id,lock_version,updated_at) VALUES "
            "('live','strategy-a','request-a',2,'2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO active_strategy "
            "(mode,strategy_version_id,activation_event_id,lock_version,updated_at) VALUES "
            "('demo','strategy-a','request-a',1,'2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('null-version','new-snapshot',NULL,'live','2026-08-17','{}','null',"
            "'2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('unknown-version','new-snapshot','missing','live','2026-08-17','{}',"
            "'unknown','2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="active strategy"):
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('today','new-snapshot','strategy-a','live','2026-08-17','{}','today',"
            "'2026-08-17')"
        )
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('today','new-snapshot','strategy-price-baseline-v2','live','2026-08-17',"
            "'{}','today','2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('today-duplicate','new-snapshot','strategy-price-baseline-v2','live',"
            "'2026-08-17','{}','today-duplicate','2026-08-17')"
        )
    engine.dispose()


def test_activation_publication_orders_outcome_pointer_cas_and_today_atomically(
    tmp_path: Path,
) -> None:
    engine = _upgrade(tmp_path / "activation-publication-order.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        _seed_live_activation_graph(connection, "a")

    with engine.begin() as connection:
        # Publication order is one transaction: activation -> event -> pointer CAS -> Today.
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
        _seed_strategy_event(
            connection,
            event_id="activated-a",
            strategy_id="strategy-a",
            event_type="activated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
        )
        pointer_update = connection.exec_driver_sql(
            "UPDATE active_strategy SET strategy_version_id='strategy-a',"
            "activation_event_id='activated-a',lock_version=2,"
            "updated_at='2026-08-17 01:00:00' WHERE mode='live' AND lock_version=1"
        )
        assert pointer_update.rowcount == 1
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('today-a','snapshot-a','strategy-a','live','2026-08-17','{}','today-a',"
            "'2026-08-17 01:00:00')"
        )

    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT strategy_version_id FROM today_decisions WHERE id='today-a'"
            ).scalar_one()
            == "strategy-a"
        )
    engine.dispose()


@pytest.mark.parametrize(
    ("state", "outcome_sql"),
    [
        (
            "activated",
            ", effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
            " activated_at='2026-08-17 01:00:00'",
        ),
        ("failed", ', safe_error_json=\'{"code":"activation_conflict"}\''),
        ("cancelled", ""),
        ("superseded", ""),
    ],
)
def test_pending_activation_can_reach_one_terminal_state_and_release_pending_slot(
    tmp_path: Path,
    state: str,
    outcome_sql: str,
) -> None:
    engine = _upgrade(tmp_path / f"activation-{state}.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        _seed_pending_activation(connection, "a")
        if state == "activated":
            _seed_live_activation_graph(connection, "a")
        connection.exec_driver_sql(
            f"UPDATE strategy_activations SET state='{state}'{outcome_sql} WHERE id='pending-a'"
        )
        _seed_pending_activation(connection, "b")
        assert (
            connection.exec_driver_sql(
                "SELECT state FROM strategy_activations WHERE id='pending-a'"
            ).scalar_one()
            == state
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.exec_driver_sql("DELETE FROM strategy_activations WHERE id='pending-a'")
    engine.dispose()


@pytest.mark.parametrize(
    "set_clause",
    [
        "state='activated'",
        "state='failed'",
        "state='cancelled', activated_at='2026-08-17 01:00:00'",
        "state='superseded', safe_error_json='{\"code\":\"activation_conflict\"}'",
        "state='activated', activated_at='2026-08-17 01:00:00', note='rewritten'",
        "state='pending'",
    ],
)
def test_activation_transition_rejects_missing_wrong_or_unrelated_mutations(
    tmp_path: Path,
    set_clause: str,
) -> None:
    engine = _upgrade(tmp_path / "activation-invalid.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            f"UPDATE strategy_activations SET {set_clause} WHERE id='pending-a'"
        )
    engine.dispose()


def test_activation_terminal_state_cannot_transition_or_fill_outcomes_twice(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "activation-terminal.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        _seed_live_activation_graph(connection, "a")
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated', "
            "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
    for statement in (
        "UPDATE strategy_activations SET state='failed', "
        'safe_error_json=\'{"code":"activation_conflict"}\', activated_at=NULL '
        "WHERE id='pending-a'",
        "UPDATE strategy_activations SET activated_at='2026-08-17 02:00:00' WHERE id='pending-a'",
    ):
        with engine.begin() as connection, pytest.raises(IntegrityError, match="transition"):
            connection.exec_driver_sql(statement)
    engine.dispose()


@pytest.mark.parametrize(
    ("state", "request_event_id", "activated_at"),
    [
        ("pending", None, None),
        ("activated", None, "2026-08-17 01:00:00"),
        ("failed", None, None),
    ],
)
def test_post_bootstrap_activation_insert_requires_pending_state_and_exact_request(
    tmp_path: Path,
    state: str,
    request_event_id: str | None,
    activated_at: str | None,
) -> None:
    engine = _upgrade(tmp_path / f"activation-insert-{state}.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
    with engine.begin() as connection, pytest.raises(IntegrityError, match="pending"):
        connection.execute(
            text(
                "INSERT INTO strategy_activations "
                "(id,mode,strategy_version_id,replaced_strategy_version_id,request_event_id,"
                "approved_by,approved_at,evidence_checksum,effective_snapshot_id,"
                "effective_signal_batch_id,rollback_of_activation_id,state,warnings_json,note,"
                "idempotency_key,safe_error_json,created_at,activated_at) VALUES "
                "('runtime','live','strategy-a','strategy-price-baseline-v2',:request,'reviewer',"
                "'2026-08-17',:evidence,NULL,NULL,NULL,:state,'[]','approve','runtime',:error,"
                "'2026-08-17',:activated_at)"
            ),
            {
                "request": request_event_id,
                "evidence": "a" * 64,
                "state": state,
                "error": '{"code":"activation_failed"}' if state == "failed" else None,
                "activated_at": activated_at,
            },
        )
    engine.dispose()


def test_pending_activation_can_publish_exact_live_snapshot_and_signal_once(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "activation-publication.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        connection.exec_driver_sql(
            "INSERT INTO data_snapshots "
            "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
            "('live-a','live','fresh','2026-08-17','{}','live-a',0,'2026-08-17')"
        )
        connection.exec_driver_sql(
            "INSERT INTO signal_batches "
            "(id,batch_key,strategy,strategy_version_id,session,snapshot_id,mode,"
            "parameters_checksum,created_at) VALUES "
            "('batch-a','batch-a','price-baseline-v2','strategy-a','2026-08-17','live-a',"
            "'live','batch-a','2026-08-17')"
        )
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='live-a',effective_signal_batch_id='batch-a',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
        assert connection.exec_driver_sql(
            "SELECT state,effective_snapshot_id,effective_signal_batch_id,activated_at "
            "FROM strategy_activations WHERE id='pending-a'"
        ).one() == ("activated", "live-a", "batch-a", "2026-08-17 01:00:00")

    with engine.begin() as connection, pytest.raises(IntegrityError, match="transition"):
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET effective_snapshot_id='live-a' WHERE id='pending-a'"
        )
    engine.dispose()


@pytest.mark.parametrize(
    "payload_json",
    [
        "{}",
        '{"activation_id":""}',
        '{"activation_id":"pending-a","extra":true}',
        '{"activation_id":"pending-a","effective_snapshot_id":"snapshot-wrong","effective_signal_batch_id":"batch-a"}',
        "[]",
        "{",
    ],
)
@pytest.mark.parametrize("event_type", ["activated", "reactivated"])
def test_runtime_activation_event_requires_exact_activated_activation_payload(
    tmp_path: Path, payload_json: str, event_type: str
) -> None:
    engine = _upgrade(tmp_path / "activation-event-payload.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
    with engine.begin() as connection, pytest.raises(IntegrityError, match="activation payload"):
        _seed_strategy_event(
            connection,
            event_id="activated-a",
            strategy_id="strategy-a",
            event_type=event_type,
            payload_json=payload_json,
        )
    engine.dispose()


@pytest.mark.parametrize("bad_link", ["pending", "cross_strategy", "wrong_event_type"])
def test_activation_outcome_event_rejects_pending_cross_strategy_or_wrong_kind(
    tmp_path: Path,
    bad_link: str,
) -> None:
    engine = _upgrade(tmp_path / f"activation-event-{bad_link}.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        _seed_pending_activation(connection, "a")
        if bad_link != "pending":
            _seed_live_activation_graph(connection, "a")
            connection.exec_driver_sql(
                "UPDATE strategy_activations SET state='activated',"
                "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
                "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
            )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="activation event"):
        _seed_strategy_event(
            connection,
            event_id="outcome-a",
            strategy_id="strategy-b" if bad_link == "cross_strategy" else "strategy-a",
            event_type="reactivated" if bad_link == "wrong_event_type" else "activated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
        )
    engine.dispose()


def test_rollback_outcome_event_requires_reactivated_after_publication(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "rollback-outcome.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        _seed_live_activation_graph(connection, "a")
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
        _seed_strategy_event(
            connection,
            event_id="outcome-a",
            strategy_id="strategy-a",
            event_type="activated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
            created_at="2026-08-17 02:00:00",
        )
        connection.exec_driver_sql(
            "UPDATE active_strategy SET strategy_version_id='strategy-a',"
            "activation_event_id='outcome-a',lock_version=2,"
            "updated_at='2026-08-17 02:00:00' WHERE mode='live'"
        )
        _seed_strategy_event(
            connection,
            event_id="rollback-request-a",
            strategy_id="strategy-price-baseline-v2",
            event_type="rollback_requested",
        )
        _insert_pending_activation(
            connection,
            activation_id="rollback-a",
            strategy_id="strategy-price-baseline-v2",
            replaced_strategy_id="strategy-a",
            request_event_id="rollback-request-a",
            evidence_checksum="r" * 64,
            rollback_of_activation_id="pending-a",
        )
        _seed_live_activation_graph(
            connection,
            "rollback-a",
            strategy_id="strategy-price-baseline-v2",
        )
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='snapshot-rollback-a',"
            "effective_signal_batch_id='batch-rollback-a',"
            "activated_at='2026-08-17 02:00:00' WHERE id='rollback-a'"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="activation event"):
        _seed_strategy_event(
            connection,
            event_id="wrong-rollback-outcome",
            strategy_id="strategy-price-baseline-v2",
            event_type="activated",
            payload_json='{"activation_id":"rollback-a","effective_snapshot_id":"snapshot-rollback-a","effective_signal_batch_id":"batch-rollback-a"}',
        )
    with engine.begin() as connection:
        _seed_strategy_event(
            connection,
            event_id="rollback-outcome",
            strategy_id="strategy-price-baseline-v2",
            event_type="reactivated",
            payload_json='{"activation_id":"rollback-a","effective_snapshot_id":"snapshot-rollback-a","effective_signal_batch_id":"batch-rollback-a"}',
            created_at="2026-08-17 04:00:00",
        )
        connection.exec_driver_sql(
            "UPDATE active_strategy SET strategy_version_id='strategy-price-baseline-v2',"
            "activation_event_id='rollback-outcome',lock_version=3,"
            "updated_at='2026-08-17 04:00:00' WHERE mode='live'"
        )
    engine.dispose()


def test_each_activation_can_publish_only_one_outcome_event_even_after_rollback(
    tmp_path: Path,
) -> None:
    engine = _upgrade(tmp_path / "activation-outcome-unique.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        _seed_live_activation_graph(connection, "a")
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
        _seed_strategy_event(
            connection,
            event_id="outcome-a",
            strategy_id="strategy-a",
            event_type="activated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
            created_at="2026-08-17 02:00:00",
        )
        connection.exec_driver_sql(
            "UPDATE active_strategy SET strategy_version_id='strategy-a',"
            "activation_event_id='outcome-a',lock_version=2 WHERE mode='live'"
        )
        _seed_strategy_event(
            connection,
            event_id="rollback-request-a",
            strategy_id="strategy-price-baseline-v2",
            event_type="rollback_requested",
        )
        _insert_pending_activation(
            connection,
            activation_id="rollback-a",
            strategy_id="strategy-price-baseline-v2",
            replaced_strategy_id="strategy-a",
            request_event_id="rollback-request-a",
            evidence_checksum="r" * 64,
            rollback_of_activation_id="pending-a",
        )
        _seed_live_activation_graph(
            connection, "rollback-a", strategy_id="strategy-price-baseline-v2"
        )
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='snapshot-rollback-a',"
            "effective_signal_batch_id='batch-rollback-a',"
            "activated_at='2026-08-17 03:00:00' WHERE id='rollback-a'"
        )
        _seed_strategy_event(
            connection,
            event_id="rollback-outcome",
            strategy_id="strategy-price-baseline-v2",
            event_type="reactivated",
            payload_json='{"activation_id":"rollback-a","effective_snapshot_id":"snapshot-rollback-a","effective_signal_batch_id":"batch-rollback-a"}',
            created_at="2026-08-17 04:00:00",
        )
        connection.exec_driver_sql(
            "UPDATE active_strategy SET strategy_version_id='strategy-price-baseline-v2',"
            "activation_event_id='rollback-outcome',lock_version=3 WHERE mode='live'"
        )

    with engine.begin() as connection, pytest.raises(IntegrityError, match="activation event"):
        _seed_strategy_event(
            connection,
            event_id="later-outcome-for-old-activation",
            strategy_id="strategy-a",
            event_type="activated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
            created_at="2026-08-17 05:00:00",
        )

    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT activation_event_id FROM active_strategy WHERE mode='live'"
            ).scalar_one()
            == "rollback-outcome"
        )
    engine.dispose()


def test_active_pointer_requires_event_joined_to_matching_activated_activation(
    tmp_path: Path,
) -> None:
    engine = _upgrade(tmp_path / "active-pointer-activation.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        connection.exec_driver_sql(
            "DROP TRIGGER trg_strategy_version_events_insert_activation_payload"
        )
        _seed_strategy_event(
            connection,
            event_id="activated-a",
            strategy_id="strategy-a",
            event_type="activated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="activated activation"):
        connection.exec_driver_sql(
            "UPDATE active_strategy SET strategy_version_id='strategy-a',"
            "activation_event_id='activated-a',lock_version=2 WHERE mode='live'"
        )
    engine.dispose()


def test_active_pointer_remains_second_guard_for_wrong_outcome_event(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "active-pointer-links.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        _seed_pending_activation(connection, "a")
        _seed_live_activation_graph(connection, "a")
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
        _seed_strategy_event(
            connection,
            event_id="activated-a",
            strategy_id="strategy-a",
            event_type="activated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
        )
        connection.exec_driver_sql(
            "UPDATE active_strategy SET strategy_version_id='strategy-a', "
            "activation_event_id='activated-a', lock_version=2 WHERE mode='live'"
        )
        connection.exec_driver_sql(
            "DROP TRIGGER trg_strategy_version_events_insert_activation_payload"
        )
        _seed_strategy_event(
            connection,
            event_id="reactivated-a",
            strategy_id="strategy-a",
            event_type="reactivated",
            payload_json='{"activation_id":"pending-a","effective_snapshot_id":"snapshot-a","effective_signal_batch_id":"batch-a"}',
        )
        _seed_strategy_event(
            connection,
            event_id="created-a",
            strategy_id="strategy-a",
            event_type="created",
        )
        _seed_strategy_event(
            connection,
            event_id="activated-b",
            strategy_id="strategy-b",
            event_type="activated",
            payload_json='{"activation_id":"pending-a"}',
        )
    for event_id in ("reactivated-a", "created-a", "activated-b"):
        with engine.begin() as connection, pytest.raises(IntegrityError, match="active strategy"):
            connection.execute(
                text(
                    "UPDATE active_strategy SET activation_event_id=:event, lock_version=3 "
                    "WHERE mode='live'"
                ),
                {"event": event_id},
            )
    engine.dispose()


def test_active_pointer_cas_rejects_replay_skipped_predecessor_stale_and_ref_mismatch(
    tmp_path: Path,
) -> None:
    engine = _upgrade(tmp_path / "active-pointer-cas-replay.sqlite3")

    def activated_candidate(
        connection: Connection,
        suffix: str,
        *,
        replaced: str,
        event_at: str,
        payload_snapshot: str | None = None,
    ) -> str:
        _seed_candidate_strategy(connection, suffix)
        _seed_strategy_event(
            connection,
            event_id=f"request-{suffix}",
            strategy_id=f"strategy-{suffix}",
            event_type="activation_requested",
        )
        _insert_pending_activation(
            connection,
            activation_id=f"pending-{suffix}",
            strategy_id=f"strategy-{suffix}",
            replaced_strategy_id=replaced,
            request_event_id=f"request-{suffix}",
            evidence_checksum=suffix * 64,
        )
        _seed_live_activation_graph(connection, suffix)
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            f"effective_snapshot_id='snapshot-{suffix}',"
            f"effective_signal_batch_id='batch-{suffix}',"
            f"activated_at='{event_at}' WHERE id='pending-{suffix}'"
        )
        event_id = f"outcome-{suffix}"
        snapshot = payload_snapshot or f"snapshot-{suffix}"
        _seed_strategy_event(
            connection,
            event_id=event_id,
            strategy_id=f"strategy-{suffix}",
            event_type="activated",
            payload_json=(
                f'{{"activation_id":"pending-{suffix}",'
                f'"effective_snapshot_id":"{snapshot}",'
                f'"effective_signal_batch_id":"batch-{suffix}"}}'
            ),
            created_at=event_at,
        )
        return event_id

    with engine.begin() as connection:
        event_a = activated_candidate(
            connection,
            "a",
            replaced="strategy-price-baseline-v2",
            event_at="2026-08-17 02:00:00",
        )
        assert (
            connection.exec_driver_sql(
                "UPDATE active_strategy SET strategy_version_id='strategy-a',"
                "activation_event_id='outcome-a',lock_version=2 "
                "WHERE mode='live' AND lock_version=1"
            ).rowcount
            == 1
        )
        assert event_a == "outcome-a"

    with engine.begin() as connection, pytest.raises(IntegrityError, match="active strategy"):
        connection.exec_driver_sql(
            "UPDATE active_strategy SET activation_event_id='outcome-a',lock_version=3 "
            "WHERE mode='live' AND lock_version=2"
        )

    with engine.begin() as connection:
        skip_event = activated_candidate(
            connection,
            "b",
            replaced="strategy-price-baseline-v2",
            event_at="2026-08-17 04:00:00",
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="active strategy"):
        connection.execute(
            text(
                "UPDATE active_strategy SET strategy_version_id='strategy-b',"
                "activation_event_id=:event,lock_version=3 WHERE mode='live' AND lock_version=2"
            ),
            {"event": skip_event},
        )

    with engine.begin() as connection:
        stale_event = activated_candidate(
            connection,
            "c",
            replaced="strategy-a",
            event_at="2026-08-17 01:00:00",
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="active strategy"):
        connection.execute(
            text(
                "UPDATE active_strategy SET strategy_version_id='strategy-c',"
                "activation_event_id=:event,lock_version=3 WHERE mode='live' AND lock_version=2"
            ),
            {"event": stale_event},
        )

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "DROP TRIGGER trg_strategy_version_events_insert_activation_payload"
        )
        mismatch_event = activated_candidate(
            connection,
            "d",
            replaced="strategy-a",
            event_at="2026-08-17 05:00:00",
            payload_snapshot="snapshot-a",
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="active strategy"):
        connection.execute(
            text(
                "UPDATE active_strategy SET strategy_version_id='strategy-d',"
                "activation_event_id=:event,lock_version=3 WHERE mode='live' AND lock_version=2"
            ),
            {"event": mismatch_event},
        )

    with engine.begin() as connection:
        valid_event = activated_candidate(
            connection,
            "e",
            replaced="strategy-a",
            event_at="2026-08-17 06:00:00",
        )
        assert (
            connection.execute(
                text(
                    "UPDATE active_strategy SET strategy_version_id='strategy-e',"
                    "activation_event_id=:event,lock_version=3 WHERE mode='live' AND lock_version=2"
                ),
                {"event": valid_event},
            ).rowcount
            == 1
        )
        assert (
            connection.exec_driver_sql(
                "UPDATE active_strategy SET strategy_version_id='missing',"
                "activation_event_id='missing',lock_version=3 "
                "WHERE mode='live' AND lock_version=2"
            ).rowcount
            == 0
        )
    engine.dispose()


@pytest.mark.parametrize("bad_link", ["strategy", "event_type"])
def test_activation_request_requires_matching_activation_requested_event(
    tmp_path: Path,
    bad_link: str,
) -> None:
    engine = _upgrade(tmp_path / f"activation-request-{bad_link}.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        _seed_strategy_event(
            connection,
            event_id="request",
            strategy_id="strategy-b" if bad_link == "strategy" else "strategy-a",
            event_type="activation_requested" if bad_link == "strategy" else "created",
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="request event"):
        connection.exec_driver_sql(
            "INSERT INTO strategy_activations "
            "(id,mode,strategy_version_id,replaced_strategy_version_id,request_event_id,"
            "approved_by,approved_at,evidence_checksum,effective_snapshot_id,"
            "effective_signal_batch_id,rollback_of_activation_id,state,warnings_json,note,"
            "idempotency_key,safe_error_json,created_at,activated_at) VALUES "
            "('pending','live','strategy-a','strategy-price-baseline-v2','request','reviewer',"
            "'2026-08-17','evidence',NULL,NULL,NULL,'pending','[]','approve','pending',NULL,"
            "'2026-08-17',NULL)"
        )
    engine.dispose()


def test_rollback_request_accepts_only_exact_reversal_of_activated_original(
    tmp_path: Path,
) -> None:
    engine = _upgrade(tmp_path / "rollback-exact-reversal.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        _seed_live_activation_graph(connection, "a")
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
        _seed_strategy_event(
            connection,
            event_id="rollback-request-a",
            strategy_id="strategy-price-baseline-v2",
            event_type="rollback_requested",
        )
        _insert_pending_activation(
            connection,
            activation_id="rollback-a",
            strategy_id="strategy-price-baseline-v2",
            replaced_strategy_id="strategy-a",
            request_event_id="rollback-request-a",
            evidence_checksum="r" * 64,
            rollback_of_activation_id="pending-a",
        )
        assert connection.exec_driver_sql(
            "SELECT strategy_version_id,replaced_strategy_version_id,state "
            "FROM strategy_activations WHERE id='rollback-a'"
        ).one() == ("strategy-price-baseline-v2", "strategy-a", "pending")
    engine.dispose()


@pytest.mark.parametrize(
    ("original_state", "request_event_type", "request_strategy", "target", "replaced"),
    [
        (
            "pending",
            "rollback_requested",
            "strategy-price-baseline-v2",
            "strategy-price-baseline-v2",
            "strategy-a",
        ),
        (
            "activated",
            "activation_requested",
            "strategy-price-baseline-v2",
            "strategy-price-baseline-v2",
            "strategy-a",
        ),
        (
            "activated",
            "rollback_requested",
            "strategy-b",
            "strategy-price-baseline-v2",
            "strategy-a",
        ),
        ("activated", "rollback_requested", "strategy-b", "strategy-b", "strategy-a"),
        (
            "activated",
            "rollback_requested",
            "strategy-price-baseline-v2",
            "strategy-price-baseline-v2",
            "strategy-b",
        ),
    ],
)
def test_rollback_request_rejects_nonterminal_wrong_event_or_nonreversal_link(
    tmp_path: Path,
    original_state: str,
    request_event_type: str,
    request_strategy: str,
    target: str,
    replaced: str,
) -> None:
    engine = _upgrade(tmp_path / "rollback-invalid.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        _seed_pending_activation(connection, "a")
        if original_state == "activated":
            _seed_live_activation_graph(connection, "a")
            connection.exec_driver_sql(
                "UPDATE strategy_activations SET state='activated',"
                "effective_snapshot_id='snapshot-a',effective_signal_batch_id='batch-a',"
                "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
            )
        _seed_strategy_event(
            connection,
            event_id="rollback-request-a",
            strategy_id=request_strategy,
            event_type=request_event_type,
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="request event"):
        _insert_pending_activation(
            connection,
            activation_id="rollback-a",
            strategy_id=target,
            replaced_strategy_id=replaced,
            request_event_id="rollback-request-a",
            evidence_checksum="r" * 64,
            rollback_of_activation_id="pending-a",
        )
    engine.dispose()


def test_formal_links_require_live_records_and_matching_strategy(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "formal-live-links.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        for mode in ("demo", "live"):
            connection.execute(
                text(
                    "INSERT INTO data_snapshots "
                    "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) "
                    "VALUES (:id,:mode,'fresh','2026-08-17','{}',:id,0,'2026-08-17')"
                ),
                {"id": f"{mode}-snapshot", "mode": mode},
            )
        connection.exec_driver_sql("DROP TRIGGER trg_signal_batches_insert_live_version")
        connection.exec_driver_sql(
            "INSERT INTO signal_batches "
            "(id,batch_key,strategy,strategy_version_id,session,snapshot_id,mode,"
            "parameters_checksum,created_at) VALUES "
            "('demo-batch','demo-batch','price-baseline-v2','strategy-a','2026-08-17',"
            "'demo-snapshot','demo','demo','2026-08-17'),"
            "('wrong-strategy-batch','wrong-strategy-batch','price-baseline-v2','strategy-b',"
            "'2026-08-17','live-snapshot','live','wrong','2026-08-17')"
        )
        _seed_pending_activation(connection, "a")

    activation_template = (
        "UPDATE strategy_activations SET state='activated',effective_snapshot_id=:snapshot,"
        "effective_signal_batch_id=:batch,activated_at='2026-08-17 01:00:00' "
        "WHERE id='pending-a'"
    )
    for snapshot, batch in (
        ("demo-snapshot", "demo-batch"),
        ("live-snapshot", "wrong-strategy-batch"),
    ):
        with engine.begin() as connection, pytest.raises(IntegrityError, match="live strategy"):
            connection.execute(
                text(activation_template),
                {"snapshot": snapshot, "batch": batch},
            )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="live snapshot"):
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('demo-today','demo-snapshot','strategy-a','live','2026-08-17','{}',"
            "'demo-today','2026-08-17')"
        )
    engine.dispose()


def test_backtest_scenario_requires_same_formal_strategy_as_backtest(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "scenario-strategy.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_candidate_strategy(connection, "b")
        connection.exec_driver_sql(
            "INSERT INTO data_snapshots "
            "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
            "('snapshot','live','fresh','2026-08-17','{}','snapshot',0,'2026-08-17')"
        )
        connection.exec_driver_sql(
            "INSERT INTO backtests "
            "(id,snapshot_id,mode,strategy,strategy_version_id,parameters_json,metrics_json,"
            "checksum,created_at) VALUES "
            "('backtest','snapshot','live','price-baseline-v2','strategy-a','{}','{}',"
            "'backtest','2026-08-17')"
        )
    scenario_sql = (
        "INSERT INTO backtest_scenarios "
        "(id,backtest_id,strategy_version_id,protocol,scenario,execution_protocol_json,"
        "start_session,end_session,folds_json,costs_json,delay_sessions,capacity_json,"
        "metrics_json,checksum,created_at) VALUES "
        "(:id,'backtest',:strategy,'promotion','base','{}','2026-01-01','2026-08-17','[]',"
        "'{}',0,'{}','{}',:id,'2026-08-17')"
    )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="backtest strategy"):
        connection.execute(text(scenario_sql), {"id": "bad", "strategy": "strategy-b"})
    with engine.begin() as connection:
        connection.execute(text(scenario_sql), {"id": "good", "strategy": "strategy-a"})
    engine.dispose()


@pytest.mark.parametrize("table", ["backtests", "screenings", "signal_batches"])
def test_nonnull_strategy_version_links_require_live_row_and_live_snapshot(
    tmp_path: Path, table: str
) -> None:
    engine = _upgrade(tmp_path / f"live-version-link-{table}.sqlite3")
    insert_sql = {
        "backtests": (
            "INSERT INTO backtests "
            "(id,snapshot_id,mode,strategy,strategy_version_id,parameters_json,metrics_json,"
            "checksum,created_at) VALUES "
            "('row','demo-snapshot','demo','price-baseline-v2','strategy-a','{}','{}','row',"
            "'2026-08-17')"
        ),
        "screenings": (
            "INSERT INTO screenings "
            "(id,snapshot_id,mode,session,strategy,strategy_version_id,payload_json,"
            "idempotency_key,created_at) VALUES "
            "('row','demo-snapshot','demo','2026-08-17','price-baseline-v2','strategy-a','{}',"
            "'row','2026-08-17')"
        ),
        "signal_batches": (
            "INSERT INTO signal_batches "
            "(id,batch_key,strategy,strategy_version_id,session,snapshot_id,mode,"
            "parameters_checksum,created_at) VALUES "
            "('row','row','price-baseline-v2','strategy-a','2026-08-17','demo-snapshot','demo',"
            "'row','2026-08-17')"
        ),
    }[table]
    legacy_insert_sql = insert_sql.replace("'strategy-a'", "NULL")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        connection.exec_driver_sql(
            "INSERT INTO data_snapshots "
            "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
            "('demo-snapshot','demo','fresh','2026-08-17','{}','demo-snapshot',0,'2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="live snapshot"):
        connection.exec_driver_sql(insert_sql)
    with engine.begin() as connection:
        connection.exec_driver_sql(legacy_insert_sql)
    with engine.begin() as connection, pytest.raises(IntegrityError, match="live snapshot"):
        connection.exec_driver_sql(
            f"UPDATE {table} SET strategy_version_id='strategy-a' WHERE id='row'"
        )
    engine.dispose()


@pytest.mark.parametrize("parent_mode", ["demo", "live-demo-snapshot"])
def test_backtest_scenario_requires_live_parent_and_live_parent_snapshot(
    tmp_path: Path, parent_mode: str
) -> None:
    engine = _upgrade(tmp_path / f"scenario-live-parent-{parent_mode}.sqlite3")
    snapshot_mode = "demo"
    backtest_mode = "live" if parent_mode == "live-demo-snapshot" else "demo"
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        connection.execute(
            text(
                "INSERT INTO data_snapshots "
                "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
                "('parent-snapshot',:snapshot_mode,'fresh','2026-08-17','{}','parent-snapshot',0,"
                "'2026-08-17')"
            ),
            {"snapshot_mode": snapshot_mode},
        )
        connection.execute(
            text(
                "INSERT INTO backtests "
                "(id,snapshot_id,mode,strategy,strategy_version_id,parameters_json,metrics_json,"
                "checksum,created_at) VALUES "
                "('parent','parent-snapshot',:mode,'price-baseline-v2',NULL,'{}','{}','parent',"
                "'2026-08-17')"
            ),
            {"mode": backtest_mode},
        )
        connection.exec_driver_sql("DROP TRIGGER IF EXISTS trg_backtests_update_live_version")
        connection.exec_driver_sql(
            "UPDATE backtests SET strategy_version_id='strategy-a' WHERE id='parent'"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="live parent"):
        connection.exec_driver_sql(
            "INSERT INTO backtest_scenarios "
            "(id,backtest_id,strategy_version_id,protocol,scenario,execution_protocol_json,"
            "start_session,end_session,folds_json,costs_json,delay_sessions,capacity_json,"
            "metrics_json,checksum,created_at) VALUES "
            "('scenario','parent','strategy-a','promotion','base','{}','2026-01-01',"
            "'2026-08-17','[]','{}',0,'{}','{}','scenario','2026-08-17')"
        )
    engine.dispose()


def test_activation_publication_rejects_cross_snapshot_signal_batch(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "activation-cross-snapshot.sqlite3")
    with engine.begin() as connection:
        _seed_candidate_strategy(connection, "a")
        _seed_pending_activation(connection, "a")
        connection.exec_driver_sql(
            "INSERT INTO data_snapshots "
            "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
            "('live-a','live','fresh','2026-08-17','{}','live-a',0,'2026-08-17'),"
            "('live-b','live','fresh','2026-08-17','{}','live-b',0,'2026-08-17')"
        )
        connection.exec_driver_sql(
            "INSERT INTO signal_batches "
            "(id,batch_key,strategy,strategy_version_id,session,snapshot_id,mode,"
            "parameters_checksum,created_at) VALUES "
            "('batch-b','batch-b','price-baseline-v2','strategy-a','2026-08-17','live-b',"
            "'live','batch-b','2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="live strategy"):
        connection.exec_driver_sql(
            "UPDATE strategy_activations SET state='activated',"
            "effective_snapshot_id='live-a',effective_signal_batch_id='batch-b',"
            "activated_at='2026-08-17 01:00:00' WHERE id='pending-a'"
        )
    engine.dispose()


@pytest.mark.parametrize(
    ("signal_session", "execution_session", "requested_shares"),
    [("2026-08-18", "2026-08-17", 1), ("2026-08-17", "2026-08-17", 0)],
)
def test_backtest_rejection_requires_ordered_sessions_and_positive_shares(
    tmp_path: Path,
    signal_session: str,
    execution_session: str,
    requested_shares: int,
) -> None:
    engine = _upgrade(tmp_path / "rejection-checks.sqlite3")
    with engine.begin() as connection:
        _seed_append_only_graph(connection)
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.execute(
            text(
                "INSERT INTO backtest_rejections "
                "(id,scenario_id,signal_session,execution_session,ticker,action,"
                "requested_shares,reason_code,details_json,created_at) VALUES "
                "('bad','immutable-scenario',:signal,:execution,'AAPL','buy',:shares,"
                "'adv_participation_exceeded','{}','2026-08-17')"
            ),
            {
                "signal": signal_session,
                "execution": execution_session,
                "shares": requested_shares,
            },
        )
    engine.dispose()


@pytest.mark.parametrize(
    ("statement", "parameters"),
    [
        (
            "INSERT INTO factor_evaluations "
            "(id,factor_version_id,context_snapshot_id,data_manifest_checksum,judge_policy_version,"
            "metrics_json,gates_json,artifacts_manifest_json,verdict,checksum,created_at) VALUES "
            "('bad','missing','missing','d','factor-promotion-v1','{}','[]','{}','rogue','c',"
            "'2026-08-17')",
            {},
        ),
        (
            "INSERT INTO strategy_versions "
            "(id,parent_version_id,target_size,rebalance_rule,hard_risk_policy_id,created_by_run_id,"
            "content_checksum,created_at) VALUES "
            "('bad',NULL,20,'daily','northstar-hard-risk-v1',NULL,:checksum,'2026-08-17')",
            {"checksum": "z" * 64},
        ),
        (
            "INSERT INTO backtest_scenarios "
            "(id,backtest_id,strategy_version_id,protocol,scenario,execution_protocol_json,"
            "start_session,end_session,folds_json,costs_json,delay_sessions,capacity_json,"
            "metrics_json,checksum,created_at) VALUES "
            "('bad','missing','strategy-price-baseline-v2','rogue','base','{}','2026-01-01',"
            "'2026-08-17','[]','{}',0,'{}','{}','c','2026-08-17')",
            {},
        ),
        (
            "INSERT INTO strategy_version_events "
            "(id,strategy_version_id,mode,event_type,actor_type,actor_id,payload_json,"
            "idempotency_key,created_at) VALUES "
            "('bad','strategy-price-baseline-v2','live','rogue','system',NULL,'{}','bad',"
            "'2026-08-17')",
            {},
        ),
        (
            "INSERT INTO strategy_activations "
            "(id,mode,strategy_version_id,replaced_strategy_version_id,request_event_id,"
            "approved_by,approved_at,evidence_checksum,effective_snapshot_id,"
            "effective_signal_batch_id,rollback_of_activation_id,state,warnings_json,note,"
            "idempotency_key,safe_error_json,created_at,activated_at) VALUES "
            "('bad','live','strategy-price-baseline-v2',NULL,NULL,'system','2026-08-17','e',"
            "NULL,NULL,NULL,'rogue','[]','bad','bad',NULL,'2026-08-17',NULL)",
            {},
        ),
    ],
    ids=("verdict", "rebalance", "scenario-protocol", "event-type", "activation-state"),
)
def test_enum_checks_reject_unknown_values(
    tmp_path: Path, statement: str, parameters: dict[str, object]
) -> None:
    engine = _upgrade(tmp_path / "checks.sqlite3")
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.execute(text(statement), parameters)
    engine.dispose()


def test_every_research_record_is_append_only(tmp_path: Path) -> None:
    engine = _upgrade(tmp_path / "immutable.sqlite3")
    with engine.begin() as connection:
        _seed_append_only_graph(connection)
    with engine.connect() as connection:
        trigger_names = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).all()
        }
        for table in APPEND_ONLY_TABLES:
            assert f"trg_{table}_update_immutable" in trigger_names
            assert f"trg_{table}_delete_immutable" in trigger_names
            primary_key = inspect(connection).get_pk_constraint(table)["constrained_columns"]
            where = " AND ".join(f'"{column}" = :{column}' for column in primary_key)
            values = dict(
                zip(
                    primary_key,
                    connection.exec_driver_sql(
                        f'SELECT {", ".join(primary_key)} FROM "{table}" LIMIT 1'
                    ).one(),
                    strict=True,
                )
            )
            with pytest.raises(IntegrityError, match="immutable"):
                connection.execute(
                    text(f'UPDATE "{table}" SET {primary_key[0]}={primary_key[0]} WHERE {where}'),
                    values,
                )
            connection.rollback()
            with pytest.raises(IntegrityError, match="immutable"):
                connection.execute(text(f'DELETE FROM "{table}" WHERE {where}'), values)
            connection.rollback()
    engine.dispose()


def test_downgrade_and_reupgrade_preserve_legacy_rows_and_foreign_key_state(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cycle.sqlite3"
    engine = _upgrade(path, PREVIOUS_REVISION)
    with engine.begin() as connection:
        _seed_legacy_rows(connection)
    engine.dispose()

    command.upgrade(_config(path), "head")
    engine = _engine(path)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()

    command.downgrade(_config(path), PREVIOUS_REVISION)
    engine = _engine(path)
    inspector = inspect(engine)
    assert NEW_TABLES.isdisjoint(inspector.get_table_names())
    for table in ("backtests", "screenings", "signal_batches"):
        assert "strategy_version_id" not in {item["name"] for item in inspector.get_columns(table)}
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id FROM backtests").scalar_one() == (
            "legacy-backtest"
        )
        assert connection.exec_driver_sql("SELECT id FROM screenings").scalar_one() == (
            "legacy-screening"
        )
        assert connection.exec_driver_sql("SELECT id FROM signal_batches").scalar_one() == (
            "legacy-batch"
        )
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()

    command.upgrade(_config(path), "head")
    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT strategy_version_id FROM backtests WHERE id='legacy-backtest'"
            ).scalar_one()
            is None
        )
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()


def test_promotion_identity_partial_index_survives_migration_cycle(tmp_path: Path) -> None:
    path = tmp_path / "promotion-index-cycle.sqlite3"
    engine = _upgrade(path)
    with engine.connect() as connection:
        index_sql = connection.execute(
            text(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND name='uq_backtest_scenarios_promotion_identity'"
            )
        ).scalar_one()
        assert "UNIQUE INDEX uq_backtest_scenarios_promotion_identity" in index_sql
        assert "(backtest_id, scenario) WHERE protocol = 'promotion'" in index_sql
    engine.dispose()

    command.downgrade(_config(path), PREVIOUS_REVISION)
    command.upgrade(_config(path), "head")
    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='index' "
                    "AND name='uq_backtest_scenarios_promotion_identity'"
                )
            ).scalar_one()
            == 1
        )
    engine.dispose()


def test_fresh_database_precreated_schema_also_downgrades_and_reupgrades(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fresh-cycle.sqlite3"
    engine = _upgrade(path)
    engine.dispose()

    command.downgrade(_config(path), PREVIOUS_REVISION)
    engine = _engine(path)
    assert NEW_TABLES.isdisjoint(inspect(engine).get_table_names())
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()

    command.upgrade(_config(path), "head")
    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT strategy_version_id FROM active_strategy WHERE mode='live'"
            ).scalar_one()
            == "strategy-price-baseline-v2"
        )
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()


def test_judge_attempt_authority_migration_and_runtime_bootstrap_are_in_parity(
    tmp_path: Path,
) -> None:
    def signatures(engine: Engine) -> dict[str, object]:
        inspector = inspect(engine)
        return {
            table: {
                "columns": tuple(
                    (item["name"], str(item["type"]), item["nullable"], item.get("primary_key"))
                    for item in inspector.get_columns(table)
                ),
                "primary_key": inspector.get_pk_constraint(table),
                "checks": tuple(
                    sorted(
                        (item["name"], str(item["sqltext"]))
                        for item in inspector.get_check_constraints(table)
                    )
                ),
                "uniques": tuple(
                    sorted(
                        (item["name"], tuple(item["column_names"]))
                        for item in inspector.get_unique_constraints(table)
                    )
                ),
                "foreign_keys": tuple(
                    sorted(
                        (
                            item["name"] or "",
                            tuple(item["constrained_columns"]),
                            item["referred_table"],
                            tuple(item["referred_columns"]),
                            item["options"].get("ondelete"),
                        )
                        for item in inspector.get_foreign_keys(table)
                    )
                ),
                "indexes": tuple(
                    sorted(
                        (item["name"], tuple(item["column_names"]), item["unique"])
                        for item in inspector.get_indexes(table)
                    )
                ),
            }
            for table in expected
        }

    expected = {"factor_judge_attempts", "factor_judge_attempt_completions"}
    path = tmp_path / "judge-authority-cycle.sqlite3"
    command.upgrade(_config(path), "20260817_0011")
    command.upgrade(_config(path), "head")
    engine = _engine(path)
    assert expected <= set(inspect(engine).get_table_names())
    migrated_schema = signatures(engine)
    with engine.connect() as connection:
        triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).all()
        }
        for table in expected:
            assert f"trg_{table}_update_immutable" in triggers
            assert f"trg_{table}_delete_immutable" in triggers
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()

    command.downgrade(_config(path), "20260817_0011")
    engine = _engine(path)
    assert expected.isdisjoint(inspect(engine).get_table_names())
    engine.dispose()
    command.upgrade(_config(path), "head")
    engine = _engine(path)
    assert expected <= set(inspect(engine).get_table_names())
    assert signatures(engine) == migrated_schema
    engine.dispose()

    runtime = Database.from_path(tmp_path / "runtime-judge-authority.sqlite3")
    runtime.initialize()
    assert expected <= set(inspect(runtime.engine).get_table_names())
    assert signatures(runtime.engine) == migrated_schema
    with runtime.engine.connect() as connection:
        runtime_triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).all()
        }
    for table in expected:
        assert f"trg_{table}_update_immutable" in runtime_triggers
        assert f"trg_{table}_delete_immutable" in runtime_triggers


def test_0013_runtime_authority_migration_and_runtime_bootstrap_are_in_exact_parity(
    tmp_path: Path,
) -> None:
    migrated = _upgrade(tmp_path / "migrated-runtime-authority.sqlite3")
    runtime = Database.from_path(tmp_path / "runtime-bootstrap-authority.sqlite3")
    runtime.initialize()
    audited = (
        "runs",
        "quant_research_runs",
        "research_context_snapshots",
        "factor_judge_attempt_failures",
        "agent_trial_attempts",
        "agent_trial_proposals",
        "agent_trial_attempt_completions",
        "autoquant_continuations",
        "autoquant_continuation_sessions",
        "factor_development_evaluations",
        "factor_candidate_locks",
        "factor_candidate_lock_completions",
    )
    with migrated.connect() as migrated_connection, runtime.engine.connect() as runtime_connection:
        for table in audited:
            migrated_schema, _ = _schema_and_rows(migrated_connection, table)
            runtime_schema, _ = _schema_and_rows(runtime_connection, table)
            assert migrated_schema == runtime_schema
    migrated.dispose()
    runtime.engine.dispose()


@pytest.mark.parametrize("damage", ["missing_trigger", "extra_trigger", "foreign_key"])
def test_production_startup_reuses_0013_exact_audit_and_fails_closed_unchanged(
    tmp_path: Path,
    damage: str,
) -> None:
    path = tmp_path / f"startup-audit-{damage}.sqlite3"
    database = Database.from_path(path)
    database.initialize()
    with database.engine.connect() as connection:
        if damage == "missing_trigger":
            connection.exec_driver_sql("DROP TRIGGER trg_autoquant_continuations_update_immutable")
        elif damage == "extra_trigger":
            connection.exec_driver_sql(
                "CREATE TRIGGER trg_autoquant_continuations_unapproved "
                "BEFORE INSERT ON autoquant_continuations BEGIN SELECT 1; END"
            )
        else:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.exec_driver_sql(
                "INSERT INTO autoquant_continuations "
                "(id,run_id,context_snapshot_id,round_offset,generation,workspace_relative,"
                "staging_relative,boundary_checksum,prepared_at) VALUES "
                "('orphan','missing-run','missing-context',0,1,'workspace','staging',"
                "'ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff',"
                "'2026-08-18')"
            )
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.commit()
        before = tuple(
            connection.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).all()
        )
    database.engine.dispose()

    restarted = Database.from_path(path)
    with pytest.raises(RuntimeError, match="current ORM parity|foreign key"):
        restarted.initialize()
    with restarted.engine.connect() as connection:
        after = tuple(
            connection.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).all()
        )
        assert after == before
    restarted.engine.dispose()


def test_precreated_schema_with_orphan_fails_before_seed_and_preserves_revision_and_user_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "precreated-orphan.sqlite3"
    engine = _precreate_current_0011_schema(path)
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.exec_driver_sql(
            "INSERT INTO backtests "
            "(id,snapshot_id,mode,strategy,parameters_json,metrics_json,checksum,created_at) "
            "VALUES ('orphan','missing-snapshot','live','price-baseline-v2','{}','{}',"
            "'orphan','2026-08-17')"
        )
        connection.commit()
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        before = _schema_and_rows(connection, "backtests")
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all()
    engine.dispose()

    with pytest.raises(RuntimeError, match="foreign key violations"):
        command.upgrade(_config(path), "head")

    engine = _engine(path)
    with engine.connect() as connection:
        assert _schema_and_rows(connection, "backtests") == before
        assert connection.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar_one() == (PREVIOUS_REVISION)
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM factor_versions").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM active_strategy").scalar_one() == 0
    engine.dispose()


@pytest.mark.parametrize("kind", ["table", "column"])
def test_unknown_preexisting_definition_fails_closed_without_changing_user_data(
    tmp_path: Path, kind: str
) -> None:
    path = tmp_path / f"unknown-{kind}.sqlite3"
    engine = _upgrade(path, PREVIOUS_REVISION)
    with engine.begin() as connection:
        _seed_legacy_rows(connection)
        if kind == "table":
            connection.exec_driver_sql(
                "CREATE TABLE factor_versions (id TEXT PRIMARY KEY, user_payload TEXT NOT NULL)"
            )
            connection.exec_driver_sql(
                "INSERT INTO factor_versions VALUES ('user-factor','keep-me')"
            )
            before = _schema_and_rows(connection, "factor_versions")
        else:
            connection.exec_driver_sql(
                "ALTER TABLE backtests ADD COLUMN strategy_version_id TEXT DEFAULT 'user-owned'"
            )
            before = _schema_and_rows(connection, "backtests")
    engine.dispose()

    with pytest.raises(RuntimeError, match="unsupported factor research schema"):
        command.upgrade(_config(path), "head")

    engine = _engine(path)
    with engine.connect() as connection:
        assert (
            _schema_and_rows(connection, "factor_versions" if kind == "table" else "backtests")
            == before
        )
        assert NEW_TABLES.intersection(inspect(connection).get_table_names()) == (
            {"factor_versions"} if kind == "table" else set()
        )
        assert connection.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar_one() == (PREVIOUS_REVISION)
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()
