from us_stock_quant.api.routes import (
    ai_research,
    backtests,
    market,
    news,
    portfolio,
    providers,
    quant_research,
    quotes,
    research,
    screenings,
    stocks,
    system,
    today,
)

ROUTERS = (
    system.router,
    news.router,
    ai_research.router,
    quant_research.router,
    market.router,
    today.router,
    providers.router,
    quotes.router,
    screenings.router,
    stocks.router,
    portfolio.router,
    backtests.router,
    research.router,
)

__all__ = ["ROUTERS"]
