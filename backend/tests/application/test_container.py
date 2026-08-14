from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from pydantic import SecretStr

from us_stock_quant.application.container import Container
from us_stock_quant.domain.holding_overlay import HoldingSyncState
from us_stock_quant.infrastructure.massive_history_provider import MassiveHistoryProvider
from us_stock_quant.infrastructure.orm import PortfolioORM, PositionORM
from us_stock_quant.infrastructure.settings import ProviderSettings


def test_container_wires_massive_holding_provider_and_recovers_interrupted_sync(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(
        tmp_path / "runtime",
        inline_runs=True,
        provider_settings=ProviderSettings(
            massive_api_key=SecretStr("configured-test-key"),
            news_background_enabled=False,
        ),
    )
    now = datetime(2026, 8, 14, 12, tzinfo=UTC)
    try:
        assert isinstance(container.holding_sync.provider.massive_history, MassiveHistoryProvider)
        with container.database.session_factory.begin() as session:
            session.add(
                PortfolioORM(
                    id="portfolio-interrupted",
                    name="Interrupted",
                    mode="live",
                    cash_balance_cents=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                PositionORM(
                    portfolio_id="portfolio-interrupted",
                    ticker="INTC",
                    shares=1,
                    cost_basis=20,
                )
            )
        container.holding_repository.queue_portfolio(
            "portfolio-interrupted",
            ("INTC",),
            run_id="run-dead",
            now=now,
        )
        container.holding_repository.mark_stage(
            "portfolio-interrupted",
            "INTC",
            stage=container.holding_repository.sync_item("portfolio-interrupted", "INTC").stage,
            state=HoldingSyncState.RUNNING,
            now=now,
        )

        assert container.recover_startup() == 1
        item = container.holding_repository.sync_item("portfolio-interrupted", "INTC")
        assert item is not None
        assert item.state is HoldingSyncState.FAILED
        assert item.safe_error is not None
        assert item.safe_error.code == "sync_interrupted"
    finally:
        container.close()
