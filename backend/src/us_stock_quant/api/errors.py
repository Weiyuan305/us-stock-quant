from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from us_stock_quant.application.holding_analysis import PortfolioDataNotReadyError
from us_stock_quant.domain.errors import DomainError, ModeMismatchError, StaleDataError

RESEARCH_ERROR_MESSAGES: dict[str, tuple[int, str, bool]] = {
    "insufficient_history": (409, "The required research history is incomplete.", False),
    "point_in_time_invalid": (409, "The point-in-time research evidence is invalid.", False),
    "lookahead_detected": (409, "Future information was detected in the evidence.", False),
    "provider_coverage_low": (409, "Required provider coverage is below the threshold.", True),
    "judge_gate_failed": (
        409,
        "The strategy has not passed every fixed promotion gate.",
        False,
    ),
    "backtest_execution_failed": (409, "The fixed backtest could not be completed.", False),
    "stale_evidence": (409, "The promotion evidence is stale and must be refreshed.", True),
    "activation_conflict": (409, "The active strategy changed; reload before retrying.", True),
    "live_refresh_failed": (
        409,
        "The LIVE refresh failed; the prior strategy remains active.",
        True,
    ),
    "agent_failed": (409, "The research Agent stopped without a promotable result.", True),
}


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.retryable = retryable


class ResearchOperationError(DomainError):
    """Fixed safe failure persisted by the generic background-run boundary."""

    def __init__(self, code: str) -> None:
        try:
            _status, message, retryable = RESEARCH_ERROR_MESSAGES[code]
        except KeyError:
            raise ValueError("research error code is invalid") from None
        self.code = code
        self.retryable = retryable
        super().__init__(message, details={})


def research_api_error(code: str) -> ApiError:
    try:
        status, message, retryable = RESEARCH_ERROR_MESSAGES[code]
    except KeyError:
        raise ValueError("research error code is invalid") from None
    return ApiError(status, code, message, details={}, retryable=retryable)


def envelope(code: str, message: str, details: dict[str, Any], retryable: bool) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "retryable": retryable,
        }
    }


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error_handler(_request: Request, error: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=error.status_code,
            content=envelope(error.code, error.message, error.details, error.retryable),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, error: RequestValidationError) -> JSONResponse:
        errors = []
        for item in error.errors():
            errors.append(
                {
                    "location": [str(value) for value in item["loc"]],
                    "message": item["msg"],
                    "type": item["type"],
                }
            )
        return JSONResponse(
            status_code=422,
            content=envelope(
                "validation_error",
                "The request could not be validated.",
                {"errors": errors},
                False,
            ),
        )

    @app.exception_handler(DomainError)
    async def domain_error_handler(_request: Request, error: DomainError) -> JSONResponse:
        if isinstance(error, PortfolioDataNotReadyError):
            return JSONResponse(
                status_code=409,
                content=envelope(
                    error.code,
                    "Portfolio holdings are waiting for market data.",
                    error.details,
                    True,
                ),
            )
        status = 409 if isinstance(error, (StaleDataError, ModeMismatchError)) else 422
        return JSONResponse(
            status_code=status,
            content=envelope(error.code, error.message, error.details, False),
        )

    @app.exception_handler(Exception)
    async def unexpected_handler(_request: Request, _error: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content=envelope(
                "internal_error",
                "The local service could not complete the request.",
                {},
                False,
            ),
        )
