from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Barrier

import pytest

from us_stock_quant.application.container import Container
from us_stock_quant.domain.errors import ModeMismatchError, StaleDataError
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef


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
