from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
from sqlalchemy import inspect

from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsScope
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.testing.e2e_holding_provider import E2EHoldingDataProvider
from us_stock_quant.testing.e2e_seed import seed_e2e_live


def _position(payload: dict[str, object], ticker: str) -> dict[str, object]:
    positions = payload["positions"]
    assert isinstance(positions, list)
    return next(item for item in positions if item["ticker"] == ticker)


def _action(payload: dict[str, object], ticker: str) -> dict[str, object]:
    actions = payload["actions"]
    assert isinstance(actions, list)
    return next(item for item in actions if item["ticker"] == ticker)


def test_intc_overlay_preserves_screening_and_reaches_news_today_and_public_privacy(
    tmp_path: Path,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    project_root = Path(__file__).parents[3]
    runtime = tmp_path / "holding-overlay-e2e"
    seed_e2e_live(runtime, project_root)
    monkeypatch.setenv("NORTHSTAR_E2E_HOLDINGS", "1")

    container = Container.for_demo(
        runtime,
        project_root=project_root,
        inline_runs=True,
        provider_settings=ProviderSettings(news_background_enabled=False),
    )
    archive = tmp_path / "public-news-state.jsonl.gz"
    try:
        assert isinstance(container.holding_sync.provider, E2EHoldingDataProvider)
        before = container.screenings.latest(DataMode.LIVE)

        imported = container.portfolios.import_portfolio(
            "真实持仓",
            [{"ticker": "INTC", "shares": 10, "cost_basis": 22}],
            mode=DataMode.LIVE,
            cash_balance_usd=1000,
        )
        portfolio_id = str(imported["id"])
        status = container.holding_sync.status(portfolio_id)

        assert imported["invalid_tickers"] == []
        assert imported["position_statuses"] == [
            {
                "ticker": "INTC",
                "sync_state": "queued",
                "analysis_origin": "holding_overlay",
            }
        ]
        assert status is not None
        assert status["state"] == "ready"
        assert status["items"][0]["sources"] == {  # type: ignore[index]
            "history": "yahoo",
            "fundamentals": "sec-edgar",
        }
        assert container.screenings.latest(DataMode.LIVE) == before

        synced_snapshot = container.holding_repository.latest_ticker_snapshot("INTC")
        assert synced_snapshot is not None
        holding_bars = container.stocks.bars("INTC", "1m", DataMode.LIVE)
        assert holding_bars["ticker"] == "INTC"
        assert holding_bars["range"] == "1m"
        assert len(holding_bars["bars"]) == 21  # type: ignore[arg-type]
        assert holding_bars["bars"][-1]["adjusted_close"] == (  # type: ignore[index]
            synced_snapshot.bars[-1].adjusted_close
        )

        analysis = container.portfolios.analysis(portfolio_id, mode=DataMode.LIVE)
        assert analysis is not None
        intc = _position(analysis, "INTC")
        assert intc["company_name"] == "Intel Corporation"
        assert intc["analysis_origin"] == "holding_overlay"
        assert intc["sync_state"] == "ready"
        assert intc["data_coverage"]["sessions"] >= 253  # type: ignore[index]
        assert intc["factor_evidence"]["eligible"] is True  # type: ignore[index]
        assert intc["factor_evidence"]["reason_codes"] == []  # type: ignore[index]
        assert "demo" not in str(intc).lower()
        json.dumps(analysis, allow_nan=False)

        holding_news = container.news.list_events(
            mode=DataMode.LIVE,
            scope=NewsScope.HOLDINGS,
            limit=50,
        )
        assert holding_news["snapshot"]["holding_count"] == 1  # type: ignore[index]
        assert any(
            any(symbol["ticker"] == "INTC" for symbol in event["symbols"])
            for event in holding_news["items"]  # type: ignore[union-attr]
        )

        today = container.today.get(DataMode.LIVE)
        decision = _action(today, "INTC")
        assert decision["company_name"] == "Intel Corporation"
        assert decision["overlay_state"] == "holding_overlay"
        assert decision["action"] == "reduce"
        assert decision["side"] == "sell"
        assert decision["target_weight"] == 0.05
        assert 0 < decision["target_shares"] < 10
        assert decision["share_delta"] < 0
        assert (
            decision["factor_details"]["group_scores"]
            == intc["factor_evidence"][  # type: ignore[index]
                "group_scores"
            ]
        )
        assert decision["positive_drivers"]
        assert decision["risk_driver"]

        container.news.export_state(archive, public=True)
        with gzip.open(archive, "rt", encoding="utf-8") as stream:
            public_records = [json.loads(line) for line in stream]
        public_universes = [
            record["data"] for record in public_records if record["type"] == "universe"
        ]
        assert public_universes
        assert all(
            "INTC" not in {identity["ticker"] for identity in universe["identities"]}
            for universe in public_universes
        )
        assert all(
            record["data"]["is_holding"] is False
            for record in public_records
            if record["type"] == "event_symbol"
        )

        tables = set(inspect(container.database.engine).get_table_names())
        assert not any("order" in table or "broker" in table for table in tables)
    finally:
        container.close()


def test_last_good_holding_data_survives_provider_failure_and_removal_clears_scope(
    tmp_path: Path,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    project_root = Path(__file__).parents[3]
    runtime = tmp_path / "holding-overlay-e2e-recovery"
    seed_e2e_live(runtime, project_root)
    monkeypatch.setenv("NORTHSTAR_E2E_HOLDINGS", "1")

    container = Container.for_demo(
        runtime,
        project_root=project_root,
        inline_runs=True,
        provider_settings=ProviderSettings(news_background_enabled=False),
    )
    try:
        imported = container.portfolios.import_portfolio(
            "INTC",
            [{"ticker": "INTC", "shares": 10, "cost_basis": 22}],
            mode=DataMode.LIVE,
        )
        portfolio_id = str(imported["id"])
        provider = container.holding_sync.provider
        assert isinstance(provider, E2EHoldingDataProvider)
        original = container.holding_repository.latest_ticker_snapshot("INTC")
        assert original is not None

        provider.fail_next()
        container.holding_sync.sync(portfolio_id, run_id="holding-retry-failure")
        status = container.holding_sync.status(portfolio_id)
        analysis = container.portfolios.analysis(portfolio_id, mode=DataMode.LIVE)

        assert status is not None and status["state"] == "failed"
        assert status["items"][0]["error"] == {  # type: ignore[index]
            "code": "history_unavailable",
            "retryable": True,
            "details": {},
        }
        assert container.holding_repository.latest_ticker_snapshot("INTC") == original
        assert analysis is not None
        assert _position(analysis, "INTC")["analysis_origin"] == "holding_overlay"
        assert _position(analysis, "INTC")["sync_state"] == "failed"

        replacement = container.portfolios.import_portfolio(
            "只保留固定池持仓",
            [{"ticker": "AAPL", "shares": 2, "cost_basis": 180}],
            mode=DataMode.LIVE,
        )
        assert replacement["sync_state"] == "not_required"
        universe = container.news.universes.resolve(DataMode.LIVE)
        identities = {item.ticker: item for item in universe.identities}
        assert identities["AAPL"].is_holding is True
        assert "INTC" not in identities
        with pytest.raises(KeyError, match="INTC"):
            container.stocks.bars("INTC", "1m", DataMode.LIVE)
        assert container.screenings.latest(DataMode.LIVE)["rows"]
        assert len(container.screenings.latest(DataMode.LIVE)["rows"]) == 60
    finally:
        container.close()
