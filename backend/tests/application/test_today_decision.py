from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from us_stock_quant.application.active_strategy import ActiveStrategyResolver
from us_stock_quant.application.holding_decisions import HoldingDecisionBuilder
from us_stock_quant.application.services import TodayDecisionService, jsonable
from us_stock_quant.domain.errors import StaleDataError
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import DataSnapshotORM, PortfolioORM
from us_stock_quant.infrastructure.repositories import ResearchUnitOfWork
from us_stock_quant.infrastructure.research_repositories import TodayDecisionRecord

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
                {
                    "ticker": "AAPL",
                    "sector": "Information Technology",
                    "reference_price": 302.25,
                    "rank": 2,
                    "total_score": 71.2,
                    "momentum_score": 79.0,
                    "quality_score": 78.0,
                    "value_score": 65.0,
                    "risk_score": 58.0,
                    "positive_drivers": ["动量 79", "质量 78"],
                    "risk_driver": "风险 58",
                },
                {
                    "ticker": "AMZN",
                    "sector": "Consumer Discretionary",
                    "reference_price": 267.28,
                    "rank": 41,
                    "total_score": 48.3,
                    "momentum_score": 59.0,
                    "quality_score": 45.0,
                    "value_score": 51.0,
                    "risk_score": 24.0,
                    "positive_drivers": ["动量 59", "估值 51"],
                    "risk_driver": "风险 24",
                },
                {
                    "ticker": "JNJ",
                    "sector": "Health Care",
                    "reference_price": 150.0,
                    "rank": 1,
                    "total_score": 75.0,
                    "momentum_score": 70.0,
                    "quality_score": 67.0,
                    "value_score": 77.0,
                    "risk_score": 82.0,
                    "positive_drivers": ["风险 82", "估值 77"],
                    "risk_driver": "质量 67",
                },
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
            "cash_balance_usd": (
                self.portfolio.get("cash_balance_usd") if self.portfolio is not None else None
            ),
            "snapshot_id": SNAPSHOT.id,
            "mode": "live",
            "session": "2026-08-12",
            "positions": [
                {
                    "ticker": "AAPL",
                    "shares": 1,
                    "cost_basis": 333.37,
                    "reference_price": 302.25,
                },
                {
                    "ticker": "AMZN",
                    "shares": 1,
                    "cost_basis": 247.54,
                    "reference_price": 267.28,
                },
            ],
            "weights": {"AAPL": 302.25 / 569.53, "AMZN": 267.28 / 569.53},
            "risk_contributions": {"AAPL": 0.11, "AMZN": 0.07},
            "volatility": 0.18,
            "beta": 1.12,
            "maximum_drawdown": 0.13,
            "position_concentration": 0.55,
            "turnover": 0.4,
            "cash_weight": 0.9,
            "target_model": {
                "target_size": 20,
                "position_weight": 0.05,
                "sector_limit": 5,
            },
            "actions": [
                {"ticker": "AAPL", "action": "retain", "reason": "rank retained"},
                {"ticker": "AMZN", "action": "review", "reason": "outside target"},
                {"ticker": "JNJ", "action": "add", "reason": "target candidate"},
                {"ticker": "CASH", "action": "cash", "reason": "target cash"},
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


class Capital:
    def __init__(self, *, ready: bool = True, checksum: str = "c" * 64) -> None:
        self.ready = ready
        self.checksum = checksum

    def latest(self, strategy_version_id: str | None = None) -> dict[str, object]:
        assert strategy_version_id == BASELINE_ID
        return {
            "state": "capital_reference_ready" if self.ready else "shadow_observing",
            "ready": self.ready,
            "checksum": self.checksum,
            "gates": [],
        }


def service(data: Data, portfolio: dict[str, object] | None) -> TodayDecisionService:
    return TodayDecisionService(data, Market(), Screenings(), Portfolios(portfolio))  # type: ignore[arg-type]


def test_today_decision_uses_one_snapshot_and_real_portfolio_actions() -> None:
    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": None,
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
        "portfolio_id": "portfolio-1",
        "position_count": 2,
        "cash_balance_usd": None,
        "holdings_value": pytest.approx(569.53),
        "account_value": pytest.approx(569.53),
        "volatility": 0.18,
        "beta": 1.12,
        "maximum_drawdown": 0.13,
        "position_concentration": 0.55,
        "turnover": 0.4,
        "cash_weight": 0.9,
    }
    actions = {item["ticker"]: item for item in result["actions"]}
    assert actions["AAPL"]["action"] == "reduce"
    assert actions["AAPL"]["side"] == "sell"
    assert actions["AAPL"]["current_shares"] == 1
    assert actions["AAPL"]["current_price"] == 302.25
    assert actions["AAPL"]["current_value"] == pytest.approx(302.25)
    assert actions["AAPL"]["current_weight"] == pytest.approx(302.25 / 569.53)
    assert actions["AAPL"]["target_weight"] == 0.05
    assert actions["AAPL"]["target_value"] == pytest.approx(28.4765)
    assert actions["AAPL"]["target_shares"] == pytest.approx(28.4765 / 302.25)
    assert actions["AAPL"]["share_delta"] == pytest.approx(28.4765 / 302.25 - 1)
    assert actions["AAPL"]["dollar_delta"] == pytest.approx(28.4765 - 302.25)
    assert actions["AAPL"]["weight_delta"] == pytest.approx(0.05 - 302.25 / 569.53)
    assert actions["AAPL"]["unrealized_return"] == pytest.approx(302.25 / 333.37 - 1)
    assert actions["AAPL"]["risk_share"] == pytest.approx(0.11 / 0.18)
    assert actions["AAPL"]["positive_drivers"] == ["动量 79", "质量 78"]
    assert actions["AAPL"]["risk_driver"] == "风险 58"

    assert actions["AMZN"]["action"] == "exit"
    assert actions["AMZN"]["side"] == "sell"
    assert actions["AMZN"]["target_weight"] == 0
    assert actions["AMZN"]["target_shares"] == 0
    assert actions["AMZN"]["share_delta"] == -1
    assert actions["AMZN"]["dollar_delta"] == pytest.approx(-267.28)

    assert actions["JNJ"]["action"] == "initiate"
    assert actions["JNJ"]["side"] == "buy"
    assert actions["JNJ"]["current_shares"] == 0
    assert actions["JNJ"]["target_shares"] == pytest.approx(28.4765 / 150)
    assert actions["JNJ"]["dollar_delta"] == pytest.approx(28.4765)

    assert result["rebalance"] == {
        "portfolio_value": pytest.approx(569.53),
        "holdings_value": pytest.approx(569.53),
        "cash_balance_usd": None,
        "cash_used_for_planning": 0.0,
        "account_value": pytest.approx(569.53),
        "target_cash_value": pytest.approx(512.577),
        "projected_cash_after": pytest.approx(512.577),
        "balance_basis": "holdings_only",
        "price_session": "2026-08-12",
        "price_basis": "latest_adjusted_close",
        "fractional_shares": True,
        "weight_tolerance": 0.005,
        "target_position_count": 20,
        "target_position_weight": 0.05,
        "sector_position_limit": 5,
        "recommended_buy_value": pytest.approx(28.4765),
        "recommended_sell_value": pytest.approx(273.7735 + 267.28),
    }


def test_today_decision_uses_provided_cash_for_account_allocation() -> None:
    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": 430.47,
        "positions": [
            {"ticker": "AAPL", "shares": 1},
            {"ticker": "AMZN", "shares": 1},
        ],
    }

    result = service(Data(), portfolio).get(DataMode.LIVE)
    actions = {item["ticker"]: item for item in result["actions"]}

    assert actions["AAPL"]["current_weight"] == pytest.approx(0.30225)
    assert actions["AAPL"]["target_value"] == pytest.approx(50.0)
    assert actions["AAPL"]["target_shares"] == pytest.approx(50.0 / 302.25)
    assert actions["AAPL"]["dollar_delta"] == pytest.approx(50.0 - 302.25)
    assert actions["AMZN"]["current_weight"] == pytest.approx(0.26728)
    assert actions["JNJ"]["target_value"] == pytest.approx(50.0)
    assert "CASH" not in actions
    assert result["rebalance"] == {
        "portfolio_value": pytest.approx(569.53),
        "holdings_value": pytest.approx(569.53),
        "cash_balance_usd": 430.47,
        "cash_used_for_planning": 430.47,
        "account_value": pytest.approx(1000.0),
        "target_cash_value": pytest.approx(900.0),
        "projected_cash_after": pytest.approx(900.0),
        "balance_basis": "provided_cash",
        "price_session": "2026-08-12",
        "price_basis": "latest_adjusted_close",
        "fractional_shares": True,
        "weight_tolerance": 0.005,
        "target_position_count": 20,
        "target_position_weight": 0.05,
        "sector_position_limit": 5,
        "recommended_buy_value": pytest.approx(50.0),
        "recommended_sell_value": pytest.approx(252.25 + 267.28),
    }
    available_buying_power = (
        result["rebalance"]["cash_used_for_planning"]
        + result["rebalance"]["recommended_sell_value"]
        - result["rebalance"]["target_cash_value"]
    )
    assert result["rebalance"]["recommended_buy_value"] <= available_buying_power + 0.01


def test_overlay_review_never_becomes_a_zero_weight_exit() -> None:
    analysis = Portfolios({"cash_balance_usd": None}).analysis("portfolio-1", mode=DataMode.LIVE)
    analysis["positions"] = [
        {
            "ticker": "INTC",
            "shares": 10,
            "cost_basis": 22,
            "reference_price": 25,
            "analysis_origin": "holding_overlay",
            "sync_state": "ready",
            "factor_evidence": {
                "eligible": False,
                "factor_coverage": 0.6,
                "shadow_score": None,
                "shadow_rank": None,
                "group_scores": {
                    "momentum": 62.0,
                    "quality": None,
                    "value": 48.0,
                    "risk": 71.0,
                },
                "reason_codes": ["low_factor_coverage"],
            },
            "data_coverage": {"sessions": 253, "last_session": "2026-08-12"},
        }
    ]
    analysis["actions"] = [
        {"ticker": "INTC", "action": "review", "reason": "insufficient evidence"}
    ]
    analysis["target_positions"] = []
    analysis["risk_contributions"] = {"INTC": 0.1}

    actions = TodayDecisionService._actions({"rows": []}, analysis)

    assert len(actions) == 1
    action = actions[0]
    assert action["ticker"] == "INTC"
    assert action["action"] == "review"
    assert action["side"] == "hold"
    assert action["current_value"] == 250.0
    assert action["current_weight"] == 1.0
    assert action["analysis_origin"] == "holding_overlay"
    assert action["factor_coverage"] == 0.6
    assert action["reason_codes"] == ["low_factor_coverage"]
    assert action["positive_drivers"] == ["风险 71", "动量 62"]
    assert action["risk_driver"] == "估值 48"
    assert action["factor_details"] == {
        "group_scores": {
            "momentum": 62.0,
            "quality": None,
            "value": 48.0,
            "risk": 71.0,
        },
        "reason_codes": ["low_factor_coverage"],
    }
    assert action["reference_session"] == "2026-08-12"
    for field in (
        "target_shares",
        "share_delta",
        "target_value",
        "dollar_delta",
        "target_weight",
        "weight_delta",
    ):
        assert action[field] is None

    official, holds = TodayDecisionService._v2_actions(
        SNAPSHOT,
        BASELINE_ID,
        {"rows": []},
        actions,
        {"checksum": "c" * 64},
    )
    assert holds == []
    assert official[0]["factor_details"] == action["factor_details"]


def test_pending_overlay_is_visible_in_today_unavailable_positions() -> None:
    class PendingPortfolios(Portfolios):
        def analysis(self, portfolio_id: str, *, mode: DataMode) -> dict[str, object]:
            result = super().analysis(portfolio_id, mode=mode)
            result["unavailable_positions"] = [
                {
                    "ticker": "INTC",
                    "sync_state": "running",
                    "reason_code": "holding_data_pending",
                }
            ]
            return result

    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": None,
        "positions": [{"ticker": "AAPL", "shares": 1}],
    }
    today = TodayDecisionService(
        Data(),
        Market(),
        Screenings(),
        PendingPortfolios(portfolio),
    )  # type: ignore[arg-type]

    result = today.get(DataMode.LIVE)

    assert result["unavailable_positions"] == [
        {
            "ticker": "INTC",
            "sync_state": "running",
            "reason_code": "holding_data_pending",
        }
    ]


def test_explicit_zero_uses_provided_cash_basis_without_changing_amounts() -> None:
    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": 0.0,
        "positions": [
            {"ticker": "AAPL", "shares": 1},
            {"ticker": "AMZN", "shares": 1},
        ],
    }

    result = service(Data(), portfolio).get(DataMode.LIVE)

    assert result["rebalance"]["balance_basis"] == "provided_cash"
    assert result["rebalance"]["cash_balance_usd"] == 0.0
    assert result["rebalance"]["account_value"] == pytest.approx(569.53)
    assert result["rebalance"]["recommended_buy_value"] == pytest.approx(28.4765)


def test_today_decision_rejects_target_weights_above_one() -> None:
    class BrokenPortfolios(Portfolios):
        def analysis(self, portfolio_id: str, *, mode: DataMode) -> dict[str, object]:
            result = super().analysis(portfolio_id, mode=mode)
            result["cash_weight"] = 0.91
            return result

    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": 100.0,
        "positions": [{"ticker": "AAPL", "shares": 1}],
    }
    today = TodayDecisionService(
        Data(),
        Market(),
        Screenings(),
        BrokenPortfolios(portfolio),
    )  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="target portfolio weights exceed 100%"):
        today.get(DataMode.LIVE)


def test_today_decision_without_portfolio_returns_no_fake_actions() -> None:
    result = service(Data(), None).get(DataMode.LIVE)

    assert result["portfolio"] is None
    assert result["portfolio_summary"] is None
    assert result["rebalance"] is None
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


def test_today_without_portfolio_does_not_publish_a_personalized_decision(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "today.sqlite3")
    database.initialize()
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id=SNAPSHOT.id,
                mode="live",
                state="fresh",
                latest_session=SNAPSHOT.latest_session,
                manifest_json={},
                checksum="today-snapshot-checksum",
                active=True,
                created_at=datetime(2026, 8, 12, tzinfo=UTC),
            )
        )

    class VersionedScreenings(Screenings):
        def latest(self, mode: DataMode) -> dict[str, object]:
            result = super().latest(mode)
            result["strategy_version_id"] = BASELINE_ID
            return result

    today = TodayDecisionService(
        Data(),
        Market(),
        VersionedScreenings(),
        Portfolios(None),
        database=database,
        active_strategies=ActiveStrategyResolver(database),
    )  # type: ignore[arg-type]

    first = today.get(DataMode.LIVE)
    second = today.get(DataMode.LIVE)
    assert first["strategy_version_id"] == BASELINE_ID
    assert first["decision_id"] is None
    assert second["decision_id"] is None
    assert first["actions"] == []
    assert first["holds"] == []


def _personalized_today(
    tmp_path: Path,
    *,
    capital_ready: bool = True,
    database_name: str = "personalized-today.sqlite3",
):  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / database_name)
    database.initialize()
    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": 430.47,
        "positions": [
            {"ticker": "AAPL", "shares": 1, "cost_basis": 333.37},
            {"ticker": "AMZN", "shares": 1, "cost_basis": 247.54},
        ],
    }
    with database.session_factory.begin() as session:
        session.add_all(
            [
                DataSnapshotORM(
                    id=SNAPSHOT.id,
                    mode="live",
                    state="fresh",
                    latest_session=SNAPSHOT.latest_session,
                    manifest_json={},
                    checksum="today-snapshot-checksum",
                    active=True,
                    created_at=datetime(2026, 8, 12, tzinfo=UTC),
                ),
                PortfolioORM(
                    id="portfolio-1",
                    name="我的组合",
                    mode="live",
                    cash_balance_cents=43_047,
                    created_at=datetime(2026, 8, 12, tzinfo=UTC),
                    updated_at=datetime(2026, 8, 12, tzinfo=UTC),
                ),
            ]
        )

    class VersionedScreenings(Screenings):
        def latest(self, mode: DataMode) -> dict[str, object]:
            result = super().latest(mode)
            result["strategy_version_id"] = BASELINE_ID
            return result

    class VersionedPortfolios(Portfolios):
        def analysis(self, portfolio_id: str, *, mode: DataMode) -> dict[str, object]:
            result = super().analysis(portfolio_id, mode=mode)
            result["strategy_version_id"] = BASELINE_ID
            return result

    portfolios = VersionedPortfolios(portfolio)
    today = TodayDecisionService(
        Data(),
        Market(),
        VersionedScreenings(),
        portfolios,
        database=database,
        active_strategies=ActiveStrategyResolver(database),
        capital_reference=Capital(ready=capital_ready),
    )  # type: ignore[arg-type]
    return today, database, portfolios


def test_today_persists_the_same_full_personalized_actions_it_returns(tmp_path: Path) -> None:
    today, _, _ = _personalized_today(tmp_path)

    result = today.get(DataMode.LIVE)
    historical = today.historical(result["decision_id"])

    assert result["portfolio_checksum"]
    assert result["capital_evidence"] == {
        "state": "capital_reference_ready",
        "checksum": "c" * 64,
        "limitations": [],
        "kelly_cap": None,
    }
    assert historical is not None
    assert historical["schema_version"] == 2
    assert historical["portfolio_checksum"] == result["portfolio_checksum"]
    assert historical["decision"]["actions"] == result["actions"] + result["holds"]


def test_existing_pre_factor_decision_remains_usable_until_the_next_snapshot(
    tmp_path: Path,
) -> None:
    current, current_database, _ = _personalized_today(
        tmp_path,
        database_name="current-factor-decision.sqlite3",
    )
    current_result = current.get(DataMode.LIVE)
    with ResearchUnitOfWork(current_database) as unit:
        current_record = unit.today_decisions.get(str(current_result["decision_id"]))
    assert current_record is not None
    old_decision = jsonable(current_record.decision_json)
    for action in old_decision["actions"]:
        action.pop("factor_details")
    old_payload = {
        "schema_version": 2,
        "snapshot_id": current_record.snapshot_id,
        "strategy_version_id": current_record.strategy_version_id,
        "portfolio_id": current_record.portfolio_id,
        "portfolio_checksum": current_record.portfolio_checksum,
        "capital_evidence_checksum": current_record.capital_evidence_checksum,
        "session": current_record.session,
        "decision_json": old_decision,
    }
    old_checksum = canonical_checksum(old_payload)
    old_record = TodayDecisionRecord(
        id=f"today-v2-{old_checksum[:24]}",
        snapshot_id=current_record.snapshot_id,
        strategy_version_id=current_record.strategy_version_id,
        mode=current_record.mode,
        session=current_record.session,
        decision_json=old_decision,
        checksum=old_checksum,
        created_at=current_record.created_at,
        schema_version=2,
        portfolio_id=current_record.portfolio_id,
        portfolio_checksum=current_record.portfolio_checksum,
        capital_evidence_checksum=current_record.capital_evidence_checksum,
    )

    legacy, legacy_database, _ = _personalized_today(
        tmp_path,
        database_name="legacy-factor-decision.sqlite3",
    )
    with ResearchUnitOfWork(legacy_database) as unit:
        unit.today_decisions.add(old_record)
        unit.commit()

    result = legacy.get(DataMode.LIVE)

    assert result["decision_id"] == old_record.id
    assert all("factor_details" not in item for item in result["actions"] + result["holds"])


def test_changed_cash_creates_a_new_decision_on_the_same_snapshot(tmp_path: Path) -> None:
    today, database, portfolios = _personalized_today(tmp_path)
    first = today.get(DataMode.LIVE)
    assert portfolios.portfolio is not None
    portfolios.portfolio["cash_balance_usd"] = 1_000.0
    with database.session_factory.begin() as session:
        row = session.get(PortfolioORM, "portfolio-1")
        assert row is not None
        row.cash_balance_cents = 100_000
        row.updated_at = datetime(2026, 8, 12, 1, tzinfo=UTC)

    second = today.get(DataMode.LIVE)

    assert second["snapshot_id"] == first["snapshot_id"]
    assert second["decision_id"] != first["decision_id"]
    assert second["portfolio_checksum"] != first["portfolio_checksum"]
    assert today.historical(first["decision_id"])["decision_id"] == first["decision_id"]


def test_shadow_observation_preserves_the_single_manual_research_recommendation(
    tmp_path: Path,
) -> None:
    today, _, _ = _personalized_today(tmp_path, capital_ready=False)

    result = today.get(DataMode.LIVE)

    assert result["capital_evidence"]["state"] == "shadow_observing"
    assert {action["ticker"]: action["action"] for action in result["actions"]} == {
        "AMZN": "exit",
        "AAPL": "reduce",
        "JNJ": "initiate",
    }
    assert all(action["side"] in {"buy", "sell"} for action in result["actions"])
    assert all(action["target_shares"] is not None for action in result["actions"])


def test_today_decision_holds_the_live_refresh_lock_for_the_complete_read() -> None:
    data = Data(require_lock=True)

    service(data, None).get(DataMode.LIVE)

    assert data.calls == 2
    assert data.lock_held is False


def test_today_decision_does_not_turn_a_hold_tolerance_into_a_small_order() -> None:
    screening = {
        "rows": [
            {
                "ticker": "AAPL",
                "sector": "Information Technology",
                "reference_price": 49.0,
                "rank": 1,
                "total_score": 80.0,
                "positive_drivers": ["质量 80"],
                "risk_driver": "风险 60",
            }
        ]
    }
    analysis = {
        "session": "2026-08-12",
        "positions": [
            {"ticker": "AAPL", "shares": 1.0, "reference_price": 49.0},
            {"ticker": "OTHER", "shares": 951.0, "reference_price": 1.0},
        ],
        "weights": {"AAPL": 0.049, "OTHER": 0.951},
        "volatility": 0.2,
        "risk_contributions": {"AAPL": 0.01, "OTHER": 0.19},
        "actions": [{"ticker": "AAPL", "action": "retain", "reason": "retained"}],
        "target_positions": [
            {
                "ticker": "AAPL",
                "sector": "Information Technology",
                "weight": 0.05,
                "rank": 1,
                "score": 80.0,
            }
        ],
        "cash_weight": 0.0,
        "target_model": {"target_size": 20, "position_weight": 0.05, "sector_limit": 5},
    }

    actions = TodayDecisionService._actions(screening, analysis)
    rebalance = TodayDecisionService._rebalance(analysis, actions)

    assert actions[0]["action"] == "hold"
    assert actions[0]["side"] == "hold"
    assert actions[0]["dollar_delta"] == pytest.approx(1.0)
    assert rebalance["recommended_buy_value"] == 0
    assert rebalance["recommended_sell_value"] == 0


def test_base_universe_actions_bind_real_news_evidence_state() -> None:
    class NewsRepository:
        def __init__(self) -> None:
            self.tickers: list[str] = []

        def recent_ticker_evidence(self, ticker, *, mode, limit):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            assert limit == 3
            self.tickers.append(ticker)
            return ()

    repository = NewsRepository()
    analysis = Portfolios({"cash_balance_usd": 430.47}).analysis(
        "portfolio-1",
        mode=DataMode.LIVE,
    )
    screening = Screenings().latest(DataMode.LIVE)

    actions = TodayDecisionService._actions(
        screening,
        analysis,
        HoldingDecisionBuilder(repository),
    )
    official, holds = TodayDecisionService._v2_actions(
        SNAPSHOT,
        BASELINE_ID,
        screening,
        actions,
        {"checksum": "c" * 64},
    )

    assert set(repository.tickers) == {
        str(item["ticker"]) for item in actions if item["ticker"] != "CASH"
    }
    assert all(
        item["evidence"]["news_state"] == "available"  # type: ignore[index]
        for item in [*official, *holds]
    )

    unavailable_actions = TodayDecisionService._actions(
        screening,
        analysis,
        HoldingDecisionBuilder(),
    )
    unavailable_official, unavailable_holds = TodayDecisionService._v2_actions(
        SNAPSHOT,
        BASELINE_ID,
        screening,
        unavailable_actions,
        {"checksum": "c" * 64},
    )
    summary = TodayDecisionService._portfolio_summary(analysis)
    rebalance = TodayDecisionService._record_rebalance(
        TodayDecisionService._rebalance(analysis, actions)
    )
    existing = TodayDecisionService.build_personalized_decision_record(
        SNAPSHOT,
        BASELINE_ID,
        "portfolio-1",
        "a" * 64,
        "c" * 64,
        summary,
        rebalance,
        unavailable_official,
        unavailable_holds,
    )
    candidate = TodayDecisionService.build_personalized_decision_record(
        SNAPSHOT,
        BASELINE_ID,
        "portfolio-1",
        "a" * 64,
        "c" * 64,
        summary,
        rebalance,
        official,
        holds,
    )
    assert TodayDecisionService._is_factor_evidence_upgrade(existing, candidate)


def test_today_actions_load_news_evidence_for_all_tickers_in_one_batch() -> None:
    class NewsRepository:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        def recent_ticker_evidence_batch(self, tickers, *, mode, limit):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            assert limit == 3
            normalized = tuple(tickers)
            self.calls.append(normalized)
            return {ticker: () for ticker in normalized}

        def recent_ticker_evidence(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise AssertionError("today decision must not query news one ticker at a time")

    repository = NewsRepository()
    analysis = Portfolios({"cash_balance_usd": 430.47}).analysis(
        "portfolio-1",
        mode=DataMode.LIVE,
    )
    screening = Screenings().latest(DataMode.LIVE)

    actions = TodayDecisionService._actions(
        screening,
        analysis,
        HoldingDecisionBuilder(repository),
    )

    expected = tuple(sorted(str(item["ticker"]) for item in actions if item["ticker"] != "CASH"))
    assert repository.calls == [expected]
