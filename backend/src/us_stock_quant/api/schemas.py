from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.money import validate_cash_balance_usd
from us_stock_quant.domain.provider_configuration import ProviderId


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


class AccountCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    portfolio_id: str | None = Field(default=None, min_length=1, max_length=64)
    activate_legacy: bool = False


class AccountTransactionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal[
        "opening_position",
        "opening_cash",
        "buy",
        "sell",
        "deposit",
        "withdrawal",
        "dividend",
        "fee",
        "refund",
        "tax",
        "split_adjustment",
    ]
    occurred_at: datetime
    ticker: str | None = Field(default=None, max_length=16)
    quantity: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal | None = None
    idempotency_key: str = Field(min_length=1, max_length=128)
    execution_plan_id: str | None = Field(default=None, min_length=1, max_length=64)


class AccountReversalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=1, max_length=128)


class AccountImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["csv", "paste"]
    content: str = Field(min_length=1, max_length=1_000_000)


class AccountImportConfirmRequest(AccountImportRequest):
    preview_checksum: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class ExecutionProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    share_mode: Literal["whole", "fractional"]
    quantity_increment: Decimal
    minimum_order_notional: Decimal = Decimal("0")
    cash_buffer_ratio: Decimal = Decimal("0")
    rebalance_band_ratio: Decimal = Decimal("0")
    fee_fixed: Decimal = Decimal("0")
    fee_rate: Decimal = Decimal("0")
    allow_unsettled_sale_proceeds: bool = False
    single_trade_risk_ratio: Decimal = Decimal("0.02")
    daily_loss_halt_ratio: Decimal = Decimal("0.05")


class BacktestCreateRequest(BaseModel):
    mode: DataMode = DataMode.LIVE
    cost_bps: float = Field(default=15.0, ge=0, le=100)
    target_size: int = Field(default=20, ge=5, le=50)


class VersionedBacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    strategy_version_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$",
    )
    context_snapshot_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$",
    )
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
    model_config = ConfigDict(extra="forbid", strict=True)

    run_id: str
    state: Literal["queued"] = "queued"


class StrictApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompanyDecisionStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class CompanyDecisionAuthorityResponse(CompanyDecisionStrictModel):
    decision_id: str
    schema_version: Literal[2]
    snapshot_id: str
    strategy_version_id: str
    portfolio_id: str
    portfolio_checksum: str
    capital_evidence_checksum: str
    mode: Literal["live"]
    session: str
    generated_at: str
    checksum: str


class CompanyIdentityResponse(CompanyDecisionStrictModel):
    ticker: str
    name: str
    sector: str | None
    current_holding: bool


class CompanyDecisionEvidenceResponse(CompanyDecisionStrictModel):
    snapshot_id: str
    strategy_version_id: str
    capital_evidence_checksum: str
    news_state: Literal["available", "partial", "unavailable"]
    ai_state: Literal["available", "partial", "unavailable"]


class CompanyFactorGroupsResponse(CompanyDecisionStrictModel):
    momentum: float | None
    quality: float | None
    value: float | None
    risk: float | None


class CompanyFactorDetailsResponse(CompanyDecisionStrictModel):
    group_scores: CompanyFactorGroupsResponse
    reason_codes: list[
        Literal[
            "price_below_minimum",
            "liquidity_below_minimum",
            "insufficient_history",
            "low_coverage",
            "blocked_price_data",
            "low_factor_coverage",
        ]
    ]


class DecisionReadinessResponse(CompanyDecisionStrictModel):
    policy_version: str
    state: Literal["manual_actionable", "research_only", "unavailable"]
    capital_state: Literal["immature", "historically_qualified", "capital_reference_ready"]
    reason_codes: list[str]
    missing_factor_groups: list[Literal["momentum", "quality", "value", "risk"]]
    checksum: str
    authority: dict[str, object]
    created_at: str


class TodayExecutionPlanResponse(CompanyDecisionStrictModel):
    id: str
    checksum: str
    account_id: str | None
    account_snapshot_id: str | None
    execution_profile_id: str | None
    price_snapshot_id: str
    created_at: str


class CompanyFactorAvailabilityResponse(CompanyDecisionStrictModel):
    momentum: bool
    quality: bool
    value: bool
    risk: bool


class CompanyFactorContributionResponse(CompanyDecisionStrictModel):
    factor_version_id: str
    family: str
    standardized_value: float | None
    weight: float
    direction: Literal[-1, 1]
    contribution: float | None
    state: Literal["available", "missing"]


class CompanyOfficialDecisionResponse(CompanyDecisionStrictModel):
    ticker: str
    company_name: str
    action: Literal["exit", "reduce", "review", "increase", "initiate", "hold"]
    side: Literal["sell", "hold", "buy"]
    reason_code: Literal["candidate_rank", "holding_review", "target_rebalance"]
    reason: str
    rank: int | None
    score: float | None
    coverage: float | None
    current_holding: bool
    sector: str | None
    current_shares: float | None
    target_shares: float | None
    share_delta: float | None
    current_price: float | None
    current_value: float | None
    target_value: float | None
    dollar_delta: float | None
    current_weight: float | None
    target_weight: float | None
    weight_delta: float | None
    cost_basis: float | None
    unrealized_return: float | None
    risk_share: float | None
    price_session: str
    price_source: Literal["latest_adjusted_close"]
    positive_drivers: list[str]
    risk_driver: str | None
    factor_contributions: list[CompanyFactorContributionResponse]
    factor_details: CompanyFactorDetailsResponse | None = None
    overlay_state: Literal["base", "holding_overlay", "syncing", "unavailable"]
    evidence: CompanyDecisionEvidenceResponse
    research_target_shares: float | None
    research_target_notional: float | None
    factor_availability: CompanyFactorAvailabilityResponse
    executable_shares: float | None
    executable_notional: float | None
    executable_side: Literal["buy", "sell", "hold"] | None
    execution_reason_codes: list[str]
    risk_exit: float | None
    planned_max_loss: float | None
    risk_budget: float | None
    kelly_cap: float | None


class CompanyPortfolioSummaryResponse(CompanyDecisionStrictModel):
    portfolio_id: str
    position_count: int
    cash_balance_usd: float | None
    holdings_value: float | None
    account_value: float | None
    cash_weight: float | None
    volatility: float | None
    beta: float | None
    maximum_drawdown: float | None
    position_concentration: float | None
    turnover: float | None


class CompanyRebalanceResponse(CompanyDecisionStrictModel):
    price_session: str
    price_basis: Literal["latest_adjusted_close"]
    fractional_shares: bool
    weight_tolerance: float
    target_position_count: int
    target_position_weight: float
    sector_position_limit: int
    recommended_buy_value: float | None
    recommended_sell_value: float | None
    target_cash_value: float | None
    projected_cash_after: float | None
    balance_basis: Literal["holdings_only", "provided_cash"]


class CompanyPortfolioImpactResponse(CompanyDecisionStrictModel):
    portfolio_summary: CompanyPortfolioSummaryResponse
    rebalance: CompanyRebalanceResponse
    current_value: float | None
    target_value: float | None
    dollar_delta: float | None
    current_weight: float | None
    target_weight: float | None


class CompanyPriceFactorsResponse(CompanyDecisionStrictModel):
    session: str
    source: Literal["latest_adjusted_close"]
    price: float | None
    rank: int | None
    score: float | None
    coverage: float | None
    positive_drivers: list[str]
    risk_driver: str | None
    factor_contributions: list[CompanyFactorContributionResponse]
    factor_details: CompanyFactorDetailsResponse | None = None


class CompanyStrategyEvidenceResponse(CompanyDecisionStrictModel):
    strategy_version_id: str | None
    capital_evidence_checksum: str | None
    capital_evidence_state: Literal[
        "unavailable",
        "blocked",
        "historically_qualified",
        "shadow_observing",
        "capital_reference_ready",
    ]
    state: Literal["bound", "unavailable"]


class CompanyEvidenceStateResponse(CompanyDecisionStrictModel):
    state: Literal["available", "partial", "unavailable"]


class CompanyDecisionHistoryResponse(CompanyDecisionStrictModel):
    decision_id: str
    schema_version: Literal[1, 2]
    session: str
    generated_at: str
    action: Literal["exit", "reduce", "review", "increase", "initiate", "hold"]
    reason_code: Literal["candidate_rank", "holding_review", "target_rebalance", "cash_reserve"]
    target_weight: float | None
    target_shares: float | None
    dollar_delta: float | None
    portfolio_id: str | None


class CompanyDecisionHealthResponse(CompanyDecisionStrictModel):
    state: Literal["available", "partial", "decision_unavailable"]
    limitations: list[str]


class CompanyDecisionResponse(CompanyDecisionStrictModel):
    authority: CompanyDecisionAuthorityResponse | None
    decision_readiness: DecisionReadinessResponse | None
    execution_plan: TodayExecutionPlanResponse | None
    company: CompanyIdentityResponse
    official_decision: CompanyOfficialDecisionResponse | None
    portfolio_impact: CompanyPortfolioImpactResponse | None
    price_and_factors: CompanyPriceFactorsResponse
    strategy_evidence: CompanyStrategyEvidenceResponse
    news_evidence: CompanyEvidenceStateResponse
    ai_research_evidence: CompanyEvidenceStateResponse
    history: list[CompanyDecisionHistoryResponse]
    data_health: CompanyDecisionHealthResponse


class StrictResearchApiModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
        from_attributes=True,
    )


ResearchFailureCode = Literal[
    "insufficient_history",
    "point_in_time_invalid",
    "lookahead_detected",
    "provider_coverage_low",
    "judge_gate_failed",
    "backtest_execution_failed",
    "stale_evidence",
    "activation_conflict",
    "shadow_evidence_incomplete",
    "live_refresh_failed",
    "agent_failed",
]
ActivationWarningCode = Literal[
    "optional_provider_coverage",
    "large_holding_change",
    "small_regime_sample",
]
StoredActivationWarningCode = Literal[
    "short_shadow_history",
    "optional_provider_coverage",
    "large_holding_change",
    "small_regime_sample",
]
FactorGateCode = Literal[
    "minimum_price_market_sessions",
    "minimum_sec_quarters",
    "minimum_news_sessions",
    "minimum_news_clusters",
    "minimum_median_coverage",
    "minimum_fold_coverage",
    "minimum_rank_ic_20d",
    "minimum_icir",
    "minimum_direction_hit_rate",
    "minimum_aligned_horizons",
    "maximum_reverse_rank_ic",
    "minimum_quintile_fold_ratio",
    "minimum_neutralized_rank_ic",
    "maximum_rank_correlation",
    "minimum_ablation_sharpe_gain",
    "minimum_deflated_sharpe_probability",
    "optional_source_coverage",
]
StrategyGateCode = Literal[
    "positive_holdout_sharpe",
    "sharpe_improvement",
    "net_return_improvement",
    "drawdown_tolerance",
    "walk_forward_majority",
    "cost_30bps_ir",
    "stress_50bps",
    "delay_resilience",
    "breakeven_cost",
    "adv_capacity",
    "portfolio_validity",
    "deflated_sharpe",
]
_FACTOR_GATE_ORDER = tuple(get_args(FactorGateCode))
_STRATEGY_GATE_ORDER = tuple(get_args(StrategyGateCode))
_PROMOTION_SCENARIO_ORDER = (
    "base_open",
    "cost_30",
    "cost_50",
    "next_vwap",
    "delay_one_session",
)

_RESEARCH_CREDENTIAL_TEXT = re.compile(
    r"(?:\bbearer\s+|(?:api[_ -]?key|access[_ -]?token|password|passwd|secret)\s*[:=])",
    re.IGNORECASE,
)
_EXPRESSION_OPERATORS = frozenset(
    {
        "column",
        "return",
        "rolling_mean",
        "rolling_std",
        "ratio",
        "difference",
        "negate",
        "winsorize",
        "zscore",
        "weighted_sum",
    }
)


def _validate_public_expression(value: object, *, depth: int = 0) -> dict[str, object]:
    if not isinstance(value, dict) or depth > 16:
        raise ValueError("factor expression is invalid")
    operator = value.get("operator")
    if operator not in _EXPRESSION_OPERATORS:
        raise ValueError("factor expression operator is invalid")
    exact = {
        "column": {"operator", "name"},
        "return": {"operator", "input", "period"},
        "rolling_mean": {"operator", "input", "window"},
        "rolling_std": {"operator", "input", "window"},
        "ratio": {"operator", "left", "right"},
        "difference": {"operator", "left", "right"},
        "negate": {"operator", "input"},
        "winsorize": {"operator", "input", "lower", "upper"},
        "zscore": {"operator", "input"},
        "weighted_sum": {"operator", "terms"},
    }[operator]
    if set(value) != exact:
        raise ValueError("factor expression schema is invalid")
    if operator == "column":
        name = value["name"]
        if type(name) is not str or not name.strip() or len(name) > 120:
            raise ValueError("factor expression column is invalid")
    elif operator == "return":
        _validate_public_expression(value["input"], depth=depth + 1)
        period = value["period"]
        if type(period) is not int or not 1 <= period <= 2520:
            raise ValueError("factor expression period is invalid")
    elif operator in {"rolling_mean", "rolling_std"}:
        _validate_public_expression(value["input"], depth=depth + 1)
        window = value["window"]
        if type(window) is not int or not 1 <= window <= 2520:
            raise ValueError("factor expression window is invalid")
    elif operator in {"ratio", "difference"}:
        _validate_public_expression(value["left"], depth=depth + 1)
        _validate_public_expression(value["right"], depth=depth + 1)
    elif operator in {"negate", "zscore"}:
        _validate_public_expression(value["input"], depth=depth + 1)
    elif operator == "winsorize":
        _validate_public_expression(value["input"], depth=depth + 1)
        lower = value["lower"]
        upper = value["upper"]
        if (
            type(lower) not in {int, float}
            or type(upper) not in {int, float}
            or not math.isfinite(lower)
            or not math.isfinite(upper)
            or not 0 <= lower < upper <= 1
        ):
            raise ValueError("factor expression winsorize bounds are invalid")
    else:
        terms = value["terms"]
        if not isinstance(terms, list) or not 1 <= len(terms) <= 32:
            raise ValueError("factor expression terms are invalid")
        for term in terms:
            if not isinstance(term, dict) or set(term) != {"weight", "input"}:
                raise ValueError("factor expression term is invalid")
            weight = term["weight"]
            if (
                type(weight) not in {int, float}
                or not math.isfinite(weight)
                or not -1000 <= weight <= 1000
            ):
                raise ValueError("factor expression weight is invalid")
            _validate_public_expression(term["input"], depth=depth + 1)
    return value


class ResearchFailureRead(StrictResearchApiModel):
    code: ResearchFailureCode
    retryable: bool
    message: str = Field(min_length=1, max_length=500)

    @field_validator("message")
    @classmethod
    def reject_credential_like_failure(cls, value: str) -> str:
        if _RESEARCH_CREDENTIAL_TEXT.search(value):
            raise ValueError("public research failure is unsafe")
        return value

    @model_validator(mode="after")
    def require_fixed_public_failure(self) -> ResearchFailureRead:
        from us_stock_quant.api.errors import RESEARCH_ERROR_MESSAGES

        _status, message, retryable = RESEARCH_ERROR_MESSAGES[self.code]
        if self.message != message or self.retryable is not retryable:
            raise ValueError("public research failure must use its fixed safe contract")
        return self


class FactorMetricsRead(StrictResearchApiModel):
    minimum_price_market_sessions: int | None
    minimum_sec_quarters: int | None
    minimum_news_sessions: int | None
    minimum_news_clusters: int | None
    minimum_median_coverage: float | None
    minimum_fold_coverage: float | None
    minimum_rank_ic_20d: float | None
    minimum_icir: float | None
    minimum_direction_hit_rate: float | None
    minimum_aligned_horizons: int | None
    maximum_reverse_rank_ic: float | None
    minimum_quintile_fold_ratio: float | None
    minimum_neutralized_rank_ic: float | None
    maximum_rank_correlation: float | None
    minimum_ablation_sharpe_gain: float | None
    minimum_deflated_sharpe_probability: float | None
    optional_source_coverage: float | None


class FactorGateRead(StrictResearchApiModel):
    code: FactorGateCode
    state: Literal["passed", "failed", "warning", "not_applicable"]
    actual: float | int | None
    threshold: float | int | None
    hard: bool
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def reject_credential_like_reason(cls, value: str) -> str:
        if _RESEARCH_CREDENTIAL_TEXT.search(value):
            raise ValueError("public factor gate reason is unsafe")
        return value


class FactorEvaluationRead(StrictResearchApiModel):
    id: str = Field(min_length=1, max_length=64)
    factor_version_id: str = Field(min_length=1, max_length=64)
    context_snapshot_id: str = Field(min_length=1, max_length=64)
    data_manifest_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    judge_policy_version: Literal["factor-promotion-v1"]
    metrics: FactorMetricsRead
    gates: list[FactorGateRead]
    verdict: Literal["qualified", "limited", "blocked", "failed"]
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime

    @model_validator(mode="after")
    def require_complete_unique_gate_registry(self) -> FactorEvaluationRead:
        codes = tuple(gate.code for gate in self.gates)
        if codes != _FACTOR_GATE_ORDER:
            raise ValueError("factor evaluation gates must match the fixed registry")
        return self


class FactorVersionSummaryRead(StrictResearchApiModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    family: str = Field(min_length=1, max_length=120)
    source_dependencies: list[Literal["price_volume", "market", "sec", "news_ai"]] = Field(
        min_length=1, max_length=4
    )
    expected_direction: Literal[-1, 1]
    primary_horizon: Literal[1, 5, 20, 60]
    code_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_factor_version_id: str | None = Field(default=None, max_length=64)
    created_by_run_id: str | None = Field(default=None, max_length=64)
    created_at: datetime
    latest_evaluation: FactorEvaluationRead | None

    @field_validator("source_dependencies")
    @classmethod
    def require_unique_sources(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("factor source dependencies must be unique")
        return value


class FactorObservationPolicyRead(StrictResearchApiModel):
    as_of: Literal["session_close"]
    lag_sessions: Literal[1]
    missing: None


class FactorVersionDetailRead(StrictResearchApiModel):
    version: FactorVersionSummaryRead
    expression: dict[str, Any]
    observation_policy: FactorObservationPolicyRead
    evaluations: list[FactorEvaluationRead]

    @field_validator("expression")
    @classmethod
    def validate_expression(cls, value: dict[str, Any]) -> dict[str, Any]:
        _validate_public_expression(value)
        return value

    @model_validator(mode="after")
    def validate_evaluation_history(self) -> FactorVersionDetailRead:
        identities = [evaluation.id for evaluation in self.evaluations]
        if len(identities) != len(set(identities)):
            raise ValueError("factor evaluation identities must be unique")
        latest = None if not self.evaluations else self.evaluations[-1]
        if self.version.latest_evaluation != latest:
            raise ValueError("factor latest evaluation does not match its history")
        return self


class FactorEquityPointRead(StrictResearchApiModel):
    session: date
    candidate: float
    spy: float | None = Field(alias="SPY")
    investable_equal_weight: float | None


class FactorBacktestPartitionRead(StrictResearchApiModel):
    partition: Literal[
        "full",
        "walk_forward_1",
        "walk_forward_2",
        "walk_forward_3",
        "walk_forward_4",
        "walk_forward_5",
        "final_holdout",
    ]
    start_session: date
    end_session: date
    metrics: dict[str, Any]
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class FactorEvidenceRead(StrictResearchApiModel):
    factor_version_id: str = Field(min_length=1, max_length=64)
    lifecycle_state: Literal[
        "pending_backtest",
        "backtest_running",
        "qualified_not_active",
        "strategy_candidate",
        "shadow",
        "active",
        "blocked",
        "failed",
        "rejected",
        "inconclusive",
        "degraded",
        "suspended",
        "retired",
    ]
    semantic_trial_count: int = Field(ge=0)
    first_hard_failure: str | None = Field(default=None, max_length=64)
    analytics: dict[str, Any]
    equity: tuple[FactorEquityPointRead, ...]
    partitions: tuple[FactorBacktestPartitionRead, ...]
    benchmarks: tuple[Literal["SPY"], Literal["investable_equal_weight"]]
    strategy_version_id: str | None = Field(default=None, max_length=64)
    backtest_id: str | None = Field(default=None, max_length=64)
    backtest_trial_id: str | None = Field(default=None, max_length=64)


class FactorVersionListResponse(StrictResearchApiModel):
    items: list[FactorVersionSummaryRead]
    next_cursor: str | None = Field(default=None, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("items")
    @classmethod
    def require_unique_factors(
        cls, value: list[FactorVersionSummaryRead]
    ) -> list[FactorVersionSummaryRead]:
        if len(value) != len({item.id for item in value}):
            raise ValueError("factor version identities must be unique")
        return value


class LegacyFactorMetricsRead(StrictResearchApiModel):
    ic: dict[str, float | None]
    rank_ic: dict[str, float | None]
    icir: dict[str, float | None]
    quintile_returns: dict[str, dict[str, float]]
    spread: dict[str, float | None]
    coverage: float
    turnover: float | None
    stability: float | None


class LegacyFactorStudyRead(StrictResearchApiModel):
    id: str = Field(min_length=1, max_length=64)
    snapshot_id: str = Field(min_length=1, max_length=64)
    mode: Literal["demo", "live"]
    factor: str = Field(min_length=1, max_length=80)
    metrics: LegacyFactorMetricsRead
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime


class LegacyFactorStudyListResponse(StrictResearchApiModel):
    items: list[LegacyFactorStudyRead]


class FactorEvaluationListResponse(StrictResearchApiModel):
    items: list[FactorEvaluationRead]
    next_cursor: str | None = Field(default=None, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("items")
    @classmethod
    def require_unique_evaluations(
        cls, value: list[FactorEvaluationRead]
    ) -> list[FactorEvaluationRead]:
        if len(value) != len({item.id for item in value}):
            raise ValueError("factor evaluation identities must be unique")
        return value


class StrategyGateRead(StrictResearchApiModel):
    code: StrategyGateCode
    state: Literal["passed", "failed"]
    actual: float | int | None
    threshold: float | int
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def reject_credential_like_reason(cls, value: str) -> str:
        if _RESEARCH_CREDENTIAL_TEXT.search(value):
            raise ValueError("public strategy gate reason is unsafe")
        return value


class StrategyPromotionMetricsRead(StrictResearchApiModel):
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
    portfolio_valid: Literal[0, 1] | None
    deflated_sharpe_probability: float | None


class BacktestScenarioRead(StrictResearchApiModel):
    code: Literal["base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session"]
    status: Literal["completed", "unavailable"]
    reason_code: str | None = Field(default=None, min_length=1, max_length=80)
    full_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    fold_checksums: list[str] = Field(min_length=5, max_length=5)
    holdout_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    formal_full_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    formal_fold_checksums: list[str] = Field(min_length=5, max_length=5)
    formal_holdout_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("fold_checksums", "formal_fold_checksums")
    @classmethod
    def validate_checksums(cls, value: list[str]) -> list[str]:
        if any(re.fullmatch(r"[0-9a-f]{64}", item) is None for item in value):
            raise ValueError("scenario fold checksum is invalid")
        return value

    @model_validator(mode="after")
    def validate_status_reason(self) -> BacktestScenarioRead:
        if (self.status == "completed") != (self.reason_code is None):
            raise ValueError("scenario status and reason do not agree")
        return self


class StrategyVersionSummaryRead(StrictResearchApiModel):
    id: str = Field(min_length=1, max_length=64)
    parent_version_id: str | None = Field(default=None, max_length=64)
    target_size: int = Field(ge=5, le=40)
    rebalance_rule: Literal["weekly", "biweekly", "monthly"]
    hard_risk_policy_id: Literal["northstar-hard-risk-v1"]
    created_by_run_id: str | None = Field(default=None, max_length=64)
    content_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime
    status: Literal[
        "formal",
        "reference",
        "pending",
        "candidate",
        "validating",
        "rejected",
        "shadow",
        "paper_ready",
        "retired",
        "rollback_pending",
    ]
    backtest_id: str | None = Field(default=None, max_length=64)
    gates: list[StrategyGateRead]
    required_warnings: list[StoredActivationWarningCode]
    activation_eligible: bool
    failure: ResearchFailureRead | None

    @model_validator(mode="after")
    def validate_fixed_promotion_evidence(self) -> StrategyVersionSummaryRead:
        codes = tuple(gate.code for gate in self.gates)
        if codes and codes != _STRATEGY_GATE_ORDER:
            raise ValueError("strategy gates must match the fixed registry")
        if len(self.required_warnings) != len(set(self.required_warnings)):
            raise ValueError("strategy warnings must be unique")
        if self.activation_eligible and (
            not self.gates or any(gate.state != "passed" for gate in self.gates)
        ):
            raise ValueError("activation eligibility requires every fixed gate")
        return self


class StrategyFactorTransformRead(StrictResearchApiModel):
    operator: Literal["identity"]


class StrategyFactorMissingPolicyRead(StrictResearchApiModel):
    missing: None


class StrategyFactorRead(StrictResearchApiModel):
    factor_version_id: str = Field(min_length=1, max_length=64)
    weight: float = Field(gt=0)
    direction: Literal[-1, 1]
    transform: StrategyFactorTransformRead
    missing_policy: StrategyFactorMissingPolicyRead


class StrategyEventRead(StrictResearchApiModel):
    id: str = Field(min_length=1, max_length=64)
    strategy_version_id: str = Field(min_length=1, max_length=64)
    event_type: Literal[
        "created",
        "validation_started",
        "validation_failed",
        "shadow_started",
        "paper_ready",
        "activation_requested",
        "activated",
        "superseded",
        "rejected",
        "rollback_requested",
        "reactivated",
    ]
    actor_type: Literal["system", "agent", "user"]
    actor_id: str | None = Field(default=None, max_length=128)
    created_at: datetime


class StrategyVersionDetailRead(StrictResearchApiModel):
    version: StrategyVersionSummaryRead
    factors: list[StrategyFactorRead]
    events: list[StrategyEventRead]
    scenarios: list[BacktestScenarioRead]
    metrics: StrategyPromotionMetricsRead | None

    @model_validator(mode="after")
    def validate_fixed_scenario_evidence(self) -> StrategyVersionDetailRead:
        codes = tuple(scenario.code for scenario in self.scenarios)
        if codes and codes != _PROMOTION_SCENARIO_ORDER:
            raise ValueError("strategy scenarios must match the fixed protocol")
        has_evidence = self.version.backtest_id is not None
        if (
            bool(self.scenarios) is not has_evidence
            or (self.metrics is not None) is not has_evidence
            or bool(self.version.gates) is not has_evidence
        ):
            raise ValueError("strategy backtest evidence is incomplete")
        factor_ids = [factor.factor_version_id for factor in self.factors]
        if not factor_ids or len(factor_ids) != len(set(factor_ids)):
            raise ValueError("strategy factors must be nonempty and unique")
        if not math.isclose(sum(factor.weight for factor in self.factors), 1.0, abs_tol=1e-12):
            raise ValueError("strategy factor weights must sum to one")
        event_ids = [event.id for event in self.events]
        if len(event_ids) != len(set(event_ids)) or any(
            event.strategy_version_id != self.version.id for event in self.events
        ):
            raise ValueError("strategy events must be unique and version-bound")
        return self


class StrategyVersionListResponse(StrictResearchApiModel):
    items: list[StrategyVersionSummaryRead]
    next_cursor: str | None = Field(default=None, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("items")
    @classmethod
    def require_unique_strategies(
        cls, value: list[StrategyVersionSummaryRead]
    ) -> list[StrategyVersionSummaryRead]:
        if len(value) != len({item.id for item in value}):
            raise ValueError("strategy version identities must be unique")
        return value


class ValueDiffIntRead(StrictResearchApiModel):
    formal: int
    candidate: int


class ValueDiffStringRead(StrictResearchApiModel):
    formal: str
    candidate: str


class ValueDiffFloatRead(StrictResearchApiModel):
    formal: float
    candidate: float


class FactorChangeRead(StrictResearchApiModel):
    factor_version_id: str = Field(min_length=1, max_length=64)
    formal_weight: float | None
    candidate_weight: float | None
    formal_direction: Literal[-1, 1] | None
    candidate_direction: Literal[-1, 1] | None


class HoldingWeightRead(StrictResearchApiModel):
    ticker: str = Field(pattern=r"^[A-Z0-9][A-Z0-9.-]{0,15}$")
    weight: float = Field(ge=0, le=1)


class HoldingDiffRead(StrictResearchApiModel):
    formal: list[HoldingWeightRead]
    candidate: list[HoldingWeightRead]


class StrategyVersionDiffRead(StrictResearchApiModel):
    formal_strategy_version_id: str = Field(min_length=1, max_length=64)
    candidate_strategy_version_id: str = Field(min_length=1, max_length=64)
    factor_changes: list[FactorChangeRead]
    target_size: ValueDiffIntRead
    rebalance_rule: ValueDiffStringRead
    holdings: HoldingDiffRead
    cash: ValueDiffFloatRead
    turnover: ValueDiffFloatRead
    evidence_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class ActiveStrategyRead(StrictResearchApiModel):
    mode: Literal["live"]
    strategy_version_id: str = Field(min_length=1, max_length=64)
    activation_event_id: str = Field(min_length=1, max_length=64)
    activation_id: str = Field(min_length=1, max_length=64)
    rollback_eligible: bool
    lock_version: int = Field(ge=0)
    updated_at: datetime


class StrategyActivationRead(StrictResearchApiModel):
    id: str = Field(min_length=1, max_length=64)
    mode: Literal["live"]
    strategy_version_id: str = Field(min_length=1, max_length=64)
    replaced_strategy_version_id: str | None = Field(default=None, max_length=64)
    request_event_id: str | None = Field(default=None, max_length=64)
    approved_by: str = Field(min_length=1, max_length=128)
    approved_at: datetime
    evidence_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    effective_snapshot_id: str | None = Field(default=None, max_length=64)
    effective_signal_batch_id: str | None = Field(default=None, max_length=64)
    rollback_of_activation_id: str | None = Field(default=None, max_length=64)
    state: Literal["pending", "activated", "failed", "cancelled", "superseded"]
    warnings: list[StoredActivationWarningCode]
    note: str = Field(min_length=1, max_length=1000)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
    safe_error: ResearchFailureRead | None
    created_at: datetime
    activated_at: datetime | None

    @field_validator("approved_by", "note")
    @classmethod
    def reject_credential_like_activation_text(cls, value: str) -> str:
        if _RESEARCH_CREDENTIAL_TEXT.search(value):
            raise ValueError("public activation text is unsafe")
        return value

    @field_validator("warnings")
    @classmethod
    def require_unique_warnings(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("activation warnings must be unique")
        return value

    @model_validator(mode="after")
    def validate_state_outcome(self) -> StrategyActivationRead:
        if self.state == "pending" and (
            self.activated_at is not None or self.safe_error is not None
        ):
            raise ValueError("pending activation outcome is invalid")
        if self.state == "activated" and (self.activated_at is None or self.safe_error is not None):
            raise ValueError("activated activation outcome is invalid")
        if self.state == "failed" and (self.activated_at is not None or self.safe_error is None):
            raise ValueError("failed activation outcome is invalid")
        if self.state in {"cancelled", "superseded"} and (
            self.activated_at is not None or self.safe_error is not None
        ):
            raise ValueError("terminal activation outcome is invalid")
        return self


class ResearchOverviewResponse(StrictResearchApiModel):
    active_strategy: ActiveStrategyRead
    pending_activation: StrategyActivationRead | None
    factors: list[FactorVersionSummaryRead]
    strategies: list[StrategyVersionSummaryRead]

    @model_validator(mode="after")
    def require_unique_overview_versions(self) -> ResearchOverviewResponse:
        if len(self.factors) != len({item.id for item in self.factors}):
            raise ValueError("overview factor identities must be unique")
        if len(self.strategies) != len({item.id for item in self.strategies}):
            raise ValueError("overview strategy identities must be unique")
        return self


class StrategyActivationRequest(StrictResearchApiModel):
    warnings: list[ActivationWarningCode] = Field(default_factory=list, max_length=4)
    note: str = Field(min_length=1, max_length=1000)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")

    @field_validator("warnings")
    @classmethod
    def require_unique_warnings(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("activation warnings must be unique")
        return value

    @field_validator("note")
    @classmethod
    def normalize_activation_note(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or _RESEARCH_CREDENTIAL_TEXT.search(normalized):
            raise ValueError("activation note is invalid")
        return normalized


class StrategyRollbackRequest(StrictResearchApiModel):
    note: str = Field(min_length=1, max_length=1000)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")

    @field_validator("note")
    @classmethod
    def normalize_rollback_note(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or _RESEARCH_CREDENTIAL_TEXT.search(normalized):
            raise ValueError("rollback note is invalid")
        return normalized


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


class ProviderCredentialFieldRead(StrictApiModel):
    field: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    label: str = Field(min_length=1, max_length=100)
    secret: bool
    required: bool


class ProviderConfigurationRead(StrictApiModel):
    provider_id: ProviderId
    display_name: str = Field(min_length=1, max_length=100)
    registration_url: str = Field(pattern=r"^https://\S+$", max_length=2048)
    help_url: str = Field(pattern=r"^https://\S+$", max_length=2048)
    capabilities: list[str] = Field(min_length=1, max_length=16)
    credential_fields: list[ProviderCredentialFieldRead] = Field(max_length=8)
    required: bool
    enabled: bool
    non_secret: dict[str, str | bool | int | float | None] = Field(max_length=8)
    secret_present: dict[str, bool] = Field(max_length=8)
    secret_suffix: dict[str, str | None] = Field(max_length=8)
    updated_at: datetime | None


class ProviderConfigurationResponse(StrictApiModel):
    items: list[ProviderConfigurationRead] = Field(min_length=16, max_length=16)


class ProviderConfigurationUpdateRequest(StrictApiModel):
    enabled: bool
    non_secret: dict[str, str | bool | int | float | None] = Field(max_length=8)
    secret_suffix: dict[str, str | None] = Field(max_length=8)


class SafeQuotaRead(StrictApiModel):
    credits_used: int = Field(ge=0)
    credits_left: int | None = Field(default=None, ge=0)
    resets_at: datetime | None = None


class SafeProviderErrorRead(StrictApiModel):
    code: Literal[
        "credential_missing",
        "authentication_failed",
        "entitlement_missing",
        "rate_limited",
        "network_unavailable",
        "schema_changed",
        "internal_failure",
    ]
    retryable: bool
    retry_at: datetime | None = None


class ProviderConnectionResponse(StrictApiModel):
    provider_id: ProviderId
    state: Literal["healthy", "degraded", "unavailable", "unconfigured"]
    capabilities: dict[str, Literal["available", "unavailable", "unknown"]] = Field(
        min_length=1, max_length=16
    )
    quota: SafeQuotaRead | None
    checked_at: datetime
    error: SafeProviderErrorRead | None


class SafeDesktopBlocker(StrictApiModel):
    code: Literal[
        "profile_missing",
        "credential_missing",
        "provider_unhealthy",
        "terms_missing",
        "terms_changed",
        "bootstrap_in_progress",
        "rate_limited",
        "critical_task_failed",
    ]
    provider_id: str | None
    requirement_id: str | None
    recovery_action: Literal[
        "complete_profile",
        "configure_provider",
        "test_provider",
        "confirm_terms",
        "wait_until_retry",
        "retry_task",
    ]


class DesktopOnboardingRead(StrictApiModel):
    current_step: Literal["profile", "providers", "terms", "bootstrap", "complete"]
    profile_ready: bool
    providers_ready: bool
    terms_ready: bool
    bootstrap_ready: bool
    blockers: list[SafeDesktopBlocker]


class DesktopOnboardingUpdateRequest(StrictApiModel):
    requested_step: Literal["profile", "providers", "terms", "bootstrap", "complete"]


class DesktopActiveOperation(StrictApiModel):
    id: str = Field(min_length=1, max_length=128)
    state: str = Field(min_length=1, max_length=32)


class DesktopTaskSummary(StrictApiModel):
    total: int = Field(ge=0)
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    rate_limited: int = Field(ge=0)
    current_symbol: str | None
    next_retry_at: datetime | None
    active_operation: DesktopActiveOperation | None
    paused: bool
    blockers: list[SafeDesktopBlocker]


class DesktopTaskPauseRequest(StrictApiModel):
    paused: bool


class DataAuthorityAvailability(StrictApiModel):
    live_decision: bool
    historical_backtest: bool


class DataAuthorityExclusionRead(StrictApiModel):
    ticker: str
    code: str


class ActiveDataAuthorityResponse(StrictApiModel):
    snapshot_id: str
    authority_manifest_checksums: dict[str, str]
    formal_data_available: DataAuthorityAvailability
    as_of: datetime | None
    sources: list[str]
    exclusions: list[DataAuthorityExclusionRead]


AuthorityReasonCode = Literal[
    "license_missing",
    "reauthorization_required",
    "rate_limited",
    "bootstrap_in_progress",
    "provider_unavailable",
    "schema_changed",
    "evidence_mismatch",
    "point_in_time_incomplete",
]


class DataAuthorityProgressRead(StrictApiModel):
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    next_retry_at: datetime | None


class DataAuthorityBlockerRead(StrictApiModel):
    code: AuthorityReasonCode
    provider: str | None
    dataset: str | None
    ticker: str | None


class DataAuthoritySourceRead(StrictApiModel):
    provider: str
    dataset: str
    role: str
    state: Literal["ready", "awaiting", "blocked", "stale"]
    latest_available_at: datetime | None


class DataAuthorityStatusResponse(StrictApiModel):
    state: Literal[
        "ready",
        "partial",
        "using_last_qualified",
        "license_missing",
        "reauthorization_required",
        "rate_limited",
        "bootstrap_in_progress",
        "provider_unavailable",
        "schema_changed",
        "evidence_mismatch",
        "point_in_time_incomplete",
    ]
    active_snapshot_id: str | None
    as_of: datetime | None
    latest_session: str | None
    snapshot_age_seconds: int | None = Field(default=None, ge=0)
    progress: DataAuthorityProgressRead
    blockers: list[DataAuthorityBlockerRead]
    sources: list[DataAuthoritySourceRead] = Field(max_length=8)


class DataUsageGrantRequest(StrictApiModel):
    provider: str = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    dataset: str = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    license_attestation_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    permissions: list[
        Literal["live_decision", "historical_backtest", "raw_storage", "derived_storage"]
    ] = Field(min_length=1, max_length=4)


class DataUsageGrantRead(StrictApiModel):
    provider: str
    dataset: str
    license_attestation_id: str
    permissions: list[
        Literal["live_decision", "historical_backtest", "raw_storage", "derived_storage"]
    ]
    expires_at: datetime
    checksum: str


class DataAuthorityRequirementRead(StrictApiModel):
    requirement_id: str = Field(
        min_length=3,
        max_length=257,
        pattern=r"^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$",
    )
    provider: str = Field(min_length=1, max_length=128)
    dataset: str = Field(min_length=1, max_length=128)
    terms_url: str = Field(min_length=9, max_length=2048, pattern=r"^https://\S+$")
    permissions: list[
        Literal["live_decision", "historical_backtest", "raw_storage", "derived_storage"]
    ] = Field(min_length=1, max_length=4)
    required: bool = True
    document_checksum: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    captured_at: datetime | None = None
    confirmed_until: datetime | None = None


class DataAuthorityRequirementsResponse(StrictApiModel):
    items: list[DataAuthorityRequirementRead] = Field(max_length=10)


class DataAuthorityTermsRefreshRequest(StrictApiModel):
    requirement_ids: list[str] = Field(default_factory=list, max_length=10)


class DataAuthorityConfirmationRequest(StrictApiModel):
    requirement_id: str = Field(
        min_length=3,
        max_length=257,
        pattern=r"^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$",
    )
    document_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: datetime
    confirmed: Literal[True]

    @field_validator("expires_at", mode="before")
    @classmethod
    def parse_authority_expiry(cls, value: object) -> object:
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return value
        return value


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


CapitalReadinessState = Literal[
    "blocked", "historically_qualified", "shadow_observing", "capital_reference_ready"
]
CapitalGateCode = Literal[
    "live_only",
    "historical_promotion",
    "authoritative_data",
    "qlib_baselines",
    "qlib_incremental_rank_ic",
    "qlib_seed_stability",
    "deflated_sharpe",
    "backtest_overfitting",
    "execution_calibration",
    "stress_tests",
    "shadow_observations",
    "shadow_duration",
    "shadow_tracking_error",
    "unresolved_warnings",
]
CapitalGateValue = bool | int | float | str | list[str] | None


class CapitalAuthorityRequest(StrictResearchApiModel):
    strategy_version_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$",
    )
    context_snapshot_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$",
    )


class ExecutionObservationRequest(StrictResearchApiModel):
    strategy_version_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$",
    )
    signal_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$",
    )
    executed_at: datetime
    shares: float = Field(gt=0, le=1_000_000_000)
    fill_price: float = Field(gt=0, le=1_000_000_000)
    fees: float = Field(ge=0, le=1_000_000_000)

    @field_validator("executed_at", mode="before")
    @classmethod
    def parse_executed_at(cls, value: object) -> object:
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return value
        return value


class DataLicenseAttestationRequest(StrictResearchApiModel):
    provider: str = Field(min_length=1, max_length=128)
    terms_url: str = Field(min_length=9, max_length=2048, pattern=r"^https://[^?#]+$")
    document_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: datetime
    private_research_permitted: Literal[True]

    @field_validator("expires_at", mode="before")
    @classmethod
    def parse_expires_at(cls, value: object) -> object:
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return value
        return value


class DataLicenseAttestationRead(StrictResearchApiModel):
    id: str
    provider: str
    usage_scope: Literal["private_research"]
    terms_url: str
    document_checksum: str
    private_research_permitted: Literal[True]
    source: Literal["user_attested"]
    checksum: str
    expires_at: datetime
    created_at: datetime


class ExecutionObservationRead(StrictResearchApiModel):
    id: str
    strategy_version_id: str
    signal_id: str
    executed_at: datetime
    shares: float
    reference_price: float
    fill_price: float
    fees: float
    source: Literal["user_confirmed"]
    checksum: str
    created_at: datetime


class CapitalReadinessGateRead(StrictResearchApiModel):
    code: CapitalGateCode
    passed: bool
    actual: CapitalGateValue
    required: CapitalGateValue


class CapitalReadinessMetricsRead(StrictResearchApiModel):
    qlib_status: Literal["not_run", "completed", "unavailable", "failed"]
    qlib_reason: (
        Literal[
            "qlib_not_installed",
            "qlib_worker_failed",
            "qlib_worker_timeout",
            "qlib_result_invalid",
            "authoritative_vwap_unavailable",
            "corporate_action_evidence_unavailable",
            "insufficient_qlib_history",
        ]
        | None
    )
    qlib_incremental_rank_ic: float | None
    qlib_seed_runs: int
    dsr_probability: float | None
    pbo_probability: float | None
    execution_status: Literal["completed", "unavailable"]
    execution_observations: int
    execution_rmse: float | None
    regime_status: Literal["completed", "unavailable"]
    shadow_observations: int
    shadow_sessions: int
    shadow_tracking_error: float | None
    warnings: list[
        Literal[
            "missing_delisted_prices",
            "missing_corporate_actions",
            "missing_authoritative_vwap",
            "insufficient_shadow_history",
            "execution_model_uncalibrated",
            "provider_license_unverified",
        ]
    ] = Field(max_length=6)
    required_license_providers: list[str] = Field(max_length=32)
    missing_license_providers: list[str] = Field(max_length=32)

    @model_validator(mode="after")
    def validate_metrics(self) -> CapitalReadinessMetricsRead:
        if len(set(self.warnings)) != len(self.warnings):
            raise ValueError("capital warnings must be unique")
        if (
            self.required_license_providers != sorted(set(self.required_license_providers))
            or self.missing_license_providers != sorted(set(self.missing_license_providers))
            or not set(self.missing_license_providers).issubset(self.required_license_providers)
            or bool(self.missing_license_providers)
            != ("provider_license_unverified" in self.warnings)
        ):
            raise ValueError("capital license providers are invalid")
        if self.qlib_seed_runs < 0 or self.qlib_seed_runs > 20:
            raise ValueError("Qlib seed count is invalid")
        if self.qlib_status in {"not_run", "completed"} and self.qlib_reason is not None:
            raise ValueError("Qlib status/reason is invalid")
        if self.qlib_status in {"unavailable", "failed"} and self.qlib_reason is None:
            raise ValueError("Qlib status/reason is invalid")
        for value in (self.dsr_probability, self.pbo_probability):
            if value is not None and not 0 <= value <= 1:
                raise ValueError("capital probability is invalid")
        if (
            min(
                self.execution_observations,
                self.shadow_observations,
                self.shadow_sessions,
            )
            < 0
        ):
            raise ValueError("capital observation count is invalid")
        return self


class CapitalReadinessRead(StrictResearchApiModel):
    id: str
    strategy_version_id: str
    context_snapshot_id: str
    qlib_run_id: str | None
    policy_version: Literal["capital-reference-v1"]
    state: CapitalReadinessState
    ready: bool
    metrics: CapitalReadinessMetricsRead
    gates: list[CapitalReadinessGateRead]
    checksum: str
    created_at: datetime

    @model_validator(mode="after")
    def validate_assessment(self) -> CapitalReadinessRead:
        codes = [gate.code for gate in self.gates]
        expected = [
            "live_only",
            "historical_promotion",
            "authoritative_data",
            "qlib_baselines",
            "qlib_incremental_rank_ic",
            "qlib_seed_stability",
            "deflated_sharpe",
            "backtest_overfitting",
            "execution_calibration",
            "stress_tests",
            "shadow_observations",
            "shadow_duration",
            "shadow_tracking_error",
            "unresolved_warnings",
        ]
        if codes != expected:
            raise ValueError("capital readiness gates are incomplete or out of order")
        if self.ready != (self.state == "capital_reference_ready"):
            raise ValueError("capital readiness state is inconsistent")
        return self


class CapitalReadinessLatestResponse(StrictResearchApiModel):
    assessment: CapitalReadinessRead | None


class QlibValidationSummaryRead(StrictResearchApiModel):
    id: str
    strategy_version_id: str
    context_snapshot_id: str
    feature_family: Literal["qlib-alpha158-v1"]
    status: Literal["completed", "unavailable", "failed"]
    reason_code: (
        Literal[
            "qlib_not_installed",
            "qlib_worker_failed",
            "qlib_worker_timeout",
            "qlib_result_invalid",
            "authoritative_vwap_unavailable",
            "corporate_action_evidence_unavailable",
            "insufficient_qlib_history",
        ]
        | None
    )
    qlib_version: str | None
    seed_count: int
    incremental_rank_ic: float | None
    median_lightgbm_rank_ic: float | None
    linear_rank_ic: float | None
    created_at: datetime

    @model_validator(mode="after")
    def validate_summary(self) -> QlibValidationSummaryRead:
        if self.status == "completed":
            if self.reason_code is not None or self.seed_count != 20:
                raise ValueError("completed Qlib summary is invalid")
        elif self.reason_code is None or self.seed_count != 0:
            raise ValueError("incomplete Qlib summary is invalid")
        return self


class QlibValidationStatusRead(StrictResearchApiModel):
    installed: bool
    required_for_capital_reference: Literal[True]
    message: str
    latest: QlibValidationSummaryRead | None


class OperationsCurrentRunRead(StrictResearchApiModel):
    id: str = Field(min_length=1, max_length=64)
    target_session: date
    status: Literal["queued", "running", "succeeded", "partial", "failed", "skipped"]
    phases: list[str] = Field(max_length=11)


class OperationsEvidenceRead(StrictResearchApiModel):
    state: Literal["unavailable", "partial", "stale", "healthy"]
    sip: Literal["unavailable", "stale", "healthy"]
    corporate_actions: Literal["unavailable", "partial", "stale", "healthy"]
    sec: Literal["unavailable", "stale", "healthy"]
    latest_receipt_at: datetime | None


class OperationsBackupRead(StrictResearchApiModel):
    state: Literal["unavailable", "stale", "healthy"]
    latest_backup_id: str | None = Field(default=None, max_length=64)
    last_verified_at: datetime | None


class OperationsMaturityRead(StrictResearchApiModel):
    monthly_observations: int = Field(ge=0, le=100_000)
    monthly_required: Literal[20]
    shadow_sessions: int = Field(ge=0, le=100_000)
    shadow_required: Literal[63]


class OperationsStatusRead(StrictResearchApiModel):
    service: Literal["running"]
    runner: Literal["idle", "queued", "running", "failed"]
    last_completed_session: date | None
    current_run: OperationsCurrentRunRead | None
    next_due_at: datetime
    evidence: OperationsEvidenceRead
    backup: OperationsBackupRead
    maturity: OperationsMaturityRead
    limitations: list[
        Literal[
            "sip_evidence_unavailable",
            "corporate_action_evidence_unavailable",
            "sec_evidence_unavailable",
            "backup_unavailable",
            "observations_immature",
        ]
    ] = Field(max_length=5)
    generated_at: datetime


FactorDiscoveryCandidateState = Literal[
    "registered",
    "development_running",
    "development_completed",
    "judge_locked",
    "qualified",
    "rejected",
    "blocked",
    "failed",
]


class FactorDiscoveryCreateRequest(StrictResearchApiModel):
    template_id: Literal["northstar-public-evidence-ten-v1"]
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class FactorDiscoveryCandidateRead(StrictResearchApiModel):
    id: str
    sequence: int = Field(ge=1, le=10)
    name: str
    family: str
    factor_version_id: str
    trial_attempt_id: str
    recipe_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: FactorDiscoveryCandidateState
    development_evaluation_id: str | None
    evaluation_id: str | None
    safe_failure_code: str | None
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class FactorDiscoveryCountsRead(StrictResearchApiModel):
    qualified: int = Field(ge=0, le=10)
    rejected: int = Field(ge=0, le=10)
    blocked: int = Field(ge=0, le=10)
    failed: int = Field(ge=0, le=10)


class FactorDiscoveryBlendRead(StrictResearchApiModel):
    state: Literal[
        "created",
        "blocked_insufficient_families",
        "blocked_evidence_incomplete",
        "blocked_strategy_validation_failed",
    ]
    included_factor_ids: list[str] = Field(max_length=10)
    weights: dict[str, float]
    excluded: dict[str, str]
    correlation_evidence_checksum: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_evaluation_ids: list[str] = Field(default_factory=list, max_length=10)
    source_evaluations: dict[str, str] = Field(default_factory=dict)
    development_sessions_checksum: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    safe_failure_code: str | None = None
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class FactorDiscoveryBatchRead(StrictResearchApiModel):
    id: str
    template_id: Literal["northstar-public-evidence-ten-v1"]
    template_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    context_snapshot_id: str
    state: Literal["registered", "running", "completed", "partial", "failed"]
    counts: FactorDiscoveryCountsRead
    candidates: list[FactorDiscoveryCandidateRead] = Field(min_length=10, max_length=10)
    blend: FactorDiscoveryBlendRead | None
    challenger_strategy_version_id: str | None
    strategy_lifecycle_state: str | None
    backtest_id: str | None
    strategy_failure_code: str | None
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime


class FactorDiscoveryBatchListRead(StrictResearchApiModel):
    items: list[FactorDiscoveryBatchRead]
    next_cursor: str | None
