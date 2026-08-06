from us_stock_quant.api.routes import (
    backtests,
    market,
    portfolio,
    research,
    screenings,
    stocks,
    system,
)

ROUTERS = (
    system.router,
    market.router,
    screenings.router,
    stocks.router,
    portfolio.router,
    backtests.router,
    research.router,
)

__all__ = ["ROUTERS"]
