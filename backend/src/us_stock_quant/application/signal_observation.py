from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from us_stock_quant.domain.backtest import price_baseline_candidates
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode, DataState, PortfolioAction
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import membership_by_session
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import SignalBatchORM, SignalORM, SignalOutcomeORM

from .active_strategy import ActiveStrategyResolver, ResolvedStrategy, rebalance_due

_STRATEGY = "price-baseline-v2"
_HORIZONS = (1, 5, 20)


def _universe_on(history: dict[date, set[str]], session: date) -> set[str]:
    effective = [candidate for candidate in history if candidate <= session]
    return set(history[max(effective)]) if effective else set()


def _month_end_session(session: date) -> bool:
    return TradingCalendar().next_session(session).month != session.month


class SignalObservationService:
    def __init__(
        self,
        database: Database,
        data: Any,
        *,
        target_size: int | None = None,
        active_strategies: ActiveStrategyResolver | None = None,
        screenings: Any | None = None,
    ) -> None:
        if target_size is not None and target_size <= 0:
            raise ValueError("target_size must be positive")
        self.database = database
        self.data = data
        self.target_size = target_size
        self.active_strategies = active_strategies or ActiveStrategyResolver(database)
        self.screenings = screenings

    def _resolved(self, mode: DataMode) -> ResolvedStrategy | None:
        if mode is DataMode.LIVE and self.target_size is None:
            return self.active_strategies.resolve(mode)
        return None

    def generate(self, mode: DataMode, *, session: Session | None = None) -> str | None:
        if session is None:
            with self.database.session_factory.begin() as owned_session:
                return self._generate(mode, owned_session)
        return self._generate(mode, session)

    def _generate(self, mode: DataMode, session: Session) -> str | None:
        snapshot = self.data.active_snapshot(mode)
        if snapshot.state not in {DataState.FRESH, DataState.PARTIAL}:
            return None
        resolved = self._resolved(mode)
        target_size = self.target_size if resolved is None else resolved.recipe.target_size
        if target_size is None:
            raise AssertionError("signal target size is unavailable")
        bars = self.data.read_frame("bars", mode)
        if resolved is None:
            due = _month_end_session(snapshot.latest_session)
        else:
            due = rebalance_due(snapshot.latest_session, resolved.recipe.rebalance_rule)
        if not due:
            return None
        market = self.data.read_frame("market", mode)
        spy = market[market["series"] == "SPY"].sort_values("session")
        benchmark = pd.Series(
            spy["value"].astype(float).to_numpy(),
            index=pd.to_datetime(spy["session"]).dt.date,
        )
        benchmark = benchmark[~benchmark.index.duplicated(keep="last")]
        if snapshot.latest_session not in benchmark.index:
            return None
        benchmark_base = float(benchmark.loc[snapshot.latest_session])
        if not np.isfinite(benchmark_base) or benchmark_base <= 0:
            return None
        history = membership_by_session(self.data.read_frame("universe_history", mode))
        universe = _universe_on(history, snapshot.latest_session)
        strategy = _STRATEGY if resolved is None else "formal-versioned-v1"
        strategy_version_id = None if resolved is None else resolved.version_id
        parameters = {
            "target_size": target_size,
            "rebalance_rule": "monthly" if resolved is None else resolved.recipe.rebalance_rule,
            "strategy_version_id": strategy_version_id,
        }
        parameters_checksum = canonical_checksum(parameters)
        batch_key = canonical_checksum(
            {
                "strategy": strategy,
                "strategy_version_id": strategy_version_id,
                "mode": mode.value,
                "session": snapshot.latest_session,
                "parameters_checksum": parameters_checksum,
            }
        )
        existing = session.scalar(
            select(SignalBatchORM).where(SignalBatchORM.batch_key == batch_key)
        )
        if existing is not None:
            return existing.id
        signal_rows: list[dict[str, object]]
        if resolved is not None and self.screenings is not None:
            screening = self.screenings.latest_existing(mode)
            if (
                screening is None
                or screening.get("snapshot_id") != snapshot.id
                or screening.get("strategy_version_id") != resolved.version_id
                or str(screening.get("session")) != snapshot.latest_session.isoformat()
            ):
                raise RuntimeError("versioned signal requires the exact current screening")
            selected = sorted(
                (
                    row
                    for row in screening.get("rows", [])
                    if row.get("eligible") is True and isinstance(row.get("rank"), int)
                ),
                key=lambda row: (int(row["rank"]), str(row["ticker"])),
            )[:target_size]
            signal_rows = [
                {
                    "ticker": str(row["ticker"]),
                    "rank": int(row["rank"]),
                    "score": float(row["total_score"]),
                    "reference_price": float(row["reference_price"]),
                    "target_weight": 1.0 / target_size,
                }
                for row in selected
            ]
        elif resolved is None or resolved.version_id == "strategy-price-baseline-v2":
            candidates = price_baseline_candidates(
                bars,
                benchmark,
                universe=universe,
                session=snapshot.latest_session,
                target_size=target_size,
            )
            signal_rows = [
                {
                    "ticker": candidate.ticker,
                    "rank": candidate.rank,
                    "score": candidate.score,
                    "reference_price": candidate.reference_price,
                    "target_weight": candidate.target_weight,
                }
                for candidate in candidates
            ]
        else:
            raise RuntimeError("candidate signal generation requires versioned screening evidence")
        if not signal_rows:
            return None
        if resolved is not None and self.active_strategies.resolve(mode) != resolved:
            raise RuntimeError("active strategy changed while building the signal batch")
        batch_id = f"signals-{batch_key[:16]}"
        created_at = datetime.now(UTC)
        batch_insert = sqlite_insert(SignalBatchORM).values(
            id=batch_id,
            batch_key=batch_key,
            strategy=strategy,
            strategy_version_id=strategy_version_id,
            session=snapshot.latest_session,
            snapshot_id=snapshot.id,
            mode=mode.value,
            parameters_checksum=parameters_checksum,
            created_at=created_at,
        )
        inserted = session.execute(
            batch_insert.on_conflict_do_nothing(index_elements=["batch_key"])
        ).rowcount
        if inserted == 0:
            existing = session.scalar(
                select(SignalBatchORM).where(SignalBatchORM.batch_key == batch_key)
            )
            if existing is None:
                raise RuntimeError("signal batch conflict could not be reconciled")
            return existing.id
        session.execute(
            sqlite_insert(SignalORM),
            [
                {
                    "id": f"signal-{batch_key[:10]}-{candidate['ticker']}",
                    "batch_id": batch_id,
                    "ticker": candidate["ticker"],
                    "rank": candidate["rank"],
                    "score": candidate["score"],
                    "action": PortfolioAction.ADD.value,
                    "reasons_json": [
                        (
                            "正式策略调仓研究候选"
                            if resolved is not None
                            else "价格策略 V2 月末研究候选"
                        ),
                        f"目标权重 {float(candidate['target_weight']):.2%}",
                    ],
                    "reference_price": candidate["reference_price"],
                }
                for candidate in signal_rows
            ],
        )
        return batch_id

    def settle_due(self, mode: DataMode, *, session: Session | None = None) -> int:
        if session is None:
            with self.database.session_factory.begin() as owned_session:
                return self._settle_due(mode, owned_session)
        return self._settle_due(mode, session)

    def _settle_due(self, mode: DataMode, session: Session) -> int:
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
        batches = session.scalars(
            select(SignalBatchORM).where(
                SignalBatchORM.mode == mode.value,
                or_(
                    SignalBatchORM.strategy_version_id.is_not(None),
                    SignalBatchORM.strategy == _STRATEGY,
                ),
                SignalBatchORM.session < snapshot.latest_session,
            )
        ).all()
        existing = {
            (item.signal_id, item.horizon)
            for item in session.scalars(select(SignalOutcomeORM)).all()
        }
        signal_rows = {
            batch.id: session.scalars(select(SignalORM).where(SignalORM.batch_id == batch.id)).all()
            for batch in batches
        }
        pending: list[dict[str, object]] = []
        now = datetime.now(UTC)
        calendar = TradingCalendar()
        for batch in batches:
            target_sessions = calendar.future_sessions(batch.session, max(_HORIZONS))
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
                if batch.session not in ticker_bars.index:
                    continue
                settlement_reference = float(ticker_bars.loc[batch.session])
                if not np.isfinite(settlement_reference) or settlement_reference <= 0:
                    continue
                for horizon in _HORIZONS:
                    if (signal.id, horizon) in existing:
                        continue
                    outcome_session = target_sessions[horizon - 1]
                    if (
                        outcome_session > snapshot.latest_session
                        or outcome_session not in ticker_bars.index
                        or outcome_session not in spy.index
                    ):
                        continue
                    price = float(ticker_bars.loc[outcome_session])
                    benchmark_price = float(spy.loc[outcome_session])
                    values = (price, benchmark_price)
                    if any(not np.isfinite(value) or value <= 0 for value in values):
                        continue
                    outcome_key = canonical_checksum({"signal": signal.id, "horizon": horizon})
                    pending.append(
                        {
                            "id": f"outcome-{outcome_key[:16]}",
                            "signal_id": signal.id,
                            "horizon": horizon,
                            "outcome_session": outcome_session,
                            "return_value": price / settlement_reference - 1.0,
                            "reference_price": settlement_reference,
                            "benchmark_return": benchmark_price / benchmark_base - 1.0,
                            "snapshot_id": snapshot.id,
                            "created_at": now,
                        }
                    )
        if not pending:
            return 0
        statement = sqlite_insert(SignalOutcomeORM).values(pending)
        result = session.execute(
            statement.on_conflict_do_nothing(index_elements=["signal_id", "horizon"])
        )
        return max(0, result.rowcount or 0)


class LiveResearchRefreshService:
    def __init__(self, data: Any, screenings: Any, observations: Any) -> None:
        self.data = data
        self.screenings = screenings
        self.observations = observations

    def run(self, *, years: int = 10):  # type: ignore[no-untyped-def]
        with self.data.live_refresh_lock():
            return self._run_locked(years=years)

    def _run_locked(self, *, years: int):  # type: ignore[no-untyped-def]
        try:
            previous = self.data.active_snapshot(DataMode.LIVE)
            previous_manifest = self.data.manifest(DataMode.LIVE)
        except KeyError:
            previous = None
            previous_manifest = None
        try:
            snapshot = self.data.refresh_live(years=years)
            self.screenings.create(DataMode.LIVE)
            with self.observations.database.session_factory.begin() as session:
                self.observations.generate(DataMode.LIVE, session=session)
                self.observations.settle_due(DataMode.LIVE, session=session)
            return snapshot
        except Exception:
            self.data.restore_active(DataMode.LIVE, previous, previous_manifest)
            raise
