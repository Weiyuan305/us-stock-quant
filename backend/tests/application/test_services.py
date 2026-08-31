from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Barrier

import pandas as pd
import pytest
from sqlalchemy import select

from us_stock_quant.application.container import Container
from us_stock_quant.application.services import MarketService, ScreeningService
from us_stock_quant.domain.errors import ModeMismatchError, StaleDataError
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import ScreeningORM
from us_stock_quant.infrastructure.repositories import UnitOfWork


class _LiveScreeningData:
    def __init__(self, snapshot: SnapshotRef) -> None:
        self.snapshot = snapshot

    def active_snapshot(self, mode: DataMode | None = None) -> SnapshotRef:
        assert mode in {None, DataMode.LIVE}
        return self.snapshot

    def manifest(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {"metadata": {"exclusions": []}}


def _versioned_screening_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": f"T{index:03d}",
                "sector": f"Sector {index % 5}",
                "price": 50.0 + index,
                "median_dollar_volume_20d": 50_000_000.0,
                "valid_sessions": 300,
                "price_coverage": 1.0,
                "price_state": "fresh",
                "momentum_12_1": float(index + 1),
                "momentum_6_1": float(index + 1),
                "roe": None,
                "net_margin": None,
                "fcf_margin": None,
                "debt_to_equity": None,
                "earnings_yield": None,
                "fcf_yield": None,
                "volatility_63d": float(30 - index),
                "max_drawdown_252d": float(30 - index),
                "beta_252d": 1.0,
            }
            for index in range(25)
        ]
    )


def test_live_screening_persists_exact_active_strategy_without_relabeling_legacy(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    snapshot = SnapshotRef("live-screening", DataMode.LIVE, date(2026, 8, 17), DataState.FRESH)
    with UnitOfWork(database) as unit:
        unit.snapshots.add(snapshot, {}, "live-screening-checksum", active=True)
        unit.commit()
    service = ScreeningService(database, _LiveScreeningData(snapshot))  # type: ignore[arg-type]
    service._build_frame = lambda mode: _versioned_screening_frame()  # type: ignore[method-assign]

    result = service.create(DataMode.LIVE)

    assert result["strategy"] == "formal-versioned-v1"
    assert result["strategy_version_id"] == BASELINE_ID
    assert sum(row["status"] == "candidate" for row in result["rows"]) == 20
    with database.session_factory() as session:
        stored = session.scalar(select(ScreeningORM).where(ScreeningORM.id == result["id"]))
        assert stored is not None
        assert stored.strategy_version_id == BASELINE_ID
    assert service.latest(DataMode.LIVE)["id"] == result["id"]


def test_demo_seed_and_screening_are_deterministic_and_idempotent(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    first_snapshot = container.data.ensure_demo()
    second_snapshot = container.data.ensure_demo()
    first_screen = container.screenings.create(DataMode.DEMO)
    second_screen = container.screenings.create(DataMode.DEMO)

    assert first_snapshot == second_snapshot
    assert first_screen["id"] == second_screen["id"]
    assert first_screen["eligible_count"] >= 40
    assert sum(row["status"] == "candidate" for row in first_screen["rows"]) == 20


def test_market_overview_exposes_spy_realized_volatility_without_vix(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    try:
        container.data.ensure_demo()

        overview = MarketService(container.data).overview(DataMode.DEMO)

        assert "VIX" not in overview["indices"]
        assert set(overview["indices"]) == {
            "SPY",
            "QQQ",
            "SPY_RV20",
            "SPY_RV20_PERCENTILE",
            "TNX",
        }
        assert 0 <= overview["indices"]["SPY_RV20_PERCENTILE"] <= 1
        assert "vix" not in overview["regime"]["components"]
    finally:
        container.close()


def test_concurrent_screening_requests_converge_on_one_idempotent_result(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    container.data.ensure_demo()
    original = container.screenings._build_frame
    barrier = Barrier(2)

    def synchronized(mode: DataMode):
        barrier.wait()
        return original(mode)

    container.screenings._build_frame = synchronized  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(container.screenings.create, [DataMode.DEMO, DataMode.DEMO]))

    assert results[0]["id"] == results[1]["id"]


def test_stale_snapshot_cannot_generate_screening(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    container.data.ensure_demo()
    with container.unit_of_work() as unit:
        unit.snapshots.add(
            SnapshotRef("stale-1", DataMode.LIVE, date(2026, 7, 31), DataState.STALE),
            {"files": {}},
            "checksum",
            active=True,
        )
        unit.commit()

    with pytest.raises(StaleDataError):
        container.screenings.create(DataMode.LIVE)


def test_service_rejects_mode_mismatch(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    container.data.ensure_demo()

    with pytest.raises(ModeMismatchError):
        container.data.read_frame("bars", DataMode.LIVE)


def test_screening_liquidity_uses_observed_raw_close_not_adjusted_close(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    container.data.ensure_demo()
    bars = container.data.read_frame("bars", DataMode.DEMO).copy()
    ticker = str(bars.iloc[0]["ticker"])
    ticker_index = bars.index[bars["ticker"] == ticker]
    last_twenty = ticker_index[-20:]
    bars.loc[last_twenty, "close"] = 100.0
    bars.loc[last_twenty, "adjusted_close"] = 25.0
    bars.loc[last_twenty, "volume"] = 1_000_000
    original = container.data.read_frame

    def read_frame(name: str, mode: DataMode):
        return bars if name == "bars" else original(name, mode)

    container.data.read_frame = read_frame  # type: ignore[method-assign]

    frame = container.screenings._build_frame(DataMode.DEMO)
    row = frame.loc[frame["ticker"] == ticker].iloc[0]

    assert row["median_dollar_volume_20d"] == pytest.approx(100_000_000.0)


def test_price_baseline_v2_persists_cost_and_benchmark_evidence(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    try:
        container.data.ensure_demo()
        original = container.data.read_frame

        def read_without_fundamentals(name: str, mode: DataMode):
            if name == "fundamentals":
                raise AssertionError("price baseline must not read current fundamentals")
            return original(name, mode)

        container.data.read_frame = read_without_fundamentals  # type: ignore[method-assign]
        backtest_id = container.backtests.create(DataMode.DEMO)
        result = container.backtests.get(backtest_id)

        assert result is not None
        assert result["strategy"] == "price-baseline-v2"
        assert set(result["metrics"]["cost_sensitivity"]) == {"15", "30", "50"}
        assert set(result["metrics"]["benchmarks"]) == {"spy", "equal_weight"}
        evidence = container.research.strategy_evidence(DataMode.DEMO)
        assert evidence["backtest_id"] == backtest_id
        assert evidence["strategy"] == "price-baseline-v2"
        assert evidence["status"] == "research_only"
        assert "signal_outcomes" in {item["code"] for item in evidence["checks"]}
    finally:
        container.close()


def test_versioned_backtests_route_only_through_fixed_strategy_service(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    calls: list[tuple[str, str, str]] = []
    expected = object()

    def run(strategy_version_id: str, context_snapshot_id: str, *, protocol: str):
        calls.append((strategy_version_id, context_snapshot_id, protocol))
        return expected

    container.strategy_backtests.run = run  # type: ignore[method-assign]
    try:
        actual = container.backtests.create_versioned(
            "strategy-candidate",
            "context-1",
            protocol="promotion",
        )
    finally:
        container.close()

    assert actual is expected
    assert calls == [("strategy-candidate", "context-1", "promotion")]


def test_strategy_evidence_without_matching_backtest_is_unvalidated(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    try:
        snapshot = container.data.ensure_demo()

        evidence = container.research.strategy_evidence(DataMode.DEMO)

        assert evidence == {
            "strategy": "price-baseline-v2",
            "mode": "demo",
            "status": "unvalidated",
            "backtest_id": None,
            "snapshot_id": snapshot.id,
            "checks": [
                {
                    "code": "matching_backtest",
                    "state": "failed",
                    "message": "尚无匹配当前快照的价格策略 V2 回测。",
                }
            ],
            "limitations": ["需要先运行价格策略 V2 回测。"],
            "created_at": None,
        }
    finally:
        container.close()
