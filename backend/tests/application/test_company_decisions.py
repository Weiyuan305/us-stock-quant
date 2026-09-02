from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from us_stock_quant.application.company_decisions import CompanyDecisionService
from us_stock_quant.application.services import TodayDecisionService
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import DataSnapshotORM, PortfolioORM
from us_stock_quant.infrastructure.repositories import ResearchUnitOfWork

SNAPSHOT = SnapshotRef(
    "company-decision-snapshot",
    DataMode.LIVE,
    date(2026, 8, 20),
    DataState.FRESH,
)
CAPITAL = "c" * 64


class Portfolios:
    def __init__(self) -> None:
        self.portfolio = {
            "id": "portfolio-company",
            "name": "我的组合",
            "mode": "live",
            "cash_balance_usd": 1_000.0,
            "positions": [{"ticker": "AAPL", "shares": 20.0, "cost_basis": 150.0}],
        }

    def default(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return self.portfolio


class Stocks:
    def detail(self, ticker: str, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {
            "ticker": ticker,
            "name": "Apple Inc.",
            "sector": "Technology",
            "session": "2026-08-20",
            "price": 190.0,
            "change": 0.01,
            "screening": {"rank": 3, "total_score": 0.72},
        }


def _action(
    *,
    action: str = "reduce",
    target_weight: float = 0.228,
    capital_checksum: str = CAPITAL,
    include_factor_details: bool = True,
) -> dict[str, object]:
    side = "sell" if action in {"reduce", "exit"} else "hold"
    result = {
        "ticker": "AAPL",
        "company_name": "Apple Inc.",
        "action": action,
        "side": side,
        "reason_code": "target_rebalance",
        "reason": "当前权重高于正式策略目标，建议降低仓位。",
        "rank": 3,
        "score": 0.72,
        "coverage": 0.95,
        "current_holding": True,
        "sector": "Technology",
        "current_shares": 20.0,
        "target_shares": 12.0,
        "share_delta": -8.0,
        "current_price": 190.0,
        "current_value": 3_800.0,
        "target_value": 2_280.0,
        "dollar_delta": -1_520.0,
        "current_weight": 0.38,
        "target_weight": target_weight,
        "weight_delta": target_weight - 0.38,
        "cost_basis": 150.0,
        "unrealized_return": 190.0 / 150.0 - 1,
        "risk_share": 0.31,
        "price_session": "2026-08-20",
        "price_source": "latest_adjusted_close",
        "positive_drivers": ["盈利质量", "价格动量"],
        "risk_driver": "持仓集中度偏高",
        "overlay_state": "base",
        "evidence": {
            "snapshot_id": SNAPSHOT.id,
            "strategy_version_id": BASELINE_ID,
            "capital_evidence_checksum": capital_checksum,
            "news_state": "available",
            "ai_state": "partial",
        },
    }
    if include_factor_details:
        result["factor_details"] = {
            "group_scores": {
                "momentum": 80.0,
                "quality": 85.0,
                "value": 55.0,
                "risk": 70.0,
            },
            "reason_codes": [],
        }
    return result


def _record(
    portfolios: Portfolios,
    *,
    offset: int = 0,
    action: str = "reduce",
    capital_checksum: str = CAPITAL,
    include_factor_details: bool = True,
):
    portfolio_checksum = TodayDecisionService._portfolio_checksum(portfolios.portfolio)
    return TodayDecisionService.build_personalized_decision_record(
        SNAPSHOT,
        BASELINE_ID,
        "portfolio-company",
        portfolio_checksum,
        capital_checksum,
        {
            "portfolio_id": "portfolio-company",
            "position_count": 1,
            "cash_balance_usd": 1_000.0,
            "holdings_value": 3_800.0,
            "account_value": 4_800.0,
            "cash_weight": 0.525,
            "volatility": 0.2,
            "beta": 1.1,
            "maximum_drawdown": 0.15,
            "position_concentration": 0.38,
            "turnover": 0.18,
        },
        {
            "price_session": "2026-08-20",
            "price_basis": "latest_adjusted_close",
            "fractional_shares": True,
            "weight_tolerance": 0.005,
            "target_position_count": 20,
            "target_position_weight": 0.045,
            "sector_position_limit": 5,
            "recommended_buy_value": 0.0,
            "recommended_sell_value": 1_520.0,
            "target_cash_value": 2_520.0,
            "projected_cash_after": 2_520.0,
            "balance_basis": "provided_cash",
        },
        [
            _action(
                action=action,
                capital_checksum=capital_checksum,
                include_factor_details=include_factor_details,
            )
        ],
        [],
        created_at=datetime(2026, 8, 20, 20, tzinfo=UTC) + timedelta(minutes=offset),
    )


@pytest.fixture
def company(tmp_path):  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "company-decisions.sqlite3")
    database.initialize()
    portfolios = Portfolios()
    with database.session_factory.begin() as session:
        session.add_all(
            [
                DataSnapshotORM(
                    id=SNAPSHOT.id,
                    mode="live",
                    state="fresh",
                    latest_session=SNAPSHOT.latest_session,
                    manifest_json={},
                    checksum="company-snapshot-checksum",
                    active=True,
                    created_at=datetime(2026, 8, 20, 19, tzinfo=UTC),
                ),
                PortfolioORM(
                    id="portfolio-company",
                    name="我的组合",
                    mode="live",
                    cash_balance_cents=100_000,
                    created_at=datetime(2026, 8, 20, 19, tzinfo=UTC),
                    updated_at=datetime(2026, 8, 20, 19, tzinfo=UTC),
                ),
            ]
        )
    record = _record(portfolios)
    with ResearchUnitOfWork(database) as unit:
        unit.today_decisions.add(record)
        unit.commit()
    return CompanyDecisionService(database, portfolios, Stocks()), portfolios, record


def test_company_detail_uses_the_exact_persisted_official_action(company) -> None:  # type: ignore[no-untyped-def]
    service, _, record = company

    result = service.get(record.id, "aapl")

    assert result["authority"]["decision_id"] == record.id
    assert result["authority"]["checksum"] == record.checksum
    expected = dict(record.decision_json["actions"][0])
    expected["positive_drivers"] = list(expected["positive_drivers"])
    expected_details = expected["factor_details"]
    expected["factor_details"] = {
        "group_scores": dict(expected_details["group_scores"]),
        "reason_codes": list(expected_details["reason_codes"]),
    }
    expected.update(
        {
            "research_target_shares": 12.0,
            "research_target_notional": 2_280.0,
            "factor_availability": {
                "momentum": True,
                "quality": True,
                "value": True,
                "risk": True,
            },
            "executable_shares": None,
            "executable_notional": None,
            "executable_side": None,
            "execution_reason_codes": [],
            "risk_exit": None,
            "planned_max_loss": None,
            "risk_budget": None,
            "kelly_cap": None,
        }
    )
    assert result["official_decision"] == expected
    assert result["decision_readiness"] is None
    assert result["execution_plan"] is None
    assert result["portfolio_impact"]["portfolio_summary"]["portfolio_id"] == ("portfolio-company")
    assert result["strategy_evidence"]["capital_evidence_checksum"] == CAPITAL
    assert result["strategy_evidence"]["capital_evidence_state"] == "unavailable"
    assert result["news_evidence"] == {"state": "available"}
    assert result["ai_research_evidence"] == {"state": "partial"}
    assert result["price_and_factors"]["factor_details"] == {
        "group_scores": {
            "momentum": 80.0,
            "quality": 85.0,
            "value": 55.0,
            "risk": 70.0,
        },
        "reason_codes": [],
    }


def test_company_detail_keeps_a_legacy_decision_immutable_and_marks_missing_details(
    company,
) -> None:  # type: ignore[no-untyped-def]
    service, portfolios, _ = company
    legacy = _record(
        portfolios,
        offset=1,
        capital_checksum="d" * 64,
        include_factor_details=False,
    )
    with ResearchUnitOfWork(service.database) as unit:
        unit.today_decisions.add(legacy)
        unit.commit()

    result = service.get(legacy.id, "AAPL")

    assert "factor_details" not in result["official_decision"]
    assert result["price_and_factors"]["factor_details"] is None


def test_current_company_decision_rejects_a_changed_portfolio_identity(company) -> None:  # type: ignore[no-untyped-def]
    service, portfolios, _ = company
    portfolios.portfolio["cash_balance_usd"] = 2_000.0

    result = service.current("AAPL")

    assert result["official_decision"] is None
    assert result["data_health"]["state"] == "decision_unavailable"
    assert result["company"]["ticker"] == "AAPL"


def test_company_history_collapses_repeated_conclusions(company) -> None:  # type: ignore[no-untyped-def]
    service, portfolios, _ = company
    repeated = _record(portfolios, offset=1, capital_checksum="d" * 64)
    changed = _record(portfolios, offset=2, action="hold", capital_checksum="e" * 64)
    with ResearchUnitOfWork(service.database) as unit:
        unit.today_decisions.add(repeated)
        unit.today_decisions.add(changed)
        unit.commit()

    result = service.get(changed.id, "AAPL")

    assert [item["decision_id"] for item in result["history"]] == [changed.id, repeated.id]
    assert result["history"][0]["action"] == "hold"
    assert result["history"][1]["target_shares"] == 12.0


def test_company_detail_rejects_a_ticker_outside_the_decision(company) -> None:  # type: ignore[no-untyped-def]
    service, _, record = company

    with pytest.raises(KeyError, match="MSFT"):
        service.get(record.id, "MSFT")
