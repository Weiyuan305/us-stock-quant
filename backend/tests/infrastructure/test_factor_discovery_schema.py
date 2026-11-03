from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260902_0029"
HEAD_REVISION = "20260905_0031"
TABLES = {
    "factor_discovery_batches",
    "factor_discovery_candidates",
    "factor_discovery_events",
}


def _config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_factor_discovery_schema_upgrades_from_0029_and_is_immutable(
    tmp_path: Path,
) -> None:
    path = tmp_path / "factor-discovery.sqlite3"
    migration = _config(path)
    command.upgrade(migration, PREVIOUS_REVISION)
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)

    schema = inspect(engine)
    assert TABLES <= set(schema.get_table_names())
    assert {
        tuple(item["column_names"])
        for item in schema.get_unique_constraints("factor_discovery_events")
    } >= {("batch_id", "sequence"), ("checksum",)}
    assert {
        (tuple(item["constrained_columns"]), item["referred_table"], item["options"]["ondelete"])
        for item in schema.get_foreign_keys("factor_discovery_candidates")
    } >= {
        (("batch_id",), "factor_discovery_batches", "RESTRICT"),
        (("factor_version_id",), "factor_versions", "RESTRICT"),
        (("trial_attempt_id",), "agent_trial_attempts", "RESTRICT"),
    }

    now = "2026-09-03 00:00:00+00:00"
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO quant_research_runs "
                "(id,mode,question,max_rounds,include_trading_reports,state,current_node,"
                "completed_rounds,runtime_round_offset,formal_state,execution_fence,"
                "created_at,updated_at) VALUES "
                "('run-1','live','factor discovery',15,1,'running','context',0,0,'pending',0,"
                ":now,:now)"
            ),
            {"now": now},
        )
        connection.execute(
            text(
                "INSERT INTO research_context_snapshots "
                "(id,run_id,checksum,relative_path,manifest_json,created_at) VALUES "
                "('context-1','run-1',:checksum,'context-1','{}',:now)"
            ),
            {"now": now, "checksum": "a" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO factor_versions "
                "(id,name,family,source_dependencies_json,expression_json,"
                "observation_policy_json,expected_direction,primary_horizon,code_checksum,"
                "parent_factor_version_id,created_by_run_id,created_at) VALUES "
                "('factor-1','Momentum','momentum','[\"price_volume\"]','{}','{}',1,20,"
                ":sha,NULL,'run-1',:now)"
            ),
            {"sha": "e" * 64, "now": now},
        )
        connection.execute(
            text(
                "INSERT INTO agent_trial_attempts "
                "(id,run_id,context_snapshot_id,sequence,reservation_checksum,issued_at) VALUES "
                "('trial-1','run-1','context-1',1,:sha,:now)"
            ),
            {"sha": "f" * 64, "now": now},
        )
        connection.execute(
            text(
                "INSERT INTO factor_discovery_batches "
                "(id,template_id,template_checksum,context_snapshot_id,candidate_spec_json,"
                "candidate_spec_checksum,data_checksum,code_checksum,judge_policy_checksum,"
                "dependency_checksum,environment_checksum,preregistered_trial_count,"
                "idempotency_key,checksum,created_at) VALUES "
                "('batch-1','northstar-public-evidence-ten-v1',:sha,'context-1','[]',:sha,"
                ":sha,:sha,:sha,:sha,:sha,10,'idem-1',:sha,:now)"
            ),
            {"sha": "b" * 64, "now": now},
        )
        connection.execute(
            text(
                "INSERT INTO factor_discovery_candidates "
                "(id,batch_id,sequence,template_candidate_id,family,factor_version_id,"
                "recipe_checksum,trial_attempt_id,checksum,created_at) VALUES "
                "('candidate-1','batch-1',1,'momentum-12-1','momentum','factor-1',:recipe,"
                "'trial-1',:checksum,:now)"
            ),
            {"recipe": "1" * 64, "checksum": "2" * 64, "now": now},
        )
        connection.execute(
            text(
                "INSERT INTO factor_discovery_events "
                "(id,batch_id,candidate_id,sequence,event_type,from_state,to_state,payload_json,"
                "previous_checksum,checksum,created_at) VALUES "
                "('event-1','batch-1',NULL,1,'registered',NULL,'registered','{}',NULL,:sha,:now)"
            ),
            {"sha": "c" * 64, "now": now},
        )

    for table in sorted(TABLES):
        with pytest.raises(IntegrityError, match=f"{table} is immutable"):
            with engine.begin() as connection:
                connection.execute(text(f"UPDATE {table} SET id=id"))
        with pytest.raises(IntegrityError, match=f"{table} is immutable"):
            with engine.begin() as connection:
                connection.execute(text(f"DELETE FROM {table}"))
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == HEAD_REVISION
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()


def test_factor_discovery_schema_constraints_and_downgrade(tmp_path: Path) -> None:
    path = tmp_path / "factor-discovery-constraints.sqlite3"
    migration = _config(path)
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO factor_discovery_batches "
                    "(id,template_id,template_checksum,context_snapshot_id,candidate_spec_json,"
                    "candidate_spec_checksum,data_checksum,code_checksum,judge_policy_checksum,"
                    "dependency_checksum,environment_checksum,preregistered_trial_count,"
                    "idempotency_key,checksum,created_at) VALUES "
                    "('invalid','template',:sha,'missing','[]',:sha,:sha,:sha,:sha,:sha,:sha,"
                    "9,'idem-invalid',:sha,:now)"
                ),
                {"sha": "d" * 64, "now": "2026-09-03 00:00:00+00:00"},
            )
    engine.dispose()

    command.downgrade(migration, PREVIOUS_REVISION)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert not TABLES.intersection(inspect(connection).get_table_names())
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            PREVIOUS_REVISION
        )
    engine.dispose()
