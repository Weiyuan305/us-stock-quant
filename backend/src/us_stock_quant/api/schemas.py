from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.money import validate_cash_balance_usd


class RefreshRequest(BaseModel):
    mode: DataMode = DataMode.LIVE


class ScreeningCreateRequest(BaseModel):
    mode: DataMode = DataMode.LIVE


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
    cash_balance_usd: Decimal | None = None
    positions: list[PositionInput] = Field(min_length=1, max_length=200)
    mode: DataMode = DataMode.LIVE

    @field_validator("cash_balance_usd", mode="before")
    @classmethod
    def validate_cash_balance(cls, value: object) -> Decimal | None:
        return validate_cash_balance_usd(value)


class BacktestCreateRequest(BaseModel):
    mode: DataMode = DataMode.LIVE
    cost_bps: float = Field(default=15.0, ge=0, le=100)
    target_size: int = Field(default=20, ge=5, le=50)


class VersionedBacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy_version_id: str = Field(min_length=1, max_length=64)
    context_snapshot_id: str = Field(min_length=1, max_length=64)
    protocol: Literal["exploration", "promotion"]


class VersionedScenarioOutcomeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    code: str
    status: Literal["completed", "unavailable"]
    reason_code: str | None
    full_checksum: str
    fold_checksums: tuple[str, ...]
    holdout_checksum: str | None
    formal_full_checksum: str
    formal_fold_checksums: tuple[str, ...]
    formal_holdout_checksum: str | None


class VersionedStrategyGateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    code: str
    state: Literal["passed", "failed"]
    actual: float | int | None
    threshold: float | int
    reason: str


class VersionedPromotionMetricsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    holdout_sharpe: float | None
    holdout_sharpe_gain: float | None
    holdout_net_return_gain: float | None
    drawdown_degradation: float | None
    better_fold_ratio: float | None
    cost_30bps_ir: float | None
    stress_holdout_return: float | None
    delayed_excess_return: float | None
    breakeven_cost_multiple: float | None
    maximum_adv_participation: float | None
    portfolio_valid: int | None
    deflated_sharpe_probability: float | None


class VersionedBacktestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    strategy_version_id: str
    context_snapshot_id: str
    protocol: Literal["exploration", "promotion"]
    status: Literal["completed", "failed"]
    scenarios: tuple[VersionedScenarioOutcomeResponse, ...]
    metrics: VersionedPromotionMetricsResponse | None
    gates: tuple[VersionedStrategyGateResponse, ...]
    persisted: bool
    checksum: str


class FactorStudyCreateRequest(BaseModel):
    factor: str = Field(default="momentum", min_length=1, max_length=80)
    mode: DataMode = DataMode.LIVE


class ExperimentCreateRequest(BaseModel):
    name: str = Field(default="Price Baseline", min_length=1, max_length=120)
    mode: DataMode = DataMode.LIVE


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
    mode: DataMode = DataMode.LIVE
    strategy: Literal["price-baseline-v2", "current-multifactor-v1"] = "price-baseline-v2"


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


class StrictApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    retryable: bool = False


class QuantResearchCreateRequest(StrictApiModel):
    question: str = Field(min_length=8, max_length=2000)
    max_rounds: int = Field(default=8, ge=3, le=20)
    include_trading_reports: bool = False

    @field_validator("question")
    @classmethod
    def normalize_research_question(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if len(normalized) < 8:
            raise ValueError("research question is too short")
        return normalized


class QuantResearchApprovalRequest(StrictApiModel):
    approved: bool
    note: str | None = Field(default=None, max_length=500)

    @field_validator("note")
    @classmethod
    def normalize_approval_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("approval note cannot be blank")
        return normalized


class QuantResearchAccepted(StrictApiModel):
    run_id: str = Field(min_length=1, max_length=64)
    state: Literal[
        "queued",
        "running",
        "awaiting_approval",
        "paused",
        "stopped_early",
        "succeeded",
        "rejected",
        "cancelled",
        "failed",
    ]


class QuantResearchContextRead(StrictApiModel):
    id: str
    checksum: str
    mode: Literal["live"]
    snapshot_id: str
    strategy_id: str
    latest_session: str | None


class QuantResearchReportRead(StrictApiModel):
    conclusion: str
    factor_version_ids: list[str]
    evaluation_ids: list[str]
    strategy_version_id: str | None


class QuantResearchRunRead(StrictApiModel):
    id: str
    mode: Literal["live"]
    question: str
    max_rounds: int = Field(ge=3, le=20)
    include_trading_reports: bool
    state: Literal[
        "queued",
        "running",
        "awaiting_approval",
        "paused",
        "stopped_early",
        "succeeded",
        "rejected",
        "cancelled",
        "failed",
    ]
    current_node: str
    completed_rounds: int = Field(ge=0, le=20)
    campaign_id: str | None
    stop_reason: str | None
    context: QuantResearchContextRead | None
    error: ErrorBody | None
    report: QuantResearchReportRead | None
    formal_factor_version_ids: list[str]
    formal_evaluation_ids: list[str]
    formal_strategy_version_id: str | None
    created_at: datetime
    updated_at: datetime


class QuantResearchRunsResponse(StrictApiModel):
    items: list[QuantResearchRunRead]
    next_cursor: str | None


class QuantResearchTimelineRead(StrictApiModel):
    id: str
    sequence: int = Field(ge=1)
    node: str
    state: str
    title: str
    detail: str
    evidence: dict[str, Any]
    occurred_at: datetime


class QuantResearchTimelineResponse(StrictApiModel):
    items: list[QuantResearchTimelineRead]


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


class PortfolioImportPositionStatus(StrictApiModel):
    ticker: str = Field(min_length=1, max_length=16)
    sync_state: Literal["queued", "not_required"]
    analysis_origin: Literal["screening_universe", "holding_overlay"]


class PortfolioImportResponse(StrictApiModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    mode: DataMode
    cash_balance_usd: float | None
    invalid_tickers: list[str]
    sync_run_id: str | None
    sync_state: Literal["queued", "not_required"]
    position_statuses: list[PortfolioImportPositionStatus]


class SafeHoldingErrorRead(StrictApiModel):
    code: Literal[
        "invalid_ticker",
        "inactive_listing",
        "identity_unavailable",
        "history_unavailable",
        "history_insufficient",
        "fundamentals_unavailable",
        "news_unavailable",
        "decision_unavailable",
        "sync_interrupted",
        "sync_failed",
    ]
    retryable: bool
    details: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class HoldingPositionSyncRead(StrictApiModel):
    ticker: str = Field(min_length=1, max_length=16)
    stage: Literal["validating", "prices", "fundamentals", "news", "decision", "complete"]
    state: Literal["queued", "running", "ready", "partial", "failed"]
    sources: dict[str, str]
    data_as_of: date | None
    last_success_at: datetime | None
    error: SafeHoldingErrorRead | None


class PortfolioHoldingSyncRead(StrictApiModel):
    portfolio_id: str = Field(min_length=1, max_length=64)
    run_id: str | None
    state: Literal["queued", "running", "ready", "partial", "failed"]
    items: list[HoldingPositionSyncRead]


class StrategyEvidenceCheckRead(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: str = Field(min_length=1, max_length=80)
    state: Literal["passed", "failed", "limited"]
    message: str = Field(min_length=1, max_length=500)


class StrategyEvidenceRead(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    strategy: Literal["price-baseline-v2", "current-multifactor-v2"]
    mode: Literal["demo", "live"]
    status: Literal["blocked", "unvalidated", "research_only", "paper_ready"]
    backtest_id: str | None
    snapshot_id: str
    checks: list[StrategyEvidenceCheckRead]
    limitations: list[str]
    created_at: datetime | None


class SignalOutcomeRead(StrictApiModel):
    horizon: Literal[1, 5, 20]
    outcome_session: date
    return_value: float
    reference_price: float | None = Field(default=None, gt=0)
    benchmark_return: float | None
    snapshot_id: str | None


class SignalRead(StrictApiModel):
    id: str
    ticker: str
    rank: int = Field(ge=1)
    score: float
    action: Literal["add", "retain", "review", "cash"]
    reasons: list[str]
    reference_price: float | None = Field(default=None, gt=0)
    outcomes: list[SignalOutcomeRead]


class SignalBatchRead(StrictApiModel):
    id: str
    key: str
    strategy: Literal["price-baseline-v2", "current-multifactor-v1"]
    session: date
    snapshot_id: str
    mode: DataMode
    parameters_checksum: str
    created_at: datetime
    signals: list[SignalRead]


class SignalBatchesResponse(StrictApiModel):
    batches: list[SignalBatchRead]


class NewsSymbolRead(StrictApiModel):
    ticker: str
    confidence: float
    match_basis: str
    is_holding: bool
    is_top30: bool


class NewsSummaryAiRead(StrictApiModel):
    state: Literal["succeeded", "failed"]
    summary_zh: str | None = None
    impact_direction: str | None = None
    horizon: str | None = None
    created_at: datetime


class NewsImportanceReasonRead(StrictApiModel):
    rule: str
    points: int
    reason: str


class NewsEventSummary(StrictApiModel):
    id: str
    cluster_id: str
    version: int
    title: str
    summary: str | None = None
    event_type: str
    importance: str
    importance_score: int
    importance_reasons: list[NewsImportanceReasonRead]
    official: bool
    conflicting_sources: bool
    low_confidence: bool
    published_at: datetime
    event_at: datetime | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    symbols: list[NewsSymbolRead]
    source_count: int
    ai: NewsSummaryAiRead | None = None


class NewsSnapshotSummary(StrictApiModel):
    mode: DataMode
    universe_id: str | None = None
    universe_source: str
    screening_id: str | None = None
    market_snapshot_id: str | None = None
    created_at: datetime | None = None
    universe_count: int
    holding_count: int


class NewsEventListResponse(StrictApiModel):
    items: list[NewsEventSummary]
    next_cursor: str | None = None
    snapshot: NewsSnapshotSummary


class NewsSourceRead(StrictApiModel):
    id: str
    provider: str
    source_name: str
    url: str
    title: str
    excerpt: str | None = None
    published_at: datetime
    event_at: datetime | None = None
    is_official: bool


class NewsVersionRead(StrictApiModel):
    id: str
    version: int
    title: str
    event_type: str
    importance: str
    importance_score: int
    published_at: datetime
    created_at: datetime


class NewsAnalysisPayloadRead(StrictApiModel):
    summary_zh: str = Field(min_length=1, max_length=800)
    confirmed_facts: list[str] = Field(max_length=12)
    impact_direction: Literal["positive", "negative", "mixed", "uncertain"]
    horizon: Literal["intraday", "days", "weeks", "long_term"]
    catalysts: list[str] = Field(max_length=10)
    risks: list[str] = Field(max_length=10)
    uncertainties: list[str] = Field(max_length=10)
    needs_human_review: list[str] = Field(max_length=10)

    @field_validator(
        "summary_zh",
        "confirmed_facts",
        "catalysts",
        "risks",
        "uncertainties",
        "needs_human_review",
    )
    @classmethod
    def strings_must_be_nonblank(cls, value: str | list[str]) -> str | list[str]:
        candidates = [value] if isinstance(value, str) else value
        if any(not candidate.strip() for candidate in candidates):
            raise ValueError("analysis strings must be nonblank")
        return value


class NewsSafeErrorRead(StrictApiModel):
    code: Literal[
        "invalid_ai_response",
        "ai_auth_failed",
        "ai_rate_limited",
        "ai_unavailable",
        "ai_request_failed",
        "ai_analysis_failed",
    ]
    retryable: bool

    @model_validator(mode="after")
    def validate_code_retryable_pair(self) -> NewsSafeErrorRead:
        pairs = {
            ("invalid_ai_response", False),
            ("ai_auth_failed", False),
            ("ai_rate_limited", True),
            ("ai_unavailable", True),
            ("ai_request_failed", False),
            ("ai_analysis_failed", False),
        }
        if (self.code, self.retryable) not in pairs:
            raise ValueError("analysis error pair is invalid")
        return self


class NewsAiAnalysisRead(StrictApiModel):
    id: str
    event_id: str
    event_version: int
    prompt_version: str
    model: str
    state: Literal["succeeded", "failed"]
    analysis: NewsAnalysisPayloadRead | None = None
    safe_error: NewsSafeErrorRead | None = None
    created_at: datetime

    @model_validator(mode="after")
    def validate_state_payload(self) -> NewsAiAnalysisRead:
        if self.state == "succeeded" and (self.analysis is None or self.safe_error is not None):
            raise ValueError("successful analysis payload is invalid")
        if self.state == "failed" and (self.analysis is not None or self.safe_error is None):
            raise ValueError("failed analysis payload is invalid")
        return self


class NewsEventDetail(NewsEventSummary):
    sources: list[NewsSourceRead]
    versions: list[NewsVersionRead]
    ai_analysis: NewsAiAnalysisRead | None = None


class NewsRefreshRequest(StrictApiModel):
    mode: DataMode = DataMode.LIVE
    providers: list[str] | None = None


class NewsCoverageRead(StrictApiModel):
    universe_count: int
    symbols_checked: int
    symbols_pending: int


class NewsSourceStateRead(StrictApiModel):
    provider: str
    configured: bool
    state: str
    last_success_at: datetime | None = None
    retry_after: datetime | None = None
    message: str


class UpcomingNewsItemRead(StrictApiModel):
    id: str
    title: str
    event_type: str
    event_at: datetime
    symbols: list[str]


class UpcomingNewsRead(StrictApiModel):
    state: str
    count: int
    items: list[UpcomingNewsItemRead]


class NewsFixedSlotRead(StrictApiModel):
    name: str
    scheduled_for: datetime


class NewsStatusResponse(StrictApiModel):
    mode: DataMode
    market_phase: str
    generated_at: datetime
    last_successful_snapshot: NewsSnapshotSummary | None = None
    next_fixed_slot: NewsFixedSlotRead
    stale_age_seconds: float | None = None
    coverage: NewsCoverageRead
    sources: list[NewsSourceStateRead]
    upcoming_earnings: UpcomingNewsRead
    event_count: int


class NewsRunFailureRead(StrictApiModel):
    provider: str
    provider_state: Literal["failed", "unavailable", "rate_limited", "degraded"]


class NewsRunErrorSummaryRead(StrictApiModel):
    failures: list[NewsRunFailureRead] = Field(min_length=1)


class NewsRunRead(StrictApiModel):
    id: str
    phase: str
    mode: DataMode
    slot: str
    scheduled_for: datetime | None = None
    started_at: datetime
    completed_at: datetime | None = None
    status: str
    universe_id: str
    requested_providers: list[str]
    source_count: int
    event_count: int
    symbol_count: int
    unmatched_count: int
    report_id: str | None = None
    error_summary: NewsRunErrorSummaryRead | None = None


class NewsRunListResponse(StrictApiModel):
    items: list[NewsRunRead]
