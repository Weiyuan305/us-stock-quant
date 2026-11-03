from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_decision_risk_policy_upgrade_backfills_existing_profiles(tmp_path: Path) -> None:
    path = tmp_path / "decision-risk.sqlite3"
    migration = _config(path)
    command.upgrade(migration, "20260902_0028")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    now = "2026-09-02 00:00:00+00:00"
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO investment_accounts "
                "(id,name,currency,portfolio_id,activated_at,created_at) "
                "VALUES ('account-1','Primary','USD',NULL,:now,:now)"
            ),
            {"now": now},
        )
        connection.execute(
            text(
                "INSERT INTO execution_profiles "
                "(id,account_id,version,share_mode,quantity_increment,minimum_order_notional,"
                "cash_buffer_ratio,rebalance_band_ratio,fee_fixed,fee_rate,"
                "allow_unsettled_sale_proceeds,checksum,created_at) VALUES "
                "('profile-1','account-1',1,'whole','1','5','0.05','0.01','0','0',0,:checksum,:now)"
            ),
            {"checksum": "a" * 64, "now": now},
        )
    engine.dispose()

    command.upgrade(migration, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    columns = {item["name"] for item in inspect(engine).get_columns("execution_profiles")}
    assert {"single_trade_risk_ratio", "daily_loss_halt_ratio"} <= columns
    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT single_trade_risk_ratio,daily_loss_halt_ratio "
                "FROM execution_profiles WHERE id='profile-1'"
            )
        ).one() == ("0.02", "0.05")
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "20260905_0031"
        )
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()
