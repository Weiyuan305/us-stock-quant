from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from us_stock_quant.application.holding_analysis import PortfolioDataNotReadyError
from us_stock_quant.application.services import PortfolioService
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.holding_repositories import (
    HoldingBarRecord,
    HoldingFactorSnapshotRecord,
    HoldingIdentityRecord,
    HoldingRepository,
    HoldingTickerSnapshotRecord,
)
from us_stock_quant.infrastructure.orm import DataSnapshotORM

NOW = datetime(2026, 8, 14, 12, tzinfo=UTC)


def _sessions() -> list[date]:
    values = [date(2025, 8, 25) + timedelta(days=index) for index in range(360)]
    return [value for value in values if value.weekday() < 5][:253]


def _base_bars() -> pd.DataFrame:
    rows = []
    for index, session in enumerate(_sessions()):
        close = 200 + index * 0.1
        rows.append(
            {
                "session": session,
                "ticker": "AAPL",
                "sector": "Technology",
                "open": close - 1,
                "high": close + 1,
                "low": close - 2,
                "close": close,
                "adjusted_close": close,
                "volume": 20_000_000,
            }
        )
    return pd.DataFrame(rows)


class Data:
    def __init__(self) -> None:
        bars = _base_bars()
        self.frames = {
            "bars": bars,
            "universe": pd.DataFrame([{"ticker": "AAPL", "name": "Apple", "sector": "Technology"}]),
            "market": pd.DataFrame(
                {
                    "session": bars["session"],
                    "series": "SPY",
                    "value": [400 + index * 0.1 for index in range(len(bars))],
                }
            ),
        }

    def active_snapshot(self, mode: DataMode | None = None) -> SnapshotRef:
        assert mode in {None, DataMode.LIVE}
        return SnapshotRef("base-live", DataMode.LIVE, _sessions()[-1], DataState.FRESH)

    def read_frame(self, name: str, mode: DataMode) -> pd.DataFrame:
        assert mode is DataMode.LIVE
        return self.frames[name].copy(deep=True)


class Screenings:
    def latest(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {
            "id": "screen-live",
            "snapshot_id": "base-live",
            "mode": "live",
            "strategy_version_id": BASELINE_ID,
            "session": _sessions()[-1].isoformat(),
            "rows": [
                {
                    "ticker": "AAPL",
                    "sector": "Technology",
                    "rank": 1,
                    "total_score": 80.0,
                    "eligible": True,
                }
            ],
        }


@pytest.fixture
def services(tmp_path: Path):  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "holding-analysis.sqlite3")
    database.initialize()
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id="base-live",
                mode="live",
                state="fresh",
                latest_session=_sessions()[-1],
                manifest_json={},
                checksum="base-live-checksum",
                active=True,
                created_at=NOW,
            )
        )
    holding_repository = HoldingRepository(database)
    portfolios = PortfolioService(
        database,
        Data(),
        Screenings(),
        holding_repository=holding_repository,
    )
    return database, holding_repository, portfolios


def test_live_portfolio_targets_use_active_target_size_with_fixed_risk_limits(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "versioned-portfolio.sqlite3")
    database.initialize()
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id="base-live",
                mode="live",
                state="fresh",
                latest_session=_sessions()[-1],
                manifest_json={},
                checksum="base-live-checksum",
                active=True,
                created_at=NOW,
            )
        )

    class ActiveStrategies:
        def resolve(self, mode: DataMode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return SimpleNamespace(
                version_id=BASELINE_ID,
                recipe=SimpleNamespace(
                    target_size=5,
                    hard_risk_policy_id="northstar-hard-risk-v1",
                ),
            )

    portfolios = PortfolioService(
        database,
        Data(),
        Screenings(),
        holding_repository=HoldingRepository(database),
        active_strategies=ActiveStrategies(),  # type: ignore[arg-type]
    )
    imported = portfolios.import_portfolio(
        "Versioned",
        [{"ticker": "AAPL", "shares": 1, "cost_basis": 200}],
        mode=DataMode.LIVE,
    )

    analysis = portfolios.analysis(imported["id"], mode=DataMode.LIVE)

    assert analysis is not None
    assert analysis["strategy_version_id"] == BASELINE_ID
    assert analysis["target_model"] == {
        "strategy_version_id": BASELINE_ID,
        "target_size": 5,
        "position_weight": 0.2,
        "sector_limit": 1,
        "hard_risk_policy_id": "northstar-hard-risk-v1",
    }
    assert analysis["target_positions"][0]["weight"] == 0.2


def _seed_intc(repository: HoldingRepository, *, eligible: bool = True) -> None:
    repository.upsert_identity(
        HoldingIdentityRecord(
            ticker="INTC",
            name="Intel Corporation",
            exchange="Nasdaq Global Select",
            sector="Technology",
            cik="0000050863",
            listing_state="active",
            identity_source="nasdaq_trader",
            validated_at=NOW,
        )
    )
    bars = tuple(
        HoldingBarRecord(
            ticker="INTC",
            session=session,
            open=20 + index * 0.02,
            high=21 + index * 0.02,
            low=19 + index * 0.02,
            close=20.5 + index * 0.02,
            adjustment_factor=1.0,
            adjusted_open=20 + index * 0.02,
            adjusted_high=21 + index * 0.02,
            adjusted_low=19 + index * 0.02,
            adjusted_close=20.5 + index * 0.02,
            volume=25_000_000,
            source="yahoo",
            fetched_at=NOW,
        )
        for index, session in enumerate(_sessions())
    )
    repository.commit_ticker_snapshot(
        HoldingTickerSnapshotRecord(
            id="holding-intc-ready",
            ticker="INTC",
            checksum="holding-intc-checksum",
            bars=bars,
            fundamentals=None,
            sources={"history": "yahoo", "fundamentals": "unavailable"},
            created_at=NOW,
        )
    )
    evidence = {
        "ticker": "INTC",
        "sector": "Technology",
        "analysis_origin": "holding_overlay",
        "eligible": eligible,
        "factor_coverage": 0.8,
        "shadow_score": 70.0,
        "shadow_rank": 2,
        "group_scores": {
            "momentum": 75.0,
            "quality": 65.0,
            "value": 60.0,
            "risk": 70.0,
        },
        "reason_codes": [] if eligible else ["value_data_missing"],
    }
    if eligible:
        evidence["candidate"] = {
            "ticker": "INTC",
            "sector": "Technology",
            "rank": 2,
            "score": 70.0,
        }
    repository.add_factor_snapshot(
        HoldingFactorSnapshotRecord(
            id="factor-intc-ready",
            base_snapshot_id="base-live",
            ticker="INTC",
            holding_checksum="holding-intc-checksum",
            evidence=evidence,
            created_at=NOW,
        )
    )


def test_import_preserves_intc_outside_fixed_universe(services) -> None:  # type: ignore[no-untyped-def]
    _, _, portfolios = services

    result = portfolios.import_portfolio(
        "My holdings",
        [{"ticker": "INTC", "shares": 10, "cost_basis": 22}],
        mode=DataMode.LIVE,
    )

    assert result["invalid_tickers"] == []
    assert portfolios.default(DataMode.LIVE)["positions"][0]["ticker"] == "INTC"


def test_import_rejects_non_us_symbol_text_without_rejecting_intc(services) -> None:  # type: ignore[no-untyped-def]
    _, _, portfolios = services

    result = portfolios.import_portfolio(
        "My holdings",
        [
            {"ticker": "英特尔", "shares": 10, "cost_basis": 22},
            {"ticker": "INTC", "shares": 10, "cost_basis": 22},
        ],
        mode=DataMode.LIVE,
    )

    assert result["invalid_tickers"] == ["英特尔"]
    assert portfolios.default(DataMode.LIVE)["positions"][0]["ticker"] == "INTC"


def test_pending_external_holding_is_reported_without_crashing_analysis(services) -> None:  # type: ignore[no-untyped-def]
    _, _, portfolios = services
    imported = portfolios.import_portfolio(
        "Mixed",
        [
            {"ticker": "AAPL", "shares": 1, "cost_basis": 200},
            {"ticker": "INTC", "shares": 10, "cost_basis": 22},
        ],
        mode=DataMode.LIVE,
    )

    analysis = portfolios.analysis(imported["id"], mode=DataMode.LIVE)

    assert analysis is not None
    assert [item["ticker"] for item in analysis["positions"]] == ["AAPL"]
    assert analysis["positions"][0]["analysis_origin"] == "screening_universe"
    assert analysis["unavailable_positions"] == [
        {"ticker": "INTC", "sync_state": "queued", "reason_code": "holding_data_pending"}
    ]


def test_ready_external_holding_participates_in_risk_and_target_plan(services) -> None:  # type: ignore[no-untyped-def]
    _, repository, portfolios = services
    _seed_intc(repository)
    imported = portfolios.import_portfolio(
        "Mixed",
        [
            {"ticker": "AAPL", "shares": 1, "cost_basis": 200},
            {"ticker": "INTC", "shares": 10, "cost_basis": 22},
        ],
        mode=DataMode.LIVE,
    )

    analysis = portfolios.analysis(imported["id"], mode=DataMode.LIVE)

    assert analysis is not None
    assert {item["ticker"] for item in analysis["positions"]} == {"AAPL", "INTC"}
    assert set(analysis["correlation"]) == {"AAPL", "INTC"}
    intc = next(item for item in analysis["positions"] if item["ticker"] == "INTC")
    assert intc["analysis_origin"] == "holding_overlay"
    assert intc["sync_state"] == "ready"
    assert intc["factor_evidence"]["shadow_rank"] == 2
    assert "INTC" in {item["ticker"] for item in analysis["target_positions"]}
    assert analysis["unavailable_positions"] == []


def test_only_pending_external_holdings_raise_safe_not_ready(services) -> None:  # type: ignore[no-untyped-def]
    _, _, portfolios = services
    imported = portfolios.import_portfolio(
        "Pending",
        [{"ticker": "INTC", "shares": 10, "cost_basis": 22}],
        mode=DataMode.LIVE,
    )

    with pytest.raises(PortfolioDataNotReadyError) as captured:
        portfolios.analysis(imported["id"], mode=DataMode.LIVE)

    assert captured.value.details == {"tickers": ["INTC"]}


def test_ineligible_overlay_holding_is_protected_without_overallocating(services) -> None:  # type: ignore[no-untyped-def]
    _, repository, portfolios = services
    _seed_intc(repository, eligible=False)
    imported = portfolios.import_portfolio(
        "Mixed",
        [
            {"ticker": "AAPL", "shares": 1, "cost_basis": 200},
            {"ticker": "INTC", "shares": 10, "cost_basis": 22},
        ],
        mode=DataMode.LIVE,
    )

    analysis = portfolios.analysis(imported["id"], mode=DataMode.LIVE)

    assert analysis is not None
    intc_action = next(item for item in analysis["actions"] if item["ticker"] == "INTC")
    assert intc_action["action"] == "review"
    assert "INTC" not in {item["ticker"] for item in analysis["target_positions"]}
    assert analysis["review_weight"] > 0
    assert (
        sum(item["weight"] for item in analysis["target_positions"])
        + analysis["review_weight"]
        + analysis["cash_weight"]
    ) == pytest.approx(1.0)
