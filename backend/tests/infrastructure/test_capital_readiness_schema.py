from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.infrastructure.capital_readiness_schema_v0015 import (
    TABLES,
    assert_capital_readiness_schema_v0015,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    DataLicenseAttestationORM,
    QlibValidationRunORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_0015_upgrade_downgrade_and_runtime_exact_audit(tmp_path: Path) -> None:
    path = tmp_path / "capital.sqlite3"
    migration = _config(path)
    command.upgrade(migration, "20260819_0014")
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert TABLES <= set(inspect(engine).get_table_names())
    with engine.connect() as connection:
        assert assert_capital_readiness_schema_v0015(connection, require_triggers=True) == "current"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "20260905_0031"
        )
    engine.dispose()

    command.downgrade(migration, "20260819_0014")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert not TABLES.intersection(inspect(engine).get_table_names())
    engine.dispose()

    command.upgrade(migration, "head")
    Database.from_path(path).initialize()


def test_0015_records_are_append_only(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "immutable.sqlite3")
    database.initialize()
    now = datetime(2026, 8, 20, 12, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="run-capital-1",
                mode="live",
                question="Validate capital reference evidence",
                max_rounds=3,
                include_trading_reports=False,
                state="succeeded",
                current_node="completed",
                completed_rounds=3,
                runtime_round_offset=3,
                formal_state="completed",
                execution_owner_id=None,
                execution_fence=0,
                context_id="context-capital-1",
                campaign_id="campaign-capital-1",
                stop_reason=None,
                error_json=None,
                report_json={"conclusion": "completed", "shadow_strategy_id": None},
                formal_factor_version_ids_json=[],
                formal_evaluation_ids_json=[],
                formal_strategy_version_id=BASELINE_ID,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-capital-1",
                run_id="run-capital-1",
                checksum="a" * 64,
                relative_path="authorities/run-capital-1/context/manifest.json",
                manifest_json={"schema_version": 1},
                created_at=now,
            )
        )
        session.flush()
        session.add(
            QlibValidationRunORM(
                id="qlib-capital-1",
                strategy_version_id=BASELINE_ID,
                context_snapshot_id="context-capital-1",
                feature_family="qlib-alpha158-v1",
                request_checksum="b" * 64,
                status="unavailable",
                reason_code="authoritative_vwap_unavailable",
                qlib_version=None,
                seed_count=0,
                result_json={"status": "unavailable"},
                artifact_manifest_json={},
                result_checksum="c" * 64,
                created_at=now,
            )
        )
        session.add(
            DataLicenseAttestationORM(
                id="d" * 64,
                provider="market-data",
                usage_scope="private_research",
                terms_url="https://licenses.example/market-data",
                document_checksum="e" * 64,
                private_research_permitted=True,
                source="user_attested",
                checksum="d" * 64,
                expires_at=datetime(2027, 8, 20, 12, tzinfo=UTC),
                created_at=now,
            )
        )

    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE qlib_validation_runs SET seed_count=20 WHERE id='qlib-capital-1'")
        )
    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE data_license_attestations SET provider='forged' WHERE id=:id"),
            {"id": "d" * 64},
        )


def test_runtime_rejects_partial_or_modified_0015_schema(tmp_path: Path) -> None:
    partial_path = tmp_path / "partial.sqlite3"
    partial = Database.from_path(partial_path)
    partial.initialize()
    with partial.engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE capital_readiness_assessments")
    with pytest.raises(RuntimeError, match="partial"):
        Database.from_path(partial_path).initialize()

    modified_path = tmp_path / "modified.sqlite3"
    modified = Database.from_path(modified_path)
    modified.initialize()
    with modified.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_execution_observations_update_immutable")
        connection.exec_driver_sql(
            "CREATE TRIGGER trg_execution_observations_update_immutable "
            "BEFORE UPDATE ON execution_observations BEGIN SELECT 1; END"
        )
    with pytest.raises(RuntimeError, match="trigger"):
        Database.from_path(modified_path).initialize()

    extra_index_path = tmp_path / "extra-index.sqlite3"
    extra_index = Database.from_path(extra_index_path)
    extra_index.initialize()
    with extra_index.engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX hostile_qlib_status ON qlib_validation_runs(status)"
        )
    with pytest.raises(RuntimeError, match="indexes"):
        Database.from_path(extra_index_path).initialize()
