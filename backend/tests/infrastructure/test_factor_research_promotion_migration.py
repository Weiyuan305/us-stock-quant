from __future__ import annotations

import json
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    StrategyFactor,
    StrategyRecipe,
    canonical_factor_id,
    canonical_strategy_content_checksum,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260814_0010"
HEAD_REVISION = "20260817_0011"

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
    "today_decisions": {"uq_today_decision_identity", "uq_today_decision_checksum"},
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
    "backtest_rejections": {"ck_backtest_rejection_action"},
    "strategy_version_events": {
        "ck_strategy_version_event_live",
        "ck_strategy_version_event_type",
    },
    "strategy_activations": {
        "ck_strategy_activation_live",
        "ck_strategy_activation_state",
    },
    "active_strategy": {"ck_active_strategy_live", "ck_active_strategy_lock_version"},
    "today_decisions": {"ck_today_decision_live"},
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
    },
}

APPEND_ONLY_TABLES = (
    "factor_versions",
    "factor_evaluations",
    "strategy_versions",
    "strategy_version_factors",
    "backtest_scenarios",
    "backtest_rejections",
    "strategy_version_events",
    "strategy_activations",
    "today_decisions",
)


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


def _seed_append_only_graph(connection: Connection) -> None:
    factor_id = connection.exec_driver_sql(
        "SELECT id FROM factor_versions ORDER BY id LIMIT 1"
    ).scalar_one()
    connection.exec_driver_sql(
        "INSERT INTO quant_research_runs "
        "(id,mode,question,max_rounds,include_trading_reports,state,current_node,completed_rounds,"
        "context_id,campaign_id,stop_reason,error_json,report_json,created_at,updated_at) VALUES "
        "('immutable-run','live','test',3,0,'succeeded','done',3,'immutable-context',NULL,NULL,"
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
        assert {item["name"] for item in inspector.get_indexes(table)} == expected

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
                    "parent_factor_version_id FROM factor_versions ORDER BY id"
                )
            )
            .mappings()
            .all()
        )
        assert len(factor_rows) == 2
        for row in factor_rows:
            recipe = FactorRecipe.from_json(
                {
                    "name": row["name"],
                    "family": row["family"],
                    "source_dependencies": json.loads(row["source_dependencies_json"]),
                    "expression": json.loads(row["expression_json"]),
                    "observation_policy": json.loads(row["observation_policy_json"]),
                    "expected_direction": row["expected_direction"],
                    "primary_horizon": row["primary_horizon"],
                    "parent_factor_version_id": row["parent_factor_version_id"],
                }
            )
            assert row["id"] == canonical_factor_id(recipe)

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
        recipe = StrategyRecipe.create(
            factors=tuple(
                StrategyFactor(link["factor_version_id"], link["weight"], link["direction"])
                for link in links
            ),
            target_size=strategy["target_size"],
            rebalance_rule=strategy["rebalance_rule"],
            hard_risk_policy_id=strategy["hard_risk_policy_id"],
        )

        assert strategy["parent_version_id"] is None
        assert strategy["created_by_run_id"] is None
        assert strategy["content_checksum"] == canonical_strategy_content_checksum(recipe)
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
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('today','new-snapshot','strategy-a','live','2026-08-17','{}','today',"
            "'2026-08-17')"
        )
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('today-duplicate','new-snapshot','strategy-a','live','2026-08-17','{}',"
            "'today-duplicate','2026-08-17')"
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

    with pytest.raises(RuntimeError, match="unsupported pre-existing factor research schema"):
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
