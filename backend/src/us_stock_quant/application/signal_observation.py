from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select

from us_stock_quant.domain.backtest import price_baseline_candidates
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode, DataState, PortfolioAction
from us_stock_quant.domain.signals import canonical_checksum, signal_batch_key
from us_stock_quant.domain.universe_history import membership_by_session
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import SignalBatchORM, SignalORM, SignalOutcomeORM

_STRATEGY = "price-baseline-v2"
_HORIZONS = (1, 5, 20)


def _universe_on(history: dict[date, set[str]], session: date) -> set[str]:
    effective = [candidate for candidate in history if candidate <= session]
    return set(history[max(effective)]) if effective else set()


def _month_end_session(session: date) -> bool:
    return TradingCalendar().next_session(session).month != session.month


class SignalObservationService:
    def __init__(self, database: Database, data: Any, *, target_size: int = 20) -> None:
        if target_size <= 0:
            raise ValueError("target_size must be positive")
        self.database = database
        self.data = data
        self.target_size = target_size

    def generate(self, mode: DataMode) -> str | None:
        snapshot = self.data.active_snapshot(mode)
        if snapshot.state not in {DataState.FRESH, DataState.PARTIAL}:
            return None
        bars = self.data.read_frame("bars", mode)
        if not _month_end_session(snapshot.latest_session):
            return None
        market = self.data.read_frame("market", mode)
        spy = market[market["series"] == "SPY"].sort_values("session")
        benchmark = pd.Series(
            spy["value"].astype(float).to_numpy(),
            index=pd.to_datetime(spy["session"]).dt.date,
        )
        history = membership_by_session(self.data.read_frame("universe_history", mode))
        universe = _universe_on(history, snapshot.latest_session)
        parameters = {"target_size": self.target_size}
        batch_key = signal_batch_key(
            _STRATEGY,
            snapshot.latest_session,
            snapshot.id,
            parameters,
        )
        with self.database.session_factory() as session:
            existing = session.scalar(
                select(SignalBatchORM).where(SignalBatchORM.batch_key == batch_key)
            )
            if existing is not None:
                return existing.id
        candidates = price_baseline_candidates(
            bars,
            benchmark,
            universe=universe,
            session=snapshot.latest_session,
            target_size=self.target_size,
        )
        if not candidates:
            return None
        batch_id = f"signals-{batch_key[:16]}"
        created_at = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            session.add(
                SignalBatchORM(
                    id=batch_id,
                    batch_key=batch_key,
                    strategy=_STRATEGY,
                    session=snapshot.latest_session,
                    snapshot_id=snapshot.id,
                    mode=mode.value,
                    parameters_checksum=canonical_checksum(parameters),
                    created_at=created_at,
                )
            )
            session.add_all(
                SignalORM(
                    id=f"signal-{batch_key[:10]}-{candidate.ticker}",
                    batch_id=batch_id,
                    ticker=candidate.ticker,
                    rank=candidate.rank,
                    score=candidate.score,
                    action=PortfolioAction.ADD.value,
                    reasons_json=[
                        "价格策略 V2 月末研究候选",
                        f"目标权重 {candidate.target_weight:.2%}",
                    ],
                    reference_price=candidate.reference_price,
                )
                for candidate in candidates
            )
        return batch_id

    def settle_due(self, mode: DataMode) -> int:
        snapshot = self.data.active_snapshot(mode)
        if snapshot.state not in {DataState.FRESH, DataState.PARTIAL}:
            return 0
        bars = self.data.read_frame("bars", mode).copy()
        bars["session"] = pd.to_datetime(bars["session"]).dt.date
        market = self.data.read_frame("market", mode).copy()
        market["session"] = pd.to_datetime(market["session"]).dt.date
        spy = (
            market[market["series"] == "SPY"]
            .drop_duplicates("session", keep="last")
            .set_index("session")["value"]
            .astype(float)
        )
        with self.database.session_factory() as session:
            batches = session.scalars(
                select(SignalBatchORM).where(
                    SignalBatchORM.mode == mode.value,
                    SignalBatchORM.strategy == _STRATEGY,
                    SignalBatchORM.session < snapshot.latest_session,
                )
            ).all()
            existing = {
                (item.signal_id, item.horizon)
                for item in session.scalars(select(SignalOutcomeORM)).all()
            }
            signal_rows = {
                batch.id: session.scalars(
                    select(SignalORM).where(SignalORM.batch_id == batch.id)
                ).all()
                for batch in batches
            }
        pending: list[SignalOutcomeORM] = []
        now = datetime.now(UTC)
        for batch in batches:
            sessions = sorted(
                set(bars.loc[bars["session"] > batch.session, "session"]).intersection(spy.index)
            )
            if batch.session not in spy.index:
                continue
            benchmark_base = float(spy.loc[batch.session])
            if not np.isfinite(benchmark_base) or benchmark_base <= 0:
                continue
            for signal in signal_rows[batch.id]:
                if signal.reference_price is None or signal.reference_price <= 0:
                    continue
                ticker_bars = (
                    bars[bars["ticker"] == signal.ticker]
                    .drop_duplicates("session", keep="last")
                    .set_index("session")["adjusted_close"]
                )
                for horizon in _HORIZONS:
                    if (signal.id, horizon) in existing or len(sessions) < horizon:
                        continue
                    outcome_session = sessions[horizon - 1]
                    if outcome_session not in ticker_bars.index:
                        continue
                    price = float(ticker_bars.loc[outcome_session])
                    benchmark_price = float(spy.loc[outcome_session])
                    values = (price, benchmark_price)
                    if any(not np.isfinite(value) or value <= 0 for value in values):
                        continue
                    outcome_key = canonical_checksum({"signal": signal.id, "horizon": horizon})
                    pending.append(
                        SignalOutcomeORM(
                            id=f"outcome-{outcome_key[:16]}",
                            signal_id=signal.id,
                            horizon=horizon,
                            outcome_session=outcome_session,
                            return_value=price / signal.reference_price - 1.0,
                            benchmark_return=benchmark_price / benchmark_base - 1.0,
                            snapshot_id=snapshot.id,
                            created_at=now,
                        )
                    )
        if not pending:
            return 0
        with self.database.session_factory.begin() as session:
            session.add_all(pending)
        return len(pending)


class LiveResearchRefreshService:
    def __init__(self, data: Any, screenings: Any, observations: Any) -> None:
        self.data = data
        self.screenings = screenings
        self.observations = observations

    def run(self, *, years: int = 10):  # type: ignore[no-untyped-def]
        snapshot = self.data.refresh_live(years=years)
        self.screenings.create(DataMode.LIVE)
        self.observations.settle_due(DataMode.LIVE)
        self.observations.generate(DataMode.LIVE)
        return snapshot
