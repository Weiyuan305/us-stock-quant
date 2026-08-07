from us_stock_quant.api.routes import (
    backtests,
    market,
    portfolio,
    providers,
    quotes,
    research,
    screenings,
    stocks,
    system,
)

ROUTERS = (
    system.router,
    market.router,
    providers.router,
    quotes.router,
    screenings.router,
    stocks.router,
    portfolio.router,
    backtests.router,
    research.router,
)

__all__ = ["ROUTERS"]
