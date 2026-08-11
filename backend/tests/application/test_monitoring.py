from us_stock_quant.application.monitoring import MonitoringUniverseService
from us_stock_quant.domain.models import DataMode


class FakePortfolios:
    def default(self, mode):  # type: ignore[no-untyped-def]
        assert mode is DataMode.LIVE
        return {
            "positions": [
                {"ticker": "AAPL", "shares": 10, "cost_basis": 200},
                {"ticker": "MSFT", "shares": 5, "cost_basis": 300},
            ]
        }


class FakeScreenings:
    def latest(self, mode):  # type: ignore[no-untyped-def]
        assert mode is DataMode.LIVE
        return {
            "rows": [
                {"ticker": "MSFT", "rank": 1, "eligible": True},
                {"ticker": "AAPL", "rank": 2, "eligible": True},
                *[
                    {"ticker": f"S{index:02d}", "rank": index, "eligible": True}
                    for index in range(3, 61)
                ],
            ]
        }


class FakeHub:
    def __init__(self) -> None:
        self.plans = []

    def set_monitoring_plan(self, plan):  # type: ignore[no-untyped-def]
        self.plans.append(plan)


def test_monitoring_service_uses_default_portfolio_then_all_screening_rows() -> None:
    hub = FakeHub()
    service = MonitoringUniverseService(FakePortfolios(), FakeScreenings(), hub)

    plan = service.current_plan()
    service.refresh()
    service.refresh()

    assert plan.streaming[:2] == ("AAPL", "MSFT")
    assert len(plan.streaming) == 30
    assert len(plan.polling) == 30
    assert len(plan.streaming + plan.polling) == 60
    assert len(set(plan.streaming + plan.polling)) == len(plan.streaming + plan.polling)
    assert hub.plans == [plan]
