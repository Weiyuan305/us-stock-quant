from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class ProviderConfigurationORM(Base):
    __tablename__ = "provider_configurations"
    __table_args__ = (
        CheckConstraint("enabled IN (0, 1)", name="ck_provider_configuration_enabled"),
    )
    provider_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    non_secret_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    secret_present_json: Mapped[dict[str, bool]] = mapped_column(JSON)
    secret_suffix_json: Mapped[dict[str, str | None]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DesktopSettingORM(Base):
    __tablename__ = "desktop_settings"
    setting_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OnboardingCheckpointORM(Base):
    __tablename__ = "onboarding_checkpoints"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'verified', 'blocked')",
            name="ck_onboarding_checkpoint_status",
        ),
    )
    checkpoint_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DataSnapshotORM(Base):
    __tablename__ = "data_snapshots"
    __table_args__ = (
        CheckConstraint("mode IN ('demo', 'live')", name="ck_snapshot_mode"),
        CheckConstraint(
            "state IN ('fresh', 'stale', 'blocked', 'partial')", name="ck_snapshot_state"
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(8), index=True)
    state: Mapped[str] = mapped_column(String(16))
    latest_session: Mapped[date] = mapped_column(Date)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DataFileORM(Base):
    __tablename__ = "data_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("data_snapshots.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(40))
    relative_path: Mapped[str] = mapped_column(Text)
    row_count: Mapped[int] = mapped_column(Integer)
    checksum: Mapped[str] = mapped_column(String(64))


class RunORM(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(16), index=True)
    progress: Mapped[float] = mapped_column(Float, default=0)
    result_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RunRequestORM(Base):
    __tablename__ = "run_requests"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    request_json: Mapped[dict[str, Any]] = mapped_column(JSON)


class QuantResearchRunORM(Base):
    __tablename__ = "quant_research_runs"
    __table_args__ = (
        CheckConstraint("mode = 'live'", name="ck_quant_research_run_live_mode"),
        CheckConstraint(
            "state IN ('queued', 'running', 'awaiting_approval', 'paused', "
            "'cancel_requested', 'stopped_early', 'succeeded', 'rejected', 'cancelled', 'failed')",
            name="ck_quant_research_run_state",
        ),
        CheckConstraint(
            "max_rounds >= 3 AND max_rounds <= 20",
            name="ck_quant_research_run_round_budget",
        ),
        CheckConstraint(
            "completed_rounds >= 0 AND completed_rounds <= max_rounds",
            name="ck_quant_research_run_completed_rounds",
        ),
        CheckConstraint(
            "runtime_round_offset >= 0 AND runtime_round_offset <= max_rounds",
            name="ck_quant_research_run_runtime_offset",
        ),
        CheckConstraint(
            "formal_state IN ('pending', 'agent_running', 'agent_completed', "
            "'formalizing', 'candidate_completed', 'strategy_compiled', 'completed')",
            name="ck_quant_research_run_formal_state",
        ),
        CheckConstraint(
            "execution_fence >= 0",
            name="ck_quant_research_run_execution_fence",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(8), default="live", index=True)
    question: Mapped[str] = mapped_column(String(2000))
    max_rounds: Mapped[int] = mapped_column(Integer)
    include_trading_reports: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String(24), index=True)
    current_node: Mapped[str] = mapped_column(String(64))
    completed_rounds: Mapped[int] = mapped_column(Integer, default=0)
    runtime_round_offset: Mapped[int] = mapped_column(Integer, default=0)
    formal_state: Mapped[str] = mapped_column(String(32), default="pending")
    execution_owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    execution_fence: Mapped[int] = mapped_column(Integer, default=0)
    context_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    campaign_id: Mapped[str | None] = mapped_column(String(96), nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    report_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    formal_factor_version_ids_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    formal_evaluation_ids_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    formal_strategy_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchContextSnapshotORM(Base):
    __tablename__ = "research_context_snapshots"
    __table_args__ = (UniqueConstraint("run_id", name="uq_research_context_run"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="CASCADE"), index=True
    )
    checksum: Mapped[str] = mapped_column(String(64))
    relative_path: Mapped[str] = mapped_column(Text)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class QuantResearchTimelineORM(Base):
    __tablename__ = "quant_research_timeline"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_quant_research_timeline_sequence"),
        CheckConstraint("sequence >= 1", name="ck_quant_research_timeline_sequence"),
    )
    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="CASCADE"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(String(1000))
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ScreeningORM(Base):
    __tablename__ = "screenings"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_screening_idempotency"),
        CheckConstraint("mode IN ('demo', 'live')", name="ck_screening_mode"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("data_snapshots.id"), index=True)
    mode: Mapped[str] = mapped_column(String(8))
    session: Mapped[date] = mapped_column(Date)
    strategy: Mapped[str] = mapped_column(String(80))
    strategy_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PortfolioORM(Base):
    __tablename__ = "portfolios"
    __table_args__ = (
        CheckConstraint(
            "cash_balance_cents IS NULL OR cash_balance_cents >= 0",
            name="ck_portfolio_cash_balance_nonnegative",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(8))
    cash_balance_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PositionORM(Base):
    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("portfolio_id", "ticker", name="uq_position_ticker"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    portfolio_id: Mapped[str] = mapped_column(ForeignKey("portfolios.id", ondelete="CASCADE"))
    ticker: Mapped[str] = mapped_column(String(16))
    shares: Mapped[float] = mapped_column(Float)
    cost_basis: Mapped[float | None] = mapped_column(Float, nullable=True)


class InvestmentAccountORM(Base):
    __tablename__ = "investment_accounts"
    __table_args__ = (
        UniqueConstraint("portfolio_id", name="uq_investment_account_portfolio"),
        CheckConstraint("currency = 'USD'", name="ck_investment_account_currency"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    portfolio_id: Mapped[str | None] = mapped_column(
        ForeignKey("portfolios.id", ondelete="RESTRICT"), nullable=True
    )
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccountTransactionORM(Base):
    __tablename__ = "account_transactions"
    __table_args__ = (
        UniqueConstraint("account_id", "sequence", name="uq_account_transaction_sequence"),
        UniqueConstraint(
            "account_id", "idempotency_key", name="uq_account_transaction_idempotency"
        ),
        CheckConstraint("sequence >= 1", name="ck_account_transaction_sequence"),
        CheckConstraint("currency = 'USD'", name="ck_account_transaction_currency"),
        Index("ix_account_transactions_account_occurred", "account_id", "occurred_at"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("investment_accounts.id", ondelete="RESTRICT")
    )
    sequence: Mapped[int] = mapped_column(Integer)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    type: Mapped[str] = mapped_column(String(32))
    ticker: Mapped[str | None] = mapped_column(String(16), nullable=True)
    quantity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    price: Mapped[str | None] = mapped_column(String(64), nullable=True)
    amount: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    reversal_of: Mapped[str | None] = mapped_column(
        ForeignKey("account_transactions.id", ondelete="RESTRICT"), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TransactionImportORM(Base):
    __tablename__ = "transaction_imports"
    __table_args__ = (
        UniqueConstraint("account_id", "checksum", name="uq_transaction_import_checksum"),
        CheckConstraint("row_count >= 1", name="ck_transaction_import_row_count"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("investment_accounts.id", ondelete="RESTRICT")
    )
    source: Mapped[str] = mapped_column(String(24))
    checksum: Mapped[str] = mapped_column(String(64))
    row_count: Mapped[int] = mapped_column(Integer)
    transaction_ids_json: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccountDailySnapshotORM(Base):
    __tablename__ = "account_daily_snapshots"
    __table_args__ = (UniqueConstraint("checksum", name="uq_account_daily_snapshot_checksum"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("investment_accounts.id", ondelete="RESTRICT")
    )
    session: Mapped[date] = mapped_column(Date)
    ledger_sequence: Mapped[int] = mapped_column(Integer)
    state_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExecutionProfileORM(Base):
    __tablename__ = "execution_profiles"
    __table_args__ = (
        UniqueConstraint("account_id", "version", name="uq_execution_profile_version"),
        UniqueConstraint("account_id", "checksum", name="uq_execution_profile_checksum"),
        CheckConstraint("version >= 1", name="ck_execution_profile_version"),
        CheckConstraint(
            "share_mode IN ('whole','fractional')", name="ck_execution_profile_share_mode"
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("investment_accounts.id", ondelete="RESTRICT")
    )
    version: Mapped[int] = mapped_column(Integer)
    share_mode: Mapped[str] = mapped_column(String(16))
    quantity_increment: Mapped[str] = mapped_column(String(64))
    minimum_order_notional: Mapped[str] = mapped_column(String(64))
    cash_buffer_ratio: Mapped[str] = mapped_column(String(64))
    rebalance_band_ratio: Mapped[str] = mapped_column(String(64))
    fee_fixed: Mapped[str] = mapped_column(String(64))
    fee_rate: Mapped[str] = mapped_column(String(64))
    allow_unsettled_sale_proceeds: Mapped[bool] = mapped_column(Boolean)
    single_trade_risk_ratio: Mapped[str] = mapped_column(String(64), server_default="0.02")
    daily_loss_halt_ratio: Mapped[str] = mapped_column(String(64), server_default="0.05")
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccountActiveExecutionProfileORM(Base):
    __tablename__ = "account_active_execution_profiles"
    account_id: Mapped[str] = mapped_column(
        ForeignKey("investment_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("execution_profiles.id", ondelete="RESTRICT"), unique=True
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HoldingInstrumentORM(Base):
    __tablename__ = "holding_instruments"
    __table_args__ = (
        CheckConstraint(
            "listing_state IN ('active', 'inactive', 'unknown')",
            name="ck_holding_instrument_listing_state",
        ),
    )
    ticker: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    exchange: Mapped[str] = mapped_column(String(120))
    sector: Mapped[str] = mapped_column(String(120))
    cik: Mapped[str | None] = mapped_column(String(10), nullable=True)
    listing_state: Mapped[str] = mapped_column(String(16))
    identity_source: Mapped[str] = mapped_column(String(40))
    validated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HoldingDataSnapshotORM(Base):
    __tablename__ = "holding_data_snapshots"
    __table_args__ = (
        UniqueConstraint("ticker", "checksum", name="uq_holding_snapshot_ticker_checksum"),
        CheckConstraint("first_session <= last_session", name="ck_holding_snapshot_session_order"),
        Index(
            "uq_holding_snapshot_active_ticker",
            "ticker",
            unique=True,
            sqlite_where=text("active = 1"),
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(
        ForeignKey("holding_instruments.ticker", ondelete="RESTRICT"), index=True
    )
    checksum: Mapped[str] = mapped_column(String(64))
    first_session: Mapped[date] = mapped_column(Date)
    last_session: Mapped[date] = mapped_column(Date)
    sources_json: Mapped[dict[str, str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, default=False)


class HoldingBarORM(Base):
    __tablename__ = "holding_bars"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "ticker", "session", name="uq_holding_bar_session"),
        CheckConstraint(
            "open > 0 AND high > 0 AND low > 0 AND close > 0 "
            "AND adjustment_factor > 0 AND adjusted_open > 0 "
            "AND adjusted_high > 0 AND adjusted_low > 0 AND adjusted_close > 0 "
            "AND volume >= 0",
            name="ck_holding_bar_values",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("holding_data_snapshots.id", ondelete="CASCADE"), index=True
    )
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    session: Mapped[date] = mapped_column(Date)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    adjustment_factor: Mapped[float] = mapped_column(Float)
    adjusted_open: Mapped[float] = mapped_column(Float)
    adjusted_high: Mapped[float] = mapped_column(Float)
    adjusted_low: Mapped[float] = mapped_column(Float)
    adjusted_close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(40))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HoldingFundamentalORM(Base):
    __tablename__ = "holding_fundamentals"
    __table_args__ = (
        CheckConstraint(
            "factor_coverage >= 0 AND factor_coverage <= 1",
            name="ck_holding_fundamental_coverage",
        ),
    )
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("holding_data_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    return_on_equity: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    free_cash_flow_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    debt_to_equity: Mapped[float | None] = mapped_column(Float, nullable=True)
    earnings_yield: Mapped[float | None] = mapped_column(Float, nullable=True)
    free_cash_flow_yield: Mapped[float | None] = mapped_column(Float, nullable=True)
    factor_coverage: Mapped[float] = mapped_column(Float)
    provider: Mapped[str] = mapped_column(String(40))


class PortfolioHoldingSyncORM(Base):
    __tablename__ = "portfolio_holding_syncs"
    __table_args__ = (
        UniqueConstraint("portfolio_id", "ticker", name="uq_portfolio_holding_sync"),
        CheckConstraint(
            "stage IN ('validating', 'prices', 'fundamentals', 'news', 'decision', 'complete')",
            name="ck_portfolio_holding_sync_stage",
        ),
        CheckConstraint(
            "state IN ('queued', 'running', 'ready', 'partial', 'failed')",
            name="ck_portfolio_holding_sync_state",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    portfolio_id: Mapped[str] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), index=True
    )
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stage: Mapped[str] = mapped_column(String(24))
    state: Mapped[str] = mapped_column(String(16))
    role_status_json: Mapped[dict[str, str]] = mapped_column(JSON)
    safe_error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HoldingFactorSnapshotORM(Base):
    __tablename__ = "holding_factor_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "base_snapshot_id",
            "ticker",
            "holding_checksum",
            name="uq_holding_factor_evidence",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    base_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT"), index=True
    )
    ticker: Mapped[str] = mapped_column(
        ForeignKey("holding_instruments.ticker", ondelete="RESTRICT"), index=True
    )
    holding_checksum: Mapped[str] = mapped_column(String(64))
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LatestQuoteORM(Base):
    __tablename__ = "latest_quotes"
    ticker: Mapped[str] = mapped_column(String(16), primary_key=True)
    price: Mapped[float] = mapped_column(Float)
    bid: Mapped[float | None] = mapped_column(Float, nullable=True)
    ask: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_size: Mapped[float | None] = mapped_column(Float, nullable=True)
    market_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    provider: Mapped[str] = mapped_column(String(40), index=True)
    feed: Mapped[str] = mapped_column(String(40))
    latency_state: Mapped[str] = mapped_column(String(16))
    market_session: Mapped[str] = mapped_column(String(16))


class MarketAlertORM(Base):
    __tablename__ = "market_alerts"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    threshold_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    quote_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    provider: Mapped[str] = mapped_column(String(40))
    market_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class BacktestORM(Base):
    __tablename__ = "backtests"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("data_snapshots.id"))
    mode: Mapped[str] = mapped_column(String(8))
    strategy: Mapped[str] = mapped_column(String(80))
    strategy_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    parameters_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BacktestEquityORM(Base):
    __tablename__ = "backtest_equity"
    __table_args__ = (
        UniqueConstraint("backtest_id", "session", name="uq_backtest_equity_session"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backtest_id: Mapped[str] = mapped_column(ForeignKey("backtests.id", ondelete="CASCADE"))
    session: Mapped[date] = mapped_column(Date)
    nav: Mapped[float] = mapped_column(Float)
    benchmark_nav: Mapped[float] = mapped_column(Float)
    drawdown: Mapped[float] = mapped_column(Float)


class BacktestTradeORM(Base):
    __tablename__ = "backtest_trades"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backtest_id: Mapped[str] = mapped_column(ForeignKey("backtests.id", ondelete="CASCADE"))
    signal_session: Mapped[date] = mapped_column(Date)
    session: Mapped[date] = mapped_column(Date)
    ticker: Mapped[str] = mapped_column(String(16))
    shares: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)
    cost: Mapped[float] = mapped_column(Float)


class StrategyEvidenceORM(Base):
    __tablename__ = "strategy_evidence"
    __table_args__ = (
        CheckConstraint("mode IN ('demo', 'live')", name="ck_strategy_evidence_mode"),
        CheckConstraint(
            "status IN ('blocked', 'unvalidated', 'research_only', 'paper_ready')",
            name="ck_strategy_evidence_status",
        ),
        UniqueConstraint("checksum", name="uq_strategy_evidence_checksum"),
    )
    backtest_id: Mapped[str] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT"), primary_key=True
    )
    mode: Mapped[str] = mapped_column(String(8), index=True)
    strategy: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(24), index=True)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorVersionORM(Base):
    __tablename__ = "factor_versions"
    __table_args__ = (
        CheckConstraint(
            "expected_direction IN (-1, 1)",
            name="ck_factor_version_direction",
        ),
        CheckConstraint(
            "primary_horizon IN (1, 5, 20, 60)",
            name="ck_factor_version_horizon",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    family: Mapped[str] = mapped_column(String(80), index=True)
    source_dependencies_json: Mapped[list[str]] = mapped_column(JSON)
    expression_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    observation_policy_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    expected_direction: Mapped[int] = mapped_column(Integer)
    primary_horizon: Mapped[int] = mapped_column(Integer)
    code_checksum: Mapped[str] = mapped_column(String(64))
    parent_factor_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("factor_versions.id", ondelete="RESTRICT"), nullable=True
    )
    created_by_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class FactorEvaluationORM(Base):
    __tablename__ = "factor_evaluations"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_factor_evaluation_checksum"),
        CheckConstraint(
            "verdict IN ('blocked', 'failed', 'limited', 'qualified')",
            name="ck_factor_evaluation_verdict",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    factor_version_id: Mapped[str] = mapped_column(
        ForeignKey("factor_versions.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    data_manifest_checksum: Mapped[str] = mapped_column(String(64))
    judge_policy_version: Mapped[str] = mapped_column(String(64))
    metrics_json: Mapped[dict[str, float | int | None]] = mapped_column(JSON)
    gates_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    artifacts_manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    verdict: Mapped[str] = mapped_column(String(16), index=True)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AgentTrialAttemptORM(Base):
    __tablename__ = "agent_trial_attempts"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_agent_trial_run_sequence"),
        UniqueConstraint("context_snapshot_id", "sequence", name="uq_agent_trial_context_sequence"),
        UniqueConstraint("reservation_checksum", name="uq_agent_trial_reservation_checksum"),
        CheckConstraint("sequence >= 1", name="ck_agent_trial_sequence"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    reservation_checksum: Mapped[str] = mapped_column(String(64))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentTrialProposalORM(Base):
    __tablename__ = "agent_trial_proposals"
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"), primary_key=True
    )
    proposal_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    proposal_checksum: Mapped[str] = mapped_column(String(64))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentTrialAttemptCompletionORM(Base):
    __tablename__ = "agent_trial_attempt_completions"
    __table_args__ = (
        UniqueConstraint("completion_checksum", name="uq_agent_trial_completion_checksum"),
        CheckConstraint(
            "verdict IN ('KEEP', 'REVERT', 'CRASH', 'INVALID', 'FAILED')",
            name="ck_agent_trial_completion_verdict",
        ),
    )
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"), primary_key=True
    )
    verdict: Mapped[str] = mapped_column(String(16))
    safe_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evaluation_checksum: Mapped[str] = mapped_column(String(64))
    completion_checksum: Mapped[str] = mapped_column(String(64))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorTrialFamilyORM(Base):
    __tablename__ = "factor_trial_families"
    __table_args__ = (
        UniqueConstraint("attempt_id", "family", name="uq_factor_trial_attempt_family"),
        UniqueConstraint("semantic_checksum", name="uq_factor_trial_family_checksum"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"), index=True
    )
    family: Mapped[str] = mapped_column(String(80), index=True)
    parent_factor_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("factor_versions.id", ondelete="RESTRICT"), nullable=True
    )
    semantic_checksum: Mapped[str] = mapped_column(String(64))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorLifecycleJobORM(Base):
    __tablename__ = "factor_lifecycle_jobs"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_factor_lifecycle_job_run"),
        UniqueConstraint("checksum", name="uq_factor_lifecycle_job_checksum"),
        CheckConstraint(
            "state IN ('pending_backtest', 'backtest_running', 'qualified_not_active', "
            "'strategy_candidate', 'shadow', 'active', 'rejected', 'inconclusive', "
            "'degraded', 'suspended', 'retired')",
            name="ck_factor_lifecycle_job_state",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_factor_lifecycle_attempt_count"),
        CheckConstraint(
            "safe_failure_code IS NULL OR safe_failure_code IN "
            "('provider_rate_limited', 'provider_unavailable', 'data_stale', "
            "'coverage_insufficient', 'statistically_rejected', 'overfit_rejected', "
            "'cost_rejected', 'redundant_rejected', 'final_authority_changed', "
            "'execution_failed')",
            name="ck_factor_lifecycle_failure_code",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    input_checksum: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32), index=True)
    attempt_count: Mapped[int] = mapped_column(Integer)
    backtest_id: Mapped[str | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT"), nullable=True
    )
    backtest_trial_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_backtest_trials.id", ondelete="RESTRICT"), nullable=True
    )
    safe_failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorLifecycleEventORM(Base):
    __tablename__ = "factor_lifecycle_events"
    __table_args__ = (
        UniqueConstraint("job_id", "sequence", name="uq_factor_lifecycle_event_sequence"),
        UniqueConstraint("checksum", name="uq_factor_lifecycle_event_checksum"),
        CheckConstraint("sequence >= 1", name="ck_factor_lifecycle_event_sequence"),
        CheckConstraint(
            "event_type IN ('backtest_started', 'backtest_retry_scheduled', "
            "'factor_qualified_not_active', 'strategy_candidate_created', "
            "'backtest_rejected', 'backtest_inconclusive', 'shadow_started', "
            "'candidate_rejected', 'strategy_activated', 'shadow_suspended', "
            "'strategy_degraded', 'strategy_suspended', 'strategy_recovered', "
            "'strategy_reactivated', 'factor_retired')",
            name="ck_factor_lifecycle_event_type",
        ),
        CheckConstraint(
            "from_state IN ('pending_backtest', 'backtest_running', 'qualified_not_active', "
            "'strategy_candidate', 'shadow', 'active', 'rejected', 'inconclusive', "
            "'degraded', 'suspended', 'retired')",
            name="ck_factor_lifecycle_event_from_state",
        ),
        CheckConstraint(
            "to_state IN ('pending_backtest', 'backtest_running', 'qualified_not_active', "
            "'strategy_candidate', 'shadow', 'active', 'rejected', 'inconclusive', "
            "'degraded', 'suspended', 'retired')",
            name="ck_factor_lifecycle_event_to_state",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("factor_lifecycle_jobs.id", ondelete="RESTRICT"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    from_state: Mapped[str] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class FactorDiscoveryBatchORM(Base):
    __tablename__ = "factor_discovery_batches"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_factor_discovery_batch_idempotency"),
        UniqueConstraint("checksum", name="uq_factor_discovery_batch_checksum"),
        CheckConstraint(
            "preregistered_trial_count = 10",
            name="ck_factor_discovery_batch_trial_count",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    template_id: Mapped[str] = mapped_column(String(96), index=True)
    template_checksum: Mapped[str] = mapped_column(String(64))
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    candidate_spec_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    candidate_spec_checksum: Mapped[str] = mapped_column(String(64))
    data_checksum: Mapped[str] = mapped_column(String(64))
    code_checksum: Mapped[str] = mapped_column(String(64))
    judge_policy_checksum: Mapped[str] = mapped_column(String(64))
    dependency_checksum: Mapped[str] = mapped_column(String(64))
    environment_checksum: Mapped[str] = mapped_column(String(64))
    preregistered_trial_count: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class FactorDiscoveryCandidateORM(Base):
    __tablename__ = "factor_discovery_candidates"
    __table_args__ = (
        UniqueConstraint("batch_id", "sequence", name="uq_factor_discovery_candidate_sequence"),
        UniqueConstraint(
            "batch_id",
            "template_candidate_id",
            name="uq_factor_discovery_candidate_template",
        ),
        UniqueConstraint("trial_attempt_id", name="uq_factor_discovery_candidate_trial"),
        UniqueConstraint("checksum", name="uq_factor_discovery_candidate_checksum"),
        CheckConstraint(
            "sequence >= 1 AND sequence <= 10",
            name="ck_factor_discovery_candidate_sequence",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_id: Mapped[str] = mapped_column(
        ForeignKey("factor_discovery_batches.id", ondelete="RESTRICT"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    template_candidate_id: Mapped[str] = mapped_column(String(96))
    family: Mapped[str] = mapped_column(String(80), index=True)
    factor_version_id: Mapped[str] = mapped_column(
        ForeignKey("factor_versions.id", ondelete="RESTRICT"), index=True
    )
    recipe_checksum: Mapped[str] = mapped_column(String(64))
    trial_attempt_id: Mapped[str] = mapped_column(
        ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"), index=True
    )
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorDiscoveryEventORM(Base):
    __tablename__ = "factor_discovery_events"
    __table_args__ = (
        UniqueConstraint("batch_id", "sequence", name="uq_factor_discovery_event_sequence"),
        UniqueConstraint("checksum", name="uq_factor_discovery_event_checksum"),
        CheckConstraint("sequence >= 1", name="ck_factor_discovery_event_sequence"),
        CheckConstraint(
            "event_type IN ('registered', 'development_running', 'development_completed', "
            "'judge_locked', 'qualified', 'rejected', 'blocked', 'failed', "
            "'blend_blocked', 'blend_created', 'strategy_compiled', 'strategy_backtest_started', "
            "'strategy_backtest_completed', 'strategy_candidate_created')",
            name="ck_factor_discovery_event_type",
        ),
        CheckConstraint(
            "from_state IS NULL OR from_state IN ('registered', 'development_running', "
            "'development_completed', 'judge_locked', 'qualified', 'rejected', 'blocked', "
            "'failed')",
            name="ck_factor_discovery_event_from_state",
        ),
        CheckConstraint(
            "to_state IN ('registered', 'development_running', 'development_completed', "
            "'judge_locked', 'qualified', 'rejected', 'blocked', 'failed')",
            name="ck_factor_discovery_event_to_state",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_id: Mapped[str] = mapped_column(
        ForeignKey("factor_discovery_batches.id", ondelete="RESTRICT"), index=True
    )
    candidate_id: Mapped[str | None] = mapped_column(
        ForeignKey("factor_discovery_candidates.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    from_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_state: Mapped[str] = mapped_column(String(32))
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    previous_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AutoQuantContinuationORM(Base):
    __tablename__ = "autoquant_continuations"
    __table_args__ = (
        UniqueConstraint("run_id", "round_offset", name="uq_autoquant_continuation_round"),
        UniqueConstraint("boundary_checksum", name="uq_autoquant_continuation_checksum"),
        CheckConstraint("round_offset >= 0", name="ck_autoquant_continuation_offset"),
        CheckConstraint("generation >= 1", name="ck_autoquant_continuation_generation"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    round_offset: Mapped[int] = mapped_column(Integer)
    generation: Mapped[int] = mapped_column(Integer)
    workspace_relative: Mapped[str] = mapped_column(String(512))
    staging_relative: Mapped[str] = mapped_column(String(512))
    boundary_checksum: Mapped[str] = mapped_column(String(64))
    prepared_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AutoQuantContinuationSessionORM(Base):
    __tablename__ = "autoquant_continuation_sessions"
    __table_args__ = (
        UniqueConstraint("session_id", name="uq_autoquant_continuation_session_id"),
        UniqueConstraint("session_checksum", name="uq_autoquant_continuation_session_checksum"),
    )
    continuation_id: Mapped[str] = mapped_column(
        ForeignKey("autoquant_continuations.id", ondelete="RESTRICT"), primary_key=True
    )
    session_id: Mapped[str] = mapped_column(String(128))
    session_checksum: Mapped[str] = mapped_column(String(64))
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AutoQuantWorkspacePublicationORM(Base):
    __tablename__ = "autoquant_workspace_publications"
    __table_args__ = (
        UniqueConstraint(
            "publication_checksum", name="uq_autoquant_workspace_publication_checksum"
        ),
    )
    continuation_id: Mapped[str] = mapped_column(
        ForeignKey("autoquant_continuations.id", ondelete="RESTRICT"), primary_key=True
    )
    canonical_relative: Mapped[str] = mapped_column(String(512))
    staging_relative: Mapped[str] = mapped_column(String(512))
    tree_checksum: Mapped[str] = mapped_column(String(64))
    publication_checksum: Mapped[str] = mapped_column(String(64))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorDevelopmentEvaluationORM(Base):
    __tablename__ = "factor_development_evaluations"
    __table_args__ = (
        UniqueConstraint(
            "agent_attempt_id",
            "factor_version_id",
            name="uq_factor_development_attempt_factor",
        ),
        UniqueConstraint("checksum", name="uq_factor_development_checksum"),
        CheckConstraint("protocol = 'development'", name="ck_factor_development_protocol"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    factor_version_id: Mapped[str] = mapped_column(
        ForeignKey("factor_versions.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), index=True
    )
    agent_attempt_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    protocol: Mapped[str] = mapped_column(String(16))
    data_manifest_checksum: Mapped[str] = mapped_column(String(64))
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class FactorCandidateLockORM(Base):
    __tablename__ = "factor_candidate_locks"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_factor_candidate_lock_run"),
        UniqueConstraint("lock_checksum", name="uq_factor_candidate_lock_checksum"),
        CheckConstraint("generation >= 1", name="ck_factor_candidate_lock_generation"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    context_checksum: Mapped[str] = mapped_column(String(64))
    generation: Mapped[int] = mapped_column(Integer)
    proposal_checksum: Mapped[str] = mapped_column(String(64))
    proposal_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    factor_version_ids_json: Mapped[list[str]] = mapped_column(JSON)
    lock_checksum: Mapped[str] = mapped_column(String(64))
    locked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorCandidateLockCompletionORM(Base):
    __tablename__ = "factor_candidate_lock_completions"
    __table_args__ = (
        UniqueConstraint("completion_checksum", name="uq_factor_candidate_completion_checksum"),
    )
    lock_id: Mapped[str] = mapped_column(
        ForeignKey("factor_candidate_locks.id", ondelete="RESTRICT"), primary_key=True
    )
    evaluation_ids_json: Mapped[list[str]] = mapped_column(JSON)
    completion_checksum: Mapped[str] = mapped_column(String(64))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorJudgeAttemptORM(Base):
    __tablename__ = "factor_judge_attempts"
    __table_args__ = (
        UniqueConstraint(
            "context_snapshot_id", "sequence", name="uq_factor_judge_attempt_sequence"
        ),
        UniqueConstraint("idempotency_key", name="uq_factor_judge_attempt_idempotency"),
        UniqueConstraint("reservation_checksum", name="uq_factor_judge_attempt_checksum"),
        CheckConstraint("sequence >= 1", name="ck_factor_judge_attempt_sequence"),
        CheckConstraint(
            "penalty_floor >= 0 AND dispersion_floor >= 0",
            name="ck_factor_judge_attempt_floors",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    factor_version_id: Mapped[str] = mapped_column(
        ForeignKey("factor_versions.id", ondelete="RESTRICT"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(64))
    panel_manifest_checksum: Mapped[str] = mapped_column(String(64))
    panel_manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    panel_evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    panel_evidence_checksum: Mapped[str] = mapped_column(String(64))
    factor_recipe_checksum: Mapped[str] = mapped_column(String(64))
    factor_code_checksum: Mapped[str] = mapped_column(String(64))
    judge_policy_version: Mapped[str] = mapped_column(String(64))
    judge_policy_checksum: Mapped[str] = mapped_column(String(64))
    context_checksum: Mapped[str] = mapped_column(String(64))
    context_manifest_checksum: Mapped[str] = mapped_column(String(64))
    existing_factors_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    existing_factor_registry_checksum: Mapped[str] = mapped_column(String(64))
    completed_trials_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    completed_trial_registry_checksum: Mapped[str] = mapped_column(String(64))
    authority_parent_checksum: Mapped[str] = mapped_column(String(64))
    penalty_floor: Mapped[float] = mapped_column(Float)
    dispersion_floor: Mapped[float] = mapped_column(Float)
    reservation_checksum: Mapped[str] = mapped_column(String(64))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorJudgeAttemptCompletionORM(Base):
    __tablename__ = "factor_judge_attempt_completions"
    __table_args__ = (
        UniqueConstraint("evaluation_id", name="uq_factor_judge_completion_evaluation"),
        UniqueConstraint("completion_checksum", name="uq_factor_judge_completion_checksum"),
    )
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("factor_judge_attempts.id", ondelete="RESTRICT"), primary_key=True
    )
    evaluation_id: Mapped[str] = mapped_column(
        ForeignKey("factor_evaluations.id", ondelete="RESTRICT"), index=True
    )
    evaluation_checksum: Mapped[str] = mapped_column(String(64))
    observed_oos_sharpe: Mapped[float | None] = mapped_column(Float, nullable=True)
    metrics_checksum: Mapped[str] = mapped_column(String(64))
    gates_checksum: Mapped[str] = mapped_column(String(64))
    holdout_checksum: Mapped[str] = mapped_column(String(64))
    factor_values_json: Mapped[list[list[Any]]] = mapped_column(JSON)
    factor_values_checksum: Mapped[str] = mapped_column(String(64))
    completion_checksum: Mapped[str] = mapped_column(String(64))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FactorJudgeAttemptFailureORM(Base):
    __tablename__ = "factor_judge_attempt_failures"
    __table_args__ = (
        CheckConstraint(
            "terminal_state IN ('cancelled', 'failed')",
            name="ck_factor_judge_failure_terminal_state",
        ),
        CheckConstraint(
            "safe_error_code IN ('run_cancelled', 'judge_panel_failed', "
            "'judge_execution_failed', 'judge_artifact_failed', "
            "'judge_serialization_failed')",
            name="ck_factor_judge_failure_safe_error",
        ),
        UniqueConstraint("failure_checksum", name="uq_factor_judge_failure_checksum"),
    )
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("factor_judge_attempts.id", ondelete="RESTRICT"), primary_key=True
    )
    terminal_state: Mapped[str] = mapped_column(String(16))
    safe_error_code: Mapped[str] = mapped_column(String(64))
    failure_checksum: Mapped[str] = mapped_column(String(64))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StrategyVersionORM(Base):
    __tablename__ = "strategy_versions"
    __table_args__ = (
        UniqueConstraint("content_checksum", name="uq_strategy_version_content_checksum"),
        CheckConstraint(
            "target_size >= 5 AND target_size <= 40",
            name="ck_strategy_version_target_size",
        ),
        CheckConstraint(
            "rebalance_rule IN ('weekly', 'biweekly', 'monthly')",
            name="ck_strategy_version_rebalance_rule",
        ),
        CheckConstraint(
            "hard_risk_policy_id = 'northstar-hard-risk-v1'",
            name="ck_strategy_version_hard_risk",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), nullable=True
    )
    target_size: Mapped[int] = mapped_column(Integer)
    rebalance_rule: Mapped[str] = mapped_column(String(16))
    hard_risk_policy_id: Mapped[str] = mapped_column(String(64))
    created_by_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), nullable=True
    )
    content_checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class StrategyVersionFactorORM(Base):
    __tablename__ = "strategy_version_factors"
    __table_args__ = (
        UniqueConstraint(
            "strategy_version_id",
            "factor_version_id",
            name="uq_strategy_version_factor",
        ),
        CheckConstraint(
            "weight > 0 AND weight <= 1",
            name="ck_strategy_factor_weight",
        ),
        CheckConstraint(
            "direction IN (-1, 1)",
            name="ck_strategy_factor_direction",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    factor_version_id: Mapped[str] = mapped_column(
        ForeignKey("factor_versions.id", ondelete="RESTRICT"), index=True
    )
    weight: Mapped[float] = mapped_column(Float)
    direction: Mapped[int] = mapped_column(Integer)
    transform_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    missing_policy_json: Mapped[dict[str, Any]] = mapped_column(JSON)


class BacktestScenarioORM(Base):
    __tablename__ = "backtest_scenarios"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_backtest_scenario_checksum"),
        Index(
            "uq_backtest_scenarios_promotion_identity",
            "backtest_id",
            "scenario",
            unique=True,
            sqlite_where=text("protocol = 'promotion'"),
        ),
        CheckConstraint(
            "protocol IN ('exploration', 'promotion')",
            name="ck_backtest_scenario_protocol",
        ),
        CheckConstraint(
            "start_session <= end_session",
            name="ck_backtest_scenario_sessions",
        ),
        CheckConstraint("delay_sessions >= 0", name="ck_backtest_scenario_delay"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    backtest_id: Mapped[str] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT"), index=True
    )
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    protocol: Mapped[str] = mapped_column(String(16))
    scenario: Mapped[str] = mapped_column(String(64))
    execution_protocol_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    start_session: Mapped[date] = mapped_column(Date)
    end_session: Mapped[date] = mapped_column(Date)
    folds_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    costs_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    delay_sessions: Mapped[int] = mapped_column(Integer)
    capacity_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    metrics_json: Mapped[dict[str, float | int | None]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class BacktestRejectionORM(Base):
    __tablename__ = "backtest_rejections"
    __table_args__ = (
        CheckConstraint(
            "action IN ('buy', 'sell')",
            name="ck_backtest_rejection_action",
        ),
        CheckConstraint(
            "requested_shares > 0",
            name="ck_backtest_rejection_requested_shares",
        ),
        CheckConstraint(
            "signal_session <= execution_session",
            name="ck_backtest_rejection_sessions",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scenario_id: Mapped[str] = mapped_column(
        ForeignKey("backtest_scenarios.id", ondelete="RESTRICT"), index=True
    )
    signal_session: Mapped[date] = mapped_column(Date)
    execution_session: Mapped[date] = mapped_column(Date)
    ticker: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(8))
    requested_shares: Mapped[float] = mapped_column(Float)
    reason_code: Mapped[str] = mapped_column(String(64))
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BacktestScenarioPartitionORM(Base):
    __tablename__ = "backtest_scenario_partitions"
    __table_args__ = (
        UniqueConstraint(
            "trial_id",
            "scenario_code",
            "partition",
            name="uq_backtest_partition_identity",
        ),
        UniqueConstraint("checksum", name="uq_backtest_partition_checksum"),
        CheckConstraint(
            "partition = 'full' OR partition = 'final_holdout' OR partition LIKE 'walk_forward_%'",
            name="ck_backtest_partition_name",
        ),
        CheckConstraint("start_session <= end_session", name="ck_backtest_partition_sessions"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trial_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_backtest_trials.id", ondelete="RESTRICT"), index=True
    )
    scenario_id: Mapped[str | None] = mapped_column(
        ForeignKey("backtest_scenarios.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    scenario_code: Mapped[str] = mapped_column(String(32))
    partition: Mapped[str] = mapped_column(String(32))
    start_session: Mapped[date] = mapped_column(Date)
    end_session: Mapped[date] = mapped_column(Date)
    axis_json: Mapped[list[str]] = mapped_column(JSON)
    axis_checksum: Mapped[str] = mapped_column(String(64))
    candidate_result_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    candidate_result_checksum: Mapped[str] = mapped_column(String(64))
    formal_result_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    formal_result_checksum: Mapped[str] = mapped_column(String(64))
    comparison_metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    authority_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    artifact_manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StrategyBacktestTrialORM(Base):
    __tablename__ = "strategy_backtest_trials"
    __table_args__ = (
        UniqueConstraint("id", name="uq_strategy_backtest_trial_id"),
        UniqueConstraint("semantic_checksum", name="uq_strategy_backtest_trial_semantic"),
        CheckConstraint("sequence >= 1", name="ck_strategy_backtest_trial_sequence"),
        CheckConstraint("protocol = 'promotion'", name="ck_strategy_backtest_trial_protocol"),
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("quant_research_runs.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    formal_strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    active_strategy_event_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_version_events.id", ondelete="RESTRICT"), index=True
    )
    active_strategy_lock_version: Mapped[int] = mapped_column(Integer)
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    protocol: Mapped[str] = mapped_column(String(16))
    semantic_checksum: Mapped[str] = mapped_column(String(64))
    strategy_content_checksum: Mapped[str] = mapped_column(String(64))
    formal_strategy_content_checksum: Mapped[str] = mapped_column(String(64))
    context_checksum: Mapped[str] = mapped_column(String(64))
    input_checksum: Mapped[str] = mapped_column(String(64))
    evidence_checksum: Mapped[str] = mapped_column(String(64))
    formal_evidence_checksum: Mapped[str] = mapped_column(String(64))
    reservation_checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StrategyBacktestTrialCompletionORM(Base):
    __tablename__ = "strategy_backtest_trial_completions"
    __table_args__ = (
        UniqueConstraint("completion_checksum", name="uq_strategy_backtest_trial_completion"),
        CheckConstraint(
            "status IN ('completed', 'failed', 'unavailable', 'abandoned')",
            name="ck_strategy_backtest_trial_completion_status",
        ),
        CheckConstraint(
            "reason_code IS NULL OR reason_code IN "
            "('mandatory_scenario_unavailable', 'mandatory_metric_unavailable', "
            "'final_authority_changed', 'execution_failed', 'abandoned')",
            name="ck_strategy_backtest_trial_completion_reason",
        ),
    )
    trial_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_backtest_trials.id", ondelete="RESTRICT"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16))
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scenario_results_checksum: Mapped[str] = mapped_column(String(64))
    gates_checksum: Mapped[str] = mapped_column(String(64))
    strategy_content_checksum: Mapped[str] = mapped_column(String(64))
    context_checksum: Mapped[str] = mapped_column(String(64))
    input_checksum: Mapped[str] = mapped_column(String(64))
    evidence_checksum: Mapped[str] = mapped_column(String(64))
    formal_evidence_checksum: Mapped[str] = mapped_column(String(64))
    dsr_evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    completion_checksum: Mapped[str] = mapped_column(String(64))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class QlibValidationRunORM(Base):
    __tablename__ = "qlib_validation_runs"
    __table_args__ = (
        UniqueConstraint("request_checksum", name="uq_qlib_validation_request"),
        UniqueConstraint("result_checksum", name="uq_qlib_validation_result"),
        CheckConstraint(
            "status IN ('completed', 'unavailable', 'failed')",
            name="ck_qlib_validation_status",
        ),
        CheckConstraint(
            "reason_code IS NULL OR reason_code IN "
            "('qlib_not_installed', 'qlib_worker_failed', 'qlib_worker_timeout', "
            "'qlib_result_invalid', 'authoritative_vwap_unavailable', "
            "'corporate_action_evidence_unavailable', 'insufficient_qlib_history')",
            name="ck_qlib_validation_reason",
        ),
        CheckConstraint("seed_count >= 0", name="ck_qlib_validation_seed_count"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    feature_family: Mapped[str] = mapped_column(String(32))
    request_checksum: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    qlib_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seed_count: Mapped[int] = mapped_column(Integer)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    artifact_manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    result_checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DataLicenseAttestationORM(Base):
    __tablename__ = "data_license_attestations"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_data_license_attestation_checksum"),
        CheckConstraint(
            "usage_scope = 'private_research'", name="ck_data_license_attestation_scope"
        ),
        CheckConstraint("source = 'user_attested'", name="ck_data_license_attestation_source"),
        CheckConstraint(
            "private_research_permitted IN (0, 1)",
            name="ck_data_license_attestation_permitted",
        ),
        CheckConstraint(
            "private_research_permitted = 1",
            name="ck_data_license_attestation_positive_claim",
        ),
        CheckConstraint("expires_at > created_at", name="ck_data_license_attestation_expiry"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(128), index=True)
    usage_scope: Mapped[str] = mapped_column(String(32))
    terms_url: Mapped[str] = mapped_column(String(2048))
    document_checksum: Mapped[str] = mapped_column(String(64))
    private_research_permitted: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(24))
    checksum: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DataUsageAuthorityORM(Base):
    __tablename__ = "data_usage_authorities"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_data_usage_authority_checksum"),
        UniqueConstraint(
            "provider",
            "dataset",
            "license_attestation_id",
            "checksum",
            name="uq_data_usage_authority_identity",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(128), index=True)
    dataset: Mapped[str] = mapped_column(String(128), index=True)
    license_attestation_id: Mapped[str] = mapped_column(
        ForeignKey("data_license_attestations.id", ondelete="RESTRICT")
    )
    permissions_json: Mapped[list[str]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DataAuthorityManifestORM(Base):
    __tablename__ = "data_authority_manifests"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_id",
            "purpose",
            name="uq_data_authority_snapshot_purpose",
        ),
        UniqueConstraint("checksum", name="uq_data_authority_manifest_checksum"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(32))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    universe_checksum: Mapped[str] = mapped_column(String(64))
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DataAuthoritySourceORM(Base):
    __tablename__ = "data_authority_sources"
    __table_args__ = (
        UniqueConstraint(
            "manifest_id",
            "provider",
            "dataset",
            name="uq_data_authority_source",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    manifest_id: Mapped[str] = mapped_column(
        ForeignKey("data_authority_manifests.id", ondelete="RESTRICT"), index=True
    )
    usage_authority_id: Mapped[str] = mapped_column(
        ForeignKey("data_usage_authorities.id", ondelete="RESTRICT")
    )
    provider: Mapped[str] = mapped_column(String(128), index=True)
    dataset: Mapped[str] = mapped_column(String(128))
    source_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))


class DataSourceReceiptORM(Base):
    __tablename__ = "data_source_receipts"
    __table_args__ = (CheckConstraint("row_count >= 0", name="ck_data_source_receipt_row_count"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(128), index=True)
    dataset: Mapped[str] = mapped_column(String(128))
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    request_checksum: Mapped[str] = mapped_column(String(64), index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    coverage_start: Mapped[date] = mapped_column(Date)
    coverage_end: Mapped[date] = mapped_column(Date)
    raw_sha256: Mapped[str] = mapped_column(String(64))
    normalized_sha256: Mapped[str] = mapped_column(String(64))
    parser_version: Mapped[str] = mapped_column(String(128))
    license_ref: Mapped[str] = mapped_column(String(64))
    row_count: Mapped[int] = mapped_column(Integer)
    receipt_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DataBootstrapTaskORM(Base):
    __tablename__ = "data_bootstrap_tasks"
    __table_args__ = (
        UniqueConstraint("request_checksum", name="uq_data_bootstrap_task_request"),
        CheckConstraint("priority >= 0", name="ck_data_bootstrap_task_priority"),
        CheckConstraint("credit_cost > 0", name="ck_data_bootstrap_task_credit_cost"),
        CheckConstraint("attempts >= 0", name="ck_data_bootstrap_task_attempts"),
        CheckConstraint(
            "state IN ('queued', 'fetching_primary', 'fetching_secondary', 'reconciling', "
            "'ready', 'rate_limited', 'retryable_failed', 'blocked')",
            name="ck_data_bootstrap_task_state",
        ),
        CheckConstraint(
            "last_reason_code IS NULL OR last_reason_code IN ("
            "'license_missing', 'reauthorization_required', 'rate_limited', "
            "'bootstrap_in_progress', 'provider_unavailable', 'schema_changed', "
            "'evidence_mismatch', 'point_in_time_incomplete')",
            name="ck_data_bootstrap_task_reason",
        ),
        CheckConstraint(
            "state != 'ready' OR receipt_id IS NOT NULL",
            name="ck_data_bootstrap_task_ready_receipt",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(128), index=True)
    dataset: Mapped[str] = mapped_column(String(128))
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    parameters_json: Mapped[dict[str, str]] = mapped_column(JSON)
    priority: Mapped[int] = mapped_column(Integer, index=True)
    credit_cost: Mapped[int] = mapped_column(Integer)
    request_checksum: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    last_reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    receipt_id: Mapped[str | None] = mapped_column(
        ForeignKey("data_source_receipts.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DataCreditUsageORM(Base):
    __tablename__ = "data_credit_usage"
    __table_args__ = (CheckConstraint("credits > 0", name="ck_data_credit_usage_credits"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(128), index=True)
    credits: Mapped[int] = mapped_column(Integer)
    request_checksum: Mapped[str] = mapped_column(String(64), index=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ExecutionObservationORM(Base):
    __tablename__ = "execution_observations"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_execution_observation_checksum"),
        CheckConstraint("shares > 0", name="ck_execution_observation_shares"),
        CheckConstraint("reference_price > 0", name="ck_execution_observation_reference_price"),
        CheckConstraint("fill_price > 0", name="ck_execution_observation_fill_price"),
        CheckConstraint("fees >= 0", name="ck_execution_observation_fees"),
        CheckConstraint("source = 'user_confirmed'", name="ck_execution_observation_source"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    signal_id: Mapped[str] = mapped_column(
        ForeignKey("signals.id", ondelete="RESTRICT"), index=True
    )
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    shares: Mapped[float] = mapped_column(Float)
    reference_price: Mapped[float] = mapped_column(Float)
    fill_price: Mapped[float] = mapped_column(Float)
    fees: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(24))
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class CapitalReadinessAssessmentORM(Base):
    __tablename__ = "capital_readiness_assessments"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_capital_readiness_checksum"),
        CheckConstraint(
            "state IN ('blocked', 'historically_qualified', 'shadow_observing', "
            "'capital_reference_ready')",
            name="ck_capital_readiness_state",
        ),
        CheckConstraint("ready IN (0, 1)", name="ck_capital_readiness_ready"),
        CheckConstraint(
            "policy_version = 'capital-reference-v1'", name="ck_capital_readiness_policy"
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    context_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"), index=True
    )
    qlib_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("qlib_validation_runs.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    policy_version: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(32))
    ready: Mapped[bool] = mapped_column(Boolean)
    inputs_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    gates_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class StrategyVersionEventORM(Base):
    __tablename__ = "strategy_version_events"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_strategy_version_event_idempotency"),
        CheckConstraint("mode = 'live'", name="ck_strategy_version_event_live"),
        CheckConstraint(
            "event_type IN ('created', 'validation_started', 'validation_failed', "
            "'shadow_started', 'paper_ready', 'activation_requested', 'activated', "
            "'superseded', 'rejected', 'rollback_requested', 'reactivated')",
            name="ck_strategy_version_event_type",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    mode: Mapped[str] = mapped_column(String(8), default="live")
    event_type: Mapped[str] = mapped_column(String(32), index=True)
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class StrategyActivationORM(Base):
    __tablename__ = "strategy_activations"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_strategy_activation_idempotency"),
        CheckConstraint("mode = 'live'", name="ck_strategy_activation_live"),
        CheckConstraint(
            "state IN ('pending', 'activated', 'failed', 'cancelled', 'superseded')",
            name="ck_strategy_activation_state",
        ),
        CheckConstraint(
            "(state = 'pending' AND activated_at IS NULL AND safe_error_json IS NULL) OR "
            "(state = 'activated' AND activated_at IS NOT NULL AND safe_error_json IS NULL) OR "
            "(state = 'failed' AND activated_at IS NULL AND safe_error_json IS NOT NULL) OR "
            "(state IN ('cancelled', 'superseded') AND activated_at IS NULL "
            "AND safe_error_json IS NULL)",
            name="ck_strategy_activation_outcome",
        ),
        Index(
            "uq_strategy_activation_pending_mode",
            "mode",
            unique=True,
            sqlite_where=text("state = 'pending'"),
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(8), default="live")
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    replaced_strategy_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), nullable=True
    )
    request_event_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_version_events.id", ondelete="RESTRICT"), nullable=True
    )
    approved_by: Mapped[str] = mapped_column(String(128))
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    evidence_checksum: Mapped[str] = mapped_column(String(64))
    effective_snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT"), nullable=True
    )
    effective_signal_batch_id: Mapped[str | None] = mapped_column(
        ForeignKey("signal_batches.id", ondelete="RESTRICT"), nullable=True
    )
    rollback_of_activation_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_activations.id", ondelete="RESTRICT"), nullable=True
    )
    state: Mapped[str] = mapped_column(String(16), index=True)
    warnings_json: Mapped[list[str]] = mapped_column(JSON)
    note: Mapped[str] = mapped_column(String(2000))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    safe_error_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ActiveStrategyORM(Base):
    __tablename__ = "active_strategy"
    __table_args__ = (
        CheckConstraint("mode = 'live'", name="ck_active_strategy_live"),
        CheckConstraint("lock_version >= 1", name="ck_active_strategy_lock_version"),
    )
    mode: Mapped[str] = mapped_column(String(8), primary_key=True)
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT")
    )
    activation_event_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_version_events.id", ondelete="RESTRICT")
    )
    lock_version: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TodayDecisionORM(Base):
    __tablename__ = "today_decisions"
    __table_args__ = (
        Index(
            "uq_today_decision_v1_identity",
            "snapshot_id",
            "strategy_version_id",
            unique=True,
            sqlite_where=text("schema_version = 1"),
        ),
        Index(
            "uq_today_decision_v2_identity",
            "snapshot_id",
            "strategy_version_id",
            "portfolio_id",
            "portfolio_checksum",
            "capital_evidence_checksum",
            unique=True,
            sqlite_where=text("schema_version = 2"),
        ),
        UniqueConstraint("checksum", name="uq_today_decision_checksum"),
        CheckConstraint("mode = 'live'", name="ck_today_decision_live"),
        CheckConstraint(
            "(schema_version = 1 AND portfolio_id IS NULL "
            "AND portfolio_checksum IS NULL AND capital_evidence_checksum IS NULL) OR "
            "(schema_version = 2 AND portfolio_id IS NOT NULL "
            "AND length(portfolio_checksum) = 64 "
            "AND length(capital_evidence_checksum) = 64)",
            name="ck_today_decision_version_identity",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT"), index=True
    )
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), index=True
    )
    mode: Mapped[str] = mapped_column(String(8), default="live")
    session: Mapped[date] = mapped_column(Date)
    decision_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    portfolio_id: Mapped[str | None] = mapped_column(
        ForeignKey("portfolios.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    portfolio_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    capital_evidence_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)


class DecisionReadinessAssessmentORM(Base):
    __tablename__ = "decision_readiness_assessments"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_decision_readiness_checksum"),
        CheckConstraint(
            "state IN ('manual_actionable','research_only','unavailable')",
            name="ck_decision_readiness_state",
        ),
        CheckConstraint("length(checksum) = 64", name="ck_decision_readiness_checksum_length"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    checksum: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(24))
    capital_state: Mapped[str] = mapped_column(String(32))
    reason_codes_json: Mapped[list[str]] = mapped_column(JSON)
    missing_factor_groups_json: Mapped[list[str]] = mapped_column(JSON)
    authority_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TodayDecisionReadinessLinkORM(Base):
    __tablename__ = "today_decision_readiness_links"
    __table_args__ = (
        UniqueConstraint("decision_id", "assessment_id", name="uq_today_decision_readiness_link"),
        Index("ix_today_decision_readiness_created", "decision_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    decision_id: Mapped[str] = mapped_column(ForeignKey("today_decisions.id", ondelete="RESTRICT"))
    assessment_id: Mapped[str] = mapped_column(
        ForeignKey("decision_readiness_assessments.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TodayDecisionExecutionPlanORM(Base):
    __tablename__ = "today_decision_execution_plans"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_today_execution_plan_checksum"),
        CheckConstraint("length(checksum) = 64", name="ck_today_execution_plan_checksum"),
        Index("ix_today_execution_plan_decision_created", "decision_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    decision_id: Mapped[str] = mapped_column(ForeignKey("today_decisions.id", ondelete="RESTRICT"))
    readiness_assessment_id: Mapped[str] = mapped_column(
        ForeignKey("decision_readiness_assessments.id", ondelete="RESTRICT")
    )
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("investment_accounts.id", ondelete="RESTRICT"), nullable=True
    )
    account_snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("account_daily_snapshots.id", ondelete="RESTRICT"), nullable=True
    )
    execution_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("execution_profiles.id", ondelete="RESTRICT"), nullable=True
    )
    price_snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT")
    )
    recommendations_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class MarketEvidenceReceiptORM(Base):
    __tablename__ = "market_evidence_receipts"
    __table_args__ = (
        UniqueConstraint(
            "request_checksum", "content_checksum", name="uq_market_evidence_receipt_content"
        ),
        CheckConstraint(
            "length(request_checksum) = 64", name="ck_market_evidence_receipt_request_checksum"
        ),
        CheckConstraint(
            "length(content_checksum) = 64", name="ck_market_evidence_receipt_content_checksum"
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(48), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    request_checksum: Mapped[str] = mapped_column(String(64), index=True)
    content_checksum: Mapped[str] = mapped_column(String(64))
    request_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    page_checksums_json: Mapped[list[str]] = mapped_column(JSON)
    parser_version: Mapped[str] = mapped_column(String(64))
    relative_path: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MarketEvidenceRowORM(Base):
    __tablename__ = "market_evidence_rows"
    __table_args__ = (
        UniqueConstraint("receipt_id", "ticker", "session", name="uq_market_evidence_row_grid"),
        CheckConstraint("volume >= 0", name="ck_market_evidence_row_volume"),
        CheckConstraint("trade_count >= 0", name="ck_market_evidence_row_trade_count"),
    )
    checksum: Mapped[str] = mapped_column(String(64), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(
        ForeignKey("market_evidence_receipts.id", ondelete="CASCADE"), index=True
    )
    session: Mapped[date] = mapped_column(Date, index=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float)
    trade_count: Mapped[int] = mapped_column(Integer)
    vwap: Mapped[float] = mapped_column(Float)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CorporateActionEventORM(Base):
    __tablename__ = "corporate_action_events"
    __table_args__ = (
        CheckConstraint("action_type IN ('split', 'dividend')", name="ck_corporate_action_type"),
        UniqueConstraint(
            "provider", "provider_event_id", name="uq_corporate_action_provider_event"
        ),
    )
    checksum: Mapped[str] = mapped_column(String(64), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(
        ForeignKey("market_evidence_receipts.id", ondelete="RESTRICT"), index=True
    )
    provider: Mapped[str] = mapped_column(String(48), index=True)
    provider_event_id: Mapped[str] = mapped_column(String(128))
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    action_type: Mapped[str] = mapped_column(String(16))
    declaration_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_date: Mapped[date] = mapped_column(Date, index=True)
    record_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    payable_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    ratio: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CorporateActionMatchORM(Base):
    __tablename__ = "corporate_action_matches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed', 'confirmed_primary', 'single_source', 'conflict', "
            "'ambiguous', 'late', 'incomplete')",
            name="ck_corporate_action_match_status",
        ),
    )
    checksum: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    action_type: Mapped[str] = mapped_column(String(16))
    effective_date: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    ratio: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    source_event_checksums_json: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OperationsRunORM(Base):
    __tablename__ = "operations_runs"
    __table_args__ = (
        UniqueConstraint(
            "target_session", "trigger_kind", "input_checksum", name="uq_operations_run_identity"
        ),
        CheckConstraint(
            "trigger_kind IN ('scheduled', 'manual', 'catch_up')", name="ck_operations_run_trigger"
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed', 'skipped')",
            name="ck_operations_run_status",
        ),
        CheckConstraint("fence >= 0", name="ck_operations_run_fence"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    target_session: Mapped[date] = mapped_column(Date, index=True)
    trigger_kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)
    owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fence: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    input_checksum: Mapped[str] = mapped_column(String(64))
    output_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_retryable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OperationsStepORM(Base):
    __tablename__ = "operations_steps"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", "attempt", name="uq_operations_step_attempt"),
        CheckConstraint(
            "sequence >= 1 AND attempt >= 1 AND fence >= 1", name="ck_operations_step_sequence"
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed', 'skipped')",
            name="ck_operations_step_status",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("operations_runs.id", ondelete="CASCADE"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    phase: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    owner: Mapped[str] = mapped_column(String(64))
    fence: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    input_checksum: Mapped[str] = mapped_column(String(64))
    output_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_retryable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)


class RuntimeBackupORM(Base):
    __tablename__ = "runtime_backups"
    __table_args__ = (
        UniqueConstraint("manifest_checksum", name="uq_runtime_backup_manifest"),
        CheckConstraint("kind IN ('daily', 'weekly', 'monthly')", name="ck_runtime_backup_kind"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    relative_path: Mapped[str] = mapped_column(Text)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_checksum: Mapped[str] = mapped_column(String(64))
    schema_revision: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FactorStudyORM(Base):
    __tablename__ = "factor_studies"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("data_snapshots.id"))
    mode: Mapped[str] = mapped_column(String(8))
    factor: Mapped[str] = mapped_column(String(80))
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExperimentORM(Base):
    __tablename__ = "experiments"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    git_commit: Mapped[str] = mapped_column(String(64))
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("data_snapshots.id"))
    mode: Mapped[str] = mapped_column(String(8))
    parameters_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchNoteORM(Base):
    __tablename__ = "research_notes"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id"))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SignalBatchORM(Base):
    __tablename__ = "signal_batches"
    __table_args__ = (UniqueConstraint("batch_key", name="uq_signal_batch_key"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_key: Mapped[str] = mapped_column(String(64))
    strategy: Mapped[str] = mapped_column(String(80))
    strategy_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    session: Mapped[date] = mapped_column(Date)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("data_snapshots.id"))
    mode: Mapped[str] = mapped_column(String(8))
    parameters_checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SignalORM(Base):
    __tablename__ = "signals"
    __table_args__ = (UniqueConstraint("batch_id", "ticker", name="uq_signal_ticker"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_id: Mapped[str] = mapped_column(ForeignKey("signal_batches.id"))
    ticker: Mapped[str] = mapped_column(String(16))
    rank: Mapped[int] = mapped_column(Integer)
    score: Mapped[float] = mapped_column(Float)
    action: Mapped[str] = mapped_column(String(16))
    reasons_json: Mapped[list[str]] = mapped_column(JSON)
    reference_price: Mapped[float | None] = mapped_column(Float, nullable=True)


class SignalOutcomeORM(Base):
    __tablename__ = "signal_outcomes"
    __table_args__ = (
        UniqueConstraint("signal_id", "horizon", name="uq_signal_outcome_horizon"),
        CheckConstraint("horizon > 0", name="ck_signal_outcome_horizon"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    signal_id: Mapped[str] = mapped_column(ForeignKey("signals.id"))
    horizon: Mapped[int] = mapped_column(Integer)
    outcome_session: Mapped[date] = mapped_column(Date)
    return_value: Mapped[float] = mapped_column(Float)
    reference_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    benchmark_return: Mapped[float | None] = mapped_column(Float, nullable=True)
    snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NewsUniverseSnapshotORM(Base):
    __tablename__ = "news_universe_snapshots"
    __table_args__ = (
        CheckConstraint("mode IN ('demo', 'live')", name="ck_news_universe_mode"),
        CheckConstraint(
            "source_state IN ('latest_screening', 'previous_success')",
            name="ck_news_universe_source_state",
        ),
        CheckConstraint("symbol_count >= 0", name="ck_news_universe_symbol_count"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    screening_id: Mapped[str | None] = mapped_column(
        ForeignKey("screenings.id", ondelete="RESTRICT"), nullable=True
    )
    market_snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("data_snapshots.id", ondelete="RESTRICT"), nullable=True
    )
    mode: Mapped[str] = mapped_column(String(8))
    source_state: Mapped[str] = mapped_column(String(16))
    symbol_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class NewsUniverseSymbolORM(Base):
    __tablename__ = "news_universe_symbols"
    __table_args__ = (
        UniqueConstraint("universe_id", "ticker", name="uq_news_universe_symbol"),
        CheckConstraint("rank IS NULL OR rank >= 1", name="ck_news_universe_symbol_rank"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    universe_id: Mapped[str] = mapped_column(
        ForeignKey("news_universe_snapshots.id", ondelete="RESTRICT"), index=True
    )
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(200))
    sector: Mapped[str | None] = mapped_column(String(120), nullable=True)
    cik: Mapped[str | None] = mapped_column(String(10), nullable=True)
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_top30: Mapped[bool] = mapped_column(Boolean)
    is_holding: Mapped[bool] = mapped_column(Boolean)


class NewsSourceItemORM(Base):
    __tablename__ = "news_source_items"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_news_source_idempotency"),)
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), index=True)
    provider_item_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(256))
    source_name: Mapped[str] = mapped_column(String(160))
    canonical_url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(String(64))
    is_official: Mapped[bool] = mapped_column(Boolean)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON)


class NewsEventORM(Base):
    __tablename__ = "news_events"
    __table_args__ = (
        UniqueConstraint("cluster_id", "version", name="uq_news_event_version"),
        UniqueConstraint("id", "version", name="uq_news_event_id_version"),
        CheckConstraint("version >= 1", name="ck_news_event_version"),
        CheckConstraint(
            "event_type IN ('sec_filing', 'earnings', 'guidance', 'merger', "
            "'regulatory', 'product', 'management', 'macro', 'recall', 'market', 'other')",
            name="ck_news_event_type",
        ),
        CheckConstraint(
            "importance IN ('critical', 'high', 'normal', 'low_confidence')",
            name="ck_news_event_importance",
        ),
        CheckConstraint(
            "importance_score >= 0 AND importance_score <= 100",
            name="ck_news_event_importance_score",
        ),
        Index("ix_news_events_time", "created_at", "id"),
        Index("ix_news_events_importance", "importance"),
        Index("ix_news_events_event_type", "event_type"),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    cluster_id: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_type: Mapped[str] = mapped_column(String(32))
    importance: Mapped[str] = mapped_column(String(24))
    importance_score: Mapped[int] = mapped_column(Integer)
    importance_reasons_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    official: Mapped[bool] = mapped_column(Boolean)
    conflicting_sources: Mapped[bool] = mapped_column(Boolean)
    low_confidence: Mapped[bool] = mapped_column(Boolean)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    event_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NewsEventSourceORM(Base):
    __tablename__ = "news_event_sources"
    __table_args__ = (UniqueConstraint("event_id", "source_item_id", name="uq_news_event_source"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("news_events.id", ondelete="RESTRICT"), index=True
    )
    source_item_id: Mapped[str] = mapped_column(
        ForeignKey("news_source_items.id", ondelete="RESTRICT"), index=True
    )


class NewsEventSymbolORM(Base):
    __tablename__ = "news_event_symbols"
    __table_args__ = (
        UniqueConstraint("event_id", "ticker", name="uq_news_event_symbol"),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name="ck_news_event_symbol_confidence"
        ),
        Index("ix_news_event_symbols_ticker_event", "ticker", "event_id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("news_events.id", ondelete="RESTRICT"), index=True
    )
    ticker: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[float] = mapped_column(Float)
    match_basis: Mapped[str] = mapped_column(String(80))
    is_holding: Mapped[bool] = mapped_column(Boolean)
    is_top30: Mapped[bool] = mapped_column(Boolean)


class NewsAiAnalysisORM(Base):
    __tablename__ = "news_ai_analyses"
    __table_args__ = (
        UniqueConstraint(
            "event_id",
            "event_version",
            "prompt_version",
            "model",
            name="uq_news_ai_analysis",
        ),
        CheckConstraint("event_version >= 1", name="ck_news_ai_event_version"),
        CheckConstraint("state IN ('succeeded', 'failed')", name="ck_news_ai_state"),
        ForeignKeyConstraint(
            ["event_id", "event_version"],
            ["news_events.id", "news_events.version"],
            ondelete="RESTRICT",
            name="fk_news_ai_analysis_event_version",
        ),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), index=True)
    event_version: Mapped[int] = mapped_column(Integer)
    prompt_version: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(160))
    state: Mapped[str] = mapped_column(String(16))
    analysis_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    safe_error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class NewsEventReviewORM(Base):
    __tablename__ = "news_event_reviews"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("news_events.id", ondelete="RESTRICT"), index=True
    )
    review_kind: Mapped[str] = mapped_column(String(80))
    before_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    after_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class NewsIngestionRunORM(Base):
    __tablename__ = "news_ingestion_runs"
    __table_args__ = (
        CheckConstraint("phase IN ('fixed', 'incremental')", name="ck_news_run_phase"),
        CheckConstraint("mode IN ('demo', 'live')", name="ck_news_run_mode"),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'partial', 'failed', 'skipped')",
            name="ck_news_run_status",
        ),
        CheckConstraint(
            "source_count >= 0 AND event_count >= 0 AND symbol_count >= 0 AND unmatched_count >= 0",
            name="ck_news_run_counts",
        ),
        Index("ix_news_ingestion_runs_started_at", "started_at"),
        Index("ix_news_ingestion_runs_status", "status"),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    generic_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="RESTRICT"), nullable=True
    )
    phase: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(8))
    slot: Mapped[str] = mapped_column(String(80))
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    universe_id: Mapped[str] = mapped_column(
        ForeignKey("news_universe_snapshots.id", ondelete="RESTRICT"), index=True
    )
    requested_providers_json: Mapped[list[str]] = mapped_column(JSON)
    source_count: Mapped[int] = mapped_column(Integer)
    event_count: Mapped[int] = mapped_column(Integer)
    symbol_count: Mapped[int] = mapped_column(Integer)
    unmatched_count: Mapped[int] = mapped_column(Integer)
    report_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_summary_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class NewsProviderRunItemORM(Base):
    __tablename__ = "news_provider_run_items"
    __table_args__ = (
        UniqueConstraint("run_id", "provider", name="uq_news_provider_run"),
        CheckConstraint(
            "status IN ('succeeded', 'failed', 'skipped', 'unconfigured', 'unavailable', "
            "'rate_limited', 'degraded')",
            name="ck_news_provider_run_status",
        ),
        CheckConstraint(
            "requests_used >= 0 AND items_received >= 0 AND items_added >= 0 "
            "AND symbols_polled >= 0 AND symbols_pending >= 0",
            name="ck_news_provider_run_counts",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("news_ingestion_runs.id", ondelete="RESTRICT"), index=True
    )
    provider: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24))
    requests_used: Mapped[int] = mapped_column(Integer)
    items_received: Mapped[int] = mapped_column(Integer)
    items_added: Mapped[int] = mapped_column(Integer)
    symbols_polled: Mapped[int] = mapped_column(Integer)
    symbols_pending: Mapped[int] = mapped_column(Integer)
    cursor_before: Mapped[str | None] = mapped_column(Text, nullable=True)
    cursor_after: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class NewsProviderCursorORM(Base):
    __tablename__ = "news_provider_cursors"
    __table_args__ = (
        UniqueConstraint("provider", "scope", name="uq_news_provider_cursor"),
        CheckConstraint(
            "requests_used >= 0 AND consecutive_failures >= 0",
            name="ck_news_provider_cursor_counts",
        ),
        Index("ix_news_provider_cursors_provider_scope", "provider", "scope"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(40))
    scope: Mapped[str] = mapped_column(String(120))
    cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    budget_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    requests_used: Mapped[int] = mapped_column(Integer)
    consecutive_failures: Mapped[int] = mapped_column(Integer)
    circuit_open_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NewsQuarantineItemORM(Base):
    __tablename__ = "news_quarantine_items"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("news_ingestion_runs.id", ondelete="RESTRICT"), index=True
    )
    provider: Mapped[str] = mapped_column(String(40), index=True)
    reason: Mapped[str] = mapped_column(Text)
    safe_payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
