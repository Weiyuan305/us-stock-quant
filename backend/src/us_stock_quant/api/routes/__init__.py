from us_stock_quant.api.routes import (
    ai_research,
    backtests,
    capital_reference,
    market,
    news,
    operations,
    portfolio,
    providers,
    quant_research,
    quotes,
    research,
    research_promotion,
    screenings,
    stocks,
    system,
    today,
)

ROUTERS = (
    system.router,
    operations.router,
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
    capital_reference.router,
    research_promotion.router,
    research.router,
)

__all__ = ["ROUTERS"]
