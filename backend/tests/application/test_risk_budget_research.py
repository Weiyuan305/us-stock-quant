from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.application.quant_research import QuantResearchService
from us_stock_quant.application.risk_budget_research import RiskBudgetResearchService
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef


@dataclass
class Data:
    frame: pd.DataFrame

    def active_snapshot(self, mode: DataMode) -> SnapshotRef:
        assert mode is DataMode.LIVE
        return SnapshotRef("live-snapshot-1", mode, date(2026, 8, 25), DataState.FRESH)

    def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, object]:
        assert (snapshot_id, mode) == ("live-snapshot-1", DataMode.LIVE)
        return {"snapshot_id": snapshot_id, "checksum": "a" * 64}

    def read_frame_for_snapshot(
        self, name: str, snapshot_id: str, mode: DataMode
    ) -> pd.DataFrame:
        assert (name, snapshot_id, mode) == ("bars", "live-snapshot-1", DataMode.LIVE)
        return self.frame.copy()


class Screenings:
    def latest(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {
            "id": "screening-1",
            "snapshot_id": "live-snapshot-1",
            "rows": [
                {"ticker": "AAPL", "sector": "Technology", "rank": 1},
                {"ticker": "MSFT", "sector": "Technology", "rank": 2},
                {"ticker": "COST", "sector": "Consumer", "rank": 3},
                {"ticker": "JPM", "sector": "Financials", "rank": 4},
            ],
        }


def _bars() -> pd.DataFrame:
    rng = np.random.default_rng(17)
    sessions = [date(2025, 8, 1) + timedelta(days=index) for index in range(270)]
    rows: list[dict[str, object]] = []
    for index, ticker in enumerate(("AAPL", "MSFT", "COST", "JPM"), start=1):
        returns = rng.normal(0.0003, 0.006 + index * 0.002, len(sessions))
        prices = 100 * np.cumprod(1 + returns)
        rows.extend(
            {
                "session": session,
                "ticker": ticker,
                "adjusted_close": float(price),
            }
            for session, price in zip(sessions, prices, strict=True)
        )
    return pd.DataFrame(rows)


def test_risk_budget_challenger_is_persisted_but_cannot_activate(tmp_path: Path) -> None:
    service = RiskBudgetResearchService(
        tmp_path,
        data=Data(_bars()),
        screenings=Screenings(),
        maximum_weight=0.40,
        maximum_sector_weight=0.65,
    )

    first = service.latest()
    second = service.latest()

    assert first == second
    assert first["state"] == "research_only"
    assert first["can_activate"] is False
    assert first["formal_strategy_changed"] is False
    assert first["input"]["observations"] == 252
    assert set(first["policies"]) == {
        "equal_weight",
        "inverse_volatility",
        "shrinkage_risk_budget",
    }
    constrained = first["policies"]["shrinkage_risk_budget"]
    assert sum(constrained["weights"].values()) == pytest.approx(1.0)
    assert max(constrained["weights"].values()) <= 0.40
    technology = constrained["weights"]["AAPL"] + constrained["weights"]["MSFT"]
    assert technology <= 0.65
    assert constrained["metrics"]["expected_volatility"] > 0
    assert constrained["metrics"]["turnover_vs_equal"] >= 0
    assert all(value == "not_run" for value in first["promotion_gates"].values())
    assert tuple(first["promotion_gates"]) == QuantResearchService.sizing_challenger_gates()
    artifact = tmp_path / "risk-budget" / f"{first['checksum']}.json"
    assert json.loads(artifact.read_text(encoding="utf-8")) == first


def test_risk_budget_challenger_rejects_non_point_in_time_screening(tmp_path: Path) -> None:
    class StaleScreenings(Screenings):
        def latest(self, mode: DataMode) -> dict[str, object]:
            value = super().latest(mode)
            value["snapshot_id"] = "other-snapshot"
            return value

    service = RiskBudgetResearchService(
        tmp_path, data=Data(_bars()), screenings=StaleScreenings()
    )

    with pytest.raises(ValueError, match="snapshot identity"):
        service.latest()
