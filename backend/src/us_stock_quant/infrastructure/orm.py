from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PortfolioORM(Base):
    __tablename__ = "portfolios"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(8))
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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
