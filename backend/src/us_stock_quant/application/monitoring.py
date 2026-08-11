from __future__ import annotations

from typing import Any

from us_stock_quant.domain.market_data import MonitoringPlan, select_monitoring_symbols
from us_stock_quant.domain.models import DataMode


class MonitoringUniverseService:
    def __init__(
        self,
        portfolios: Any,
        screenings: Any,
        quote_hub: Any,
        *,
        fixed_plan: MonitoringPlan | None = None,
    ) -> None:
        self.portfolios = portfolios
        self.screenings = screenings
        self.quote_hub = quote_hub
        self.fixed_plan = fixed_plan
        self._current: MonitoringPlan | None = None

    def current_plan(self) -> MonitoringPlan:
        if self.fixed_plan is not None:
            return self.fixed_plan
        portfolio = self.portfolios.default(DataMode.LIVE) or {}
        position_weights: dict[str, float] = {}
        for position in portfolio.get("positions", []):
            shares = max(float(position.get("shares") or 0), 0)
            basis = max(float(position.get("cost_basis") or 1), 0)
            position_weights[str(position["ticker"])] = shares * basis
        total = sum(position_weights.values())
        if total > 0:
            position_weights = {ticker: value / total for ticker, value in position_weights.items()}

        try:
            screening = self.screenings.latest(DataMode.LIVE)
        except KeyError:
            screening = {"rows": []}
        rows = screening.get("rows", [])
        ranked = [
            str(row["ticker"])
            for row in sorted(
                (row for row in rows if row.get("rank") is not None),
                key=lambda row: (int(row["rank"]), str(row["ticker"])),
            )
        ]
        ranked.extend(
            str(row["ticker"])
            for row in sorted(
                (row for row in rows if row.get("rank") is None),
                key=lambda row: str(row["ticker"]),
            )
        )
        return select_monitoring_symbols(position_weights, ranked, stream_limit=30)

    def refresh(self) -> MonitoringPlan:
        plan = self.current_plan()
        if plan != self._current:
            self.quote_hub.set_monitoring_plan(plan)
            self._current = plan
        return plan
