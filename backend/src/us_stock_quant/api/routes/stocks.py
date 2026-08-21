from typing import Literal

from fastapi import APIRouter, Depends, Query

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import CompanyDecisionResponse
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/stocks", tags=["stocks"])


def not_found(ticker: str) -> ApiError:
    ticker = ticker.upper()
    return ApiError(
        404,
        "not_found",
        f"Stock {ticker} was not found.",
        details={"ticker": ticker},
    )


@router.get("/{ticker}")
def detail(
    ticker: str,
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.stocks.detail(ticker, mode)
    except KeyError as error:
        raise not_found(ticker) from error


@router.get("/{ticker}/bars")
def bars(
    ticker: str,
    range_name: Literal["1m", "3m", "6m", "1y", "5y", "max"] = Query("1y", alias="range"),
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.stocks.bars(ticker, range_name, mode)
    except KeyError as error:
        raise not_found(ticker) from error


@router.get("/{ticker}/factors")
def factors(
    ticker: str,
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.stocks.factors(ticker, mode)
    except KeyError as error:
        raise not_found(ticker) from error


@router.get("/{ticker}/decision", response_model=CompanyDecisionResponse)
def current_decision(
    ticker: str,
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    if mode is not DataMode.LIVE:
        raise ApiError(
            409,
            "mode_mismatch",
            "Company decisions are available only in LIVE mode.",
            details={"mode": mode.value},
        )
    try:
        return container.company_decisions.current(ticker)
    except KeyError as error:
        raise not_found(ticker) from error
