from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pytest

from us_stock_quant.application.services import TodayDecisionService
from us_stock_quant.domain.errors import StaleDataError
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef

SNAPSHOT = SnapshotRef("live-2026-08-12", DataMode.LIVE, date(2026, 8, 12), DataState.FRESH)


class Data:
    def __init__(
        self,
        snapshots: list[SnapshotRef] | None = None,
        *,
        require_lock: bool = False,
    ) -> None:
        self.snapshots = list(snapshots or [SNAPSHOT, SNAPSHOT])
        self.calls = 0
        self.require_lock = require_lock
        self.lock_held = False

    @contextmanager
    def live_refresh_lock(self):  # type: ignore[no-untyped-def]
        assert not self.lock_held
        self.lock_held = True
        try:
            yield
        finally:
            self.lock_held = False

    def active_snapshot(self, _mode: DataMode) -> SnapshotRef:
        if self.require_lock:
            assert self.lock_held
        item = self.snapshots[min(self.calls, len(self.snapshots) - 1)]
        self.calls += 1
        return item

    def status(self, _mode: DataMode) -> dict[str, object]:
        return {
            "snapshot_id": SNAPSHOT.id,
            "mode": "live",
            "state": "fresh",
            "latest_session": "2026-08-12",
        }


class Market:
    def overview(self, _mode: DataMode) -> dict[str, object]:
        return {"snapshot_id": SNAPSHOT.id, "session": "2026-08-12", "regime": {}}


class Screenings:
    def latest(self, _mode: DataMode) -> dict[str, object]:
        return {
            "id": "screen-1",
            "snapshot_id": SNAPSHOT.id,
            "mode": "live",
            "session": "2026-08-12",
            "rows": [
                {"ticker": "AAPL", "rank": 2, "total_score": 71.2},
                {"ticker": "AMZN", "rank": 41, "total_score": 48.3},
                {"ticker": "JNJ", "rank": 1, "total_score": 75.0},
            ],
        }


class Portfolios:
    def __init__(self, portfolio: dict[str, object] | None) -> None:
        self.portfolio = portfolio

    def default(self, _mode: DataMode) -> dict[str, object] | None:
        return self.portfolio

    def analysis(self, _portfolio_id: str, *, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {
            "portfolio_id": "portfolio-1",
            "snapshot_id": SNAPSHOT.id,
            "mode": "live",
            "session": "2026-08-12",
            "positions": [
                {"ticker": "AAPL", "shares": 1, "reference_price": 302.25},
                {"ticker": "AMZN", "shares": 1, "reference_price": 267.28},
            ],
            "volatility": 0.18,
            "beta": 1.12,
            "maximum_drawdown": 0.13,
            "position_concentration": 0.55,
            "turnover": 0.4,
            "cash_weight": 0.0,
            "actions": [
                {"ticker": "AAPL", "action": "retain", "reason": "rank retained"},
                {"ticker": "AMZN", "action": "review", "reason": "outside target"},
                {"ticker": "JNJ", "action": "add", "reason": "target candidate"},
            ],
            "target_positions": [
                {
                    "ticker": "AAPL",
                    "rank": 2,
                    "score": 71.2,
                    "weight": 0.05,
                },
                {
                    "ticker": "JNJ",
                    "rank": 1,
                    "score": 75.0,
                    "weight": 0.05,
                },
            ],
        }


def service(data: Data, portfolio: dict[str, object] | None) -> TodayDecisionService:
    return TodayDecisionService(data, Market(), Screenings(), Portfolios(portfolio))  # type: ignore[arg-type]


def test_today_decision_uses_one_snapshot_and_real_portfolio_actions() -> None:
    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "positions": [
            {"ticker": "AAPL", "shares": 1},
            {"ticker": "AMZN", "shares": 1},
        ],
    }

    result = service(Data(), portfolio).get(DataMode.LIVE)

    assert result["snapshot_id"] == result["status"]["snapshot_id"]
    assert result["snapshot_id"] == result["market"]["snapshot_id"]
    assert result["snapshot_id"] == result["screening"]["snapshot_id"]
    assert result["portfolio"] == portfolio
    assert result["portfolio_summary"] == {
        "position_count": 2,
        "volatility": 0.18,
        "beta": 1.12,
        "maximum_drawdown": 0.13,
        "position_concentration": 0.55,
        "turnover": 0.4,
        "cash_weight": 0.0,
    }
    actions = {item["ticker"]: item for item in result["actions"]}
    assert actions["AAPL"] == {
        "ticker": "AAPL",
        "action": "retain",
        "reason": "rank retained",
        "rank": 2,
        "score": 71.2,
        "current_holding": True,
        "target_weight": 0.05,
    }
    assert actions["AMZN"]["current_holding"] is True
    assert actions["AMZN"]["target_weight"] is None
    assert actions["JNJ"]["current_holding"] is False


def test_today_decision_without_portfolio_returns_no_fake_actions() -> None:
    result = service(Data(), None).get(DataMode.LIVE)

    assert result["portfolio"] is None
    assert result["portfolio_summary"] is None
    assert result["actions"] == []


def test_today_decision_rejects_a_mixed_snapshot_after_two_attempts() -> None:
    changed = SnapshotRef(
        "live-2026-08-13",
        DataMode.LIVE,
        date(2026, 8, 13),
        DataState.FRESH,
    )
    data = Data([SNAPSHOT, changed, SNAPSHOT, changed])

    with pytest.raises(StaleDataError, match="changed while building today's decision"):
        service(data, None).get(DataMode.LIVE)

    assert data.calls == 4


def test_today_decision_defaults_to_live_mode() -> None:
    data = Data()

    service(data, None).get()

    assert data.calls == 2


def test_today_decision_holds_the_live_refresh_lock_for_the_complete_read() -> None:
    data = Data(require_lock=True)

    service(data, None).get(DataMode.LIVE)

    assert data.calls == 2
    assert data.lock_held is False
