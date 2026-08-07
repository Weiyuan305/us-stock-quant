from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from us_stock_quant.domain.models import DataMode


class RefreshRequest(BaseModel):
    mode: DataMode = DataMode.DEMO


class ScreeningCreateRequest(BaseModel):
    mode: DataMode = DataMode.DEMO


class PositionInput(BaseModel):
    ticker: str = Field(min_length=1, max_length=16)
    shares: float = Field(gt=0)
    cost_basis: float | None = Field(default=None, gt=0)

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, value: str) -> str:
        return value.strip().upper().replace(".", "-")


class PortfolioImportRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    positions: list[PositionInput] = Field(min_length=1, max_length=200)


class BacktestCreateRequest(BaseModel):
    mode: DataMode = DataMode.DEMO
    cost_bps: float = Field(default=15.0, ge=0, le=100)
    target_size: int = Field(default=20, ge=5, le=50)


class FactorStudyCreateRequest(BaseModel):
    factor: str = Field(default="momentum", min_length=1, max_length=80)


class ExperimentCreateRequest(BaseModel):
    name: str = Field(default="Price Baseline", min_length=1, max_length=120)


class ResearchNoteCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def trim_content(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("note content cannot be blank")
        return trimmed


class SignalCreateRequest(BaseModel):
    mode: DataMode = DataMode.DEMO


class AiResearchRunRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=16, pattern=r"^[A-Z0-9][A-Z0-9.-]*$")
    analysis_date: date
    depth: int = Field(default=1, ge=1, le=3)
    analysts: list[Literal["market", "social", "news", "fundamentals"]] = Field(
        min_length=1, max_length=4
    )

    @field_validator("ticker", mode="before")
    @classmethod
    def normalize_ai_ticker(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("analysis_date")
    @classmethod
    def reject_future_analysis_date(cls, value: date) -> date:
        if value > date.today():
            raise ValueError("analysis date cannot be in the future")
        return value

    @field_validator("analysts")
    @classmethod
    def require_unique_analysts(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("analysts must be unique")
        return value


class RunAccepted(BaseModel):
    run_id: str
    state: str = "queued"


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    retryable: bool = False


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class ProviderStatusRead(BaseModel):
    provider: str
    role: str
    configured: bool
    state: str
    last_success_at: datetime | None = None
    message: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)


class ProviderStatusResponse(BaseModel):
    usage_tier: str
    providers: list[ProviderStatusRead]
    generated_at: datetime


class QuoteRead(BaseModel):
    ticker: str
    price: float
    bid: float | None
    ask: float | None
    last_size: float | None
    market_timestamp: datetime
    received_at: datetime
    provider: str
    feed: str
    latency_state: str
    market_session: str


class QuotesResponse(BaseModel):
    quotes: list[QuoteRead]
    generated_at: datetime


class MarketAlertRead(BaseModel):
    id: str
    ticker: str
    kind: str
    severity: str
    message: str
    threshold: dict[str, Any]
    quote: dict[str, Any]
    provider: str
    market_timestamp: datetime
    created_at: datetime
    resolved_at: datetime | None = None


class MarketAlertsResponse(BaseModel):
    alerts: list[MarketAlertRead]
