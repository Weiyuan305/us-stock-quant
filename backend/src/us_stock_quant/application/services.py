from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.backtest import run_price_baseline_backtest
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.data_quality import classify_freshness
from us_stock_quant.domain.errors import ModeMismatchError, StaleDataError
from us_stock_quant.domain.factors import compute_price_factors
from us_stock_quant.domain.market_regime import MarketRegimeInputs, score_regime
from us_stock_quant.domain.models import DataMode, DataState, PortfolioAction, SnapshotRef
from us_stock_quant.domain.performance import compute_performance
from us_stock_quant.domain.portfolio import PortfolioCandidate, build_target_portfolio
from us_stock_quant.domain.research import analyze_factor
from us_stock_quant.domain.risk import analyze_return_risk
from us_stock_quant.domain.screening import run_screening
from us_stock_quant.domain.signals import (
    ExperimentManifest,
    canonical_checksum,
    canonical_json,
    signal_batch_key,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.orm import (
    BacktestEquityORM,
    BacktestORM,
    BacktestTradeORM,
    ExperimentORM,
    FactorStudyORM,
    PortfolioORM,
    PositionORM,
    ResearchNoteORM,
    ScreeningORM,
    SignalBatchORM,
    SignalORM,
    SignalOutcomeORM,
)
from us_stock_quant.infrastructure.repositories import ScreeningRecord, UnitOfWork
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.yahoo_provider import ProviderError, YahooProvider


def jsonable(value: Any) -> Any:
    return json.loads(canonical_json(value))


class DataService:
    def __init__(
        self,
        database: Database,
        store: SnapshotStore,
        demo_provider: DemoProvider,
        yahoo_provider: YahooProvider | None = None,
    ) -> None:
        self.database = database
        self.store = store
        self.demo_provider = demo_provider
        self.yahoo_provider = yahoo_provider or YahooProvider()

    def ensure_demo(self) -> SnapshotRef:
        with UnitOfWork(self.database) as unit:
            active = unit.snapshots.get_active(DataMode.DEMO)
        manifest = self.store.active_manifest(DataMode.DEMO)
        if active is not None and manifest is not None and manifest["snapshot_id"] == active.id:
            return active

        payload = self.demo_provider.seed_payload
        dataset = self.demo_provider.generate(
            start=date.fromisoformat(payload["start_date"]),
            cutoff=date.fromisoformat(payload["cutoff_date"]),
        )
        checksum = dataset.checksum()
        snapshot_id = f"demo-{checksum[:16]}"
        staged = self.store.stage(
            snapshot_id,
            DataMode.DEMO,
            dataset.frames(),
            {
                **dataset.metadata,
                "dataset_checksum": checksum,
                "latest_session": dataset.latest_session,
                "exclusions": dataset.exclusions,
                "provider_version": "demo-v1",
            },
        )
        manifest = self.store.promote(staged)
        snapshot = SnapshotRef(
            snapshot_id,
            DataMode.DEMO,
            dataset.latest_session,
            DataState.FRESH,
        )
        with UnitOfWork(self.database) as unit:
            if unit.snapshots.get(snapshot_id) is None:
                unit.snapshots.add(snapshot, manifest, checksum, active=True)
                unit.commit()
        return snapshot

    def refresh_live(self, *, years: int = 10) -> SnapshotRef:
        if not 2 <= years <= 20:
            raise ValueError("live history must be between 2 and 20 years")
        symbols = sorted(
            self.demo_provider.seed_payload["symbols"], key=lambda item: item["ticker"]
        )
        tickers = [str(item["ticker"]) for item in symbols]
        today = datetime.now(UTC).date()
        end = today + timedelta(days=1)
        start = today - timedelta(days=round(365.25 * years))
        bars = self.yahoo_provider.prices(tickers, start, end)
        if bars.empty:
            raise ProviderError("Yahoo returned no price history", retryable=True)

        sectors = {str(item["ticker"]): str(item["sector"]) for item in symbols}
        names = {str(item["ticker"]): str(item["name"]) for item in symbols}
        bars = bars[bars["ticker"].isin(tickers)].copy()
        bars["sector"] = bars["ticker"].map(sectors)
        bars["adjusted_open"] = bars["open"]
        bars = bars.sort_values(["session", "ticker"]).reset_index(drop=True)
        exclusions: list[dict[str, str]] = []
        usable: list[str] = []
        for ticker in tickers:
            count = int((bars["ticker"] == ticker).sum())
            if count < 252:
                exclusions.append(
                    {
                        "ticker": ticker,
                        "code": "insufficient_live_history",
                        "message": (
                            f"Yahoo returned only {count} sessions; at least 252 are required."
                        ),
                    }
                )
            else:
                usable.append(ticker)
        if not usable:
            raise ProviderError("Yahoo returned no stocks with sufficient history", retryable=True)
        bars = bars[bars["ticker"].isin(usable)].reset_index(drop=True)
        latest_session = pd.to_datetime(bars["session"]).max().date()

        raw_fundamentals = (
            self.yahoo_provider.fundamentals(usable).set_index("ticker").reindex(usable)
        )
        numeric = raw_fundamentals.apply(pd.to_numeric, errors="coerce")
        safe_market_cap = numeric["market_cap"].replace(0, np.nan)
        safe_revenue = numeric["revenue"].replace(0, np.nan)
        fundamentals = pd.DataFrame(
            {
                "ticker": usable,
                "observed_at": latest_session.isoformat(),
                "return_on_equity": numeric["return_on_equity"].to_numpy(),
                "net_margin": numeric["net_margin"].to_numpy(),
                "free_cash_flow_margin": (numeric["free_cash_flow"] / safe_revenue).to_numpy(),
                "debt_to_equity": numeric["debt_to_equity"].to_numpy(),
                "earnings_yield": (numeric["earnings"] / safe_market_cap).to_numpy(),
                "free_cash_flow_yield": (numeric["free_cash_flow"] / safe_market_cap).to_numpy(),
            }
        )
        universe = pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "name": names[ticker],
                    "sector": sectors[ticker],
                    "start_date": start,
                    "end_date": None,
                }
                for ticker in usable
            ]
        )

        market_tickers = ["SPY", "QQQ", "^VIX", "^TNX"]
        market_prices = self.yahoo_provider.prices(market_tickers, start, end)
        series_names = {"SPY": "SPY", "QQQ": "QQQ", "^VIX": "VIX", "^TNX": "TNX"}
        market_prices["series"] = market_prices["ticker"].map(series_names)
        market = (
            market_prices.dropna(subset=["series"])
            .rename(columns={"adjusted_close": "value"})[["session", "series", "value"]]
            .sort_values(["session", "series"])
            .reset_index(drop=True)
        )
        missing_market = sorted(set(series_names.values()).difference(market["series"].unique()))
        if missing_market:
            raise ProviderError(
                f"Yahoo market series are missing: {', '.join(missing_market)}", retryable=True
            )

        frames = {
            "bars": bars,
            "fundamentals": fundamentals,
            "universe": universe,
            "market": market,
        }
        frame_hashes = {}
        for name, frame in frames.items():
            digest = hashlib.sha256(pd.util.hash_pandas_object(frame, index=True).values.tobytes())
            frame_hashes[name] = digest.hexdigest()
        checksum = canonical_checksum(frame_hashes)
        snapshot_id = f"live-{latest_session.isoformat()}-{checksum[:10]}"
        with UnitOfWork(self.database) as unit:
            existing = unit.snapshots.get(snapshot_id)
        if existing is not None:
            return existing

        expected = TradingCalendar().latest_completed_session(datetime.now(UTC))
        state = classify_freshness(expected, latest_session)
        if state is DataState.FRESH and exclusions:
            state = DataState.PARTIAL
        staged = self.store.stage(
            snapshot_id,
            DataMode.LIVE,
            frames,
            {
                "provider": "yahoo-finance-free",
                "provider_version": "yfinance",
                "dataset_checksum": checksum,
                "latest_session": latest_session,
                "symbol_count": len(usable),
                "requested_symbol_count": len(tickers),
                "exclusions": exclusions,
                "history_start": start,
            },
        )
        manifest = self.store.promote(staged)
        snapshot = SnapshotRef(snapshot_id, DataMode.LIVE, latest_session, state)
        with UnitOfWork(self.database) as unit:
            unit.snapshots.add(snapshot, manifest, checksum, active=True)
            unit.commit()
        return snapshot

    def active_snapshot(self, mode: DataMode | None = None) -> SnapshotRef:
        modes = [mode] if mode else [DataMode.DEMO, DataMode.LIVE]
        with UnitOfWork(self.database) as unit:
            for candidate in modes:
                snapshot = unit.snapshots.get_active(candidate)
                if snapshot is not None:
                    return snapshot
        raise KeyError("active_snapshot")

    def manifest(self, mode: DataMode) -> dict[str, Any]:
        manifest = self.store.active_manifest(mode)
        if manifest is None:
            raise KeyError(f"{mode.value}_manifest")
        return manifest

    def read_frame(self, name: str, mode: DataMode) -> pd.DataFrame:
        manifest = self.store.active_manifest(mode)
        if manifest is None:
            other = DataMode.LIVE if mode is DataMode.DEMO else DataMode.DEMO
            other_manifest = self.store.active_manifest(other)
            if other_manifest is not None:
                raise ModeMismatchError(
                    f"{mode.value} data requested while only {other.value} snapshot is active",
                    details={
                        "refs": [
                            {"id": other_manifest["snapshot_id"], "mode": other.value},
                            {"id": "requested", "mode": mode.value},
                        ]
                    },
                )
            raise KeyError(name)
        return self.store.read_frame(manifest, name)

    def status(self, mode: DataMode | None = None) -> dict[str, Any]:
        snapshot = self.active_snapshot(mode)
        manifest = self.manifest(snapshot.mode)
        exclusions = manifest["metadata"].get("exclusions", [])
        return {
            "snapshot_id": snapshot.id,
            "mode": snapshot.mode.value,
            "state": snapshot.state.value,
            "latest_session": snapshot.latest_session,
            "created_at": manifest["created_at"],
            "provider": manifest["metadata"].get("provider"),
            "symbol_count": manifest["metadata"].get("symbol_count"),
            "partial_count": len(exclusions),
            "exclusions": exclusions,
            "can_generate": snapshot.state in {DataState.FRESH, DataState.PARTIAL},
        }


class MarketService:
    def __init__(self, data: DataService) -> None:
        self.data = data

    def overview(self, mode: DataMode | None = None) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(mode)
        bars = self.data.read_frame("bars", snapshot.mode)
        market = self.data.read_frame("market", snapshot.mode)
        spy = market[market["series"] == "SPY"].sort_values("session")["value"].astype(float)
        qqq = market[market["series"] == "QQQ"].sort_values("session")["value"].astype(float)
        vix = float(market[market["series"] == "VIX"].sort_values("session").iloc[-1]["value"])
        ten_year = float(market[market["series"] == "TNX"].sort_values("session").iloc[-1]["value"])
        breadth_values = []
        for _, history in bars.groupby("ticker"):
            closes = history.sort_values("session")["adjusted_close"].astype(float)
            if len(closes) >= 200:
                breadth_values.append(float(closes.iloc[-1] > closes.iloc[-200:].mean()))
        breadth = float(np.mean(breadth_values)) if breadth_values else 0.0
        relative = float(qqq.iloc[-1] / qqq.iloc[-61] - spy.iloc[-1] / spy.iloc[-61])
        regime = score_regime(
            MarketRegimeInputs(
                spy_close=float(spy.iloc[-1]),
                spy_ma50=float(spy.iloc[-50:].mean()),
                spy_ma200=float(spy.iloc[-200:].mean()),
                breadth_above_ma200=breadth,
                vix=vix,
                ndx_spy_relative_return_60d=relative,
                ten_year_yield=ten_year,
            )
        )
        return {
            "snapshot_id": snapshot.id,
            "session": snapshot.latest_session,
            "regime": jsonable(asdict(regime)),
            "indices": {
                "SPY": float(spy.iloc[-1]),
                "QQQ": float(qqq.iloc[-1]),
                "VIX": vix,
                "TNX": ten_year,
            },
            "breadth": breadth,
        }


class ScreeningService:
    def __init__(self, database: Database, data: DataService) -> None:
        self.database = database
        self.data = data

    def _build_frame(self, mode: DataMode) -> pd.DataFrame:
        bars = self.data.read_frame("bars", mode)
        fundamentals = self.data.read_frame("fundamentals", mode).set_index("ticker")
        market = self.data.read_frame("market", mode)
        benchmark = (
            market[market["series"] == "SPY"].sort_values("session")["value"].reset_index(drop=True)
        )
        manifest = self.data.manifest(mode)
        blocked = {
            item["ticker"]
            for item in manifest["metadata"].get("exclusions", [])
            if "ticker" in item
        }
        rows: list[dict[str, Any]] = []
        for ticker, history in bars.groupby("ticker", sort=True):
            history = history.sort_values("session").reset_index(drop=True)
            closes = history["adjusted_close"].astype(float)
            if len(closes) < 253:
                continue
            factors = compute_price_factors(
                closes, benchmark.iloc[-len(closes) :].reset_index(drop=True)
            )
            fundamental = fundamentals.loc[ticker]
            rows.append(
                {
                    "ticker": ticker,
                    "sector": str(history.iloc[-1]["sector"]),
                    "price": float(closes.iloc[-1]),
                    "median_dollar_volume_20d": float(
                        (history["adjusted_close"].astype(float) * history["volume"].astype(float))
                        .iloc[-20:]
                        .median()
                    ),
                    "valid_sessions": len(history),
                    "price_coverage": len(history) / len(benchmark),
                    "price_state": "blocked" if ticker in blocked else "fresh",
                    "momentum_12_1": factors.momentum_12_1,
                    "momentum_6_1": factors.momentum_6_1,
                    "roe": fundamental["return_on_equity"],
                    "net_margin": fundamental["net_margin"],
                    "fcf_margin": fundamental["free_cash_flow_margin"],
                    "debt_to_equity": fundamental["debt_to_equity"],
                    "earnings_yield": fundamental["earnings_yield"],
                    "fcf_yield": fundamental["free_cash_flow_yield"],
                    "volatility_63d": factors.volatility_63d,
                    "max_drawdown_252d": factors.max_drawdown_252d,
                    "beta_252d": factors.beta_252d,
                }
            )
        return pd.DataFrame(rows)

    def create(self, mode: DataMode) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(mode)
        if snapshot.state not in {DataState.FRESH, DataState.PARTIAL}:
            raise StaleDataError(
                "Latest snapshot is not fresh enough to generate signals.",
                details={
                    "snapshot_id": snapshot.id,
                    "latest_session": snapshot.latest_session.isoformat(),
                },
            )
        key = canonical_checksum(
            {
                "snapshot_id": snapshot.id,
                "strategy": "current-multifactor-v1",
                "session": snapshot.latest_session,
            }
        )
        with self.database.session_factory() as session:
            existing = session.scalar(
                select(ScreeningORM).where(ScreeningORM.idempotency_key == key)
            )
            if existing is not None:
                return dict(existing.payload_json)

        screening = run_screening(self._build_frame(mode))
        screening_id = f"screen-{key[:16]}"
        payload = {
            "id": screening_id,
            "snapshot_id": snapshot.id,
            "mode": mode.value,
            "session": snapshot.latest_session,
            "strategy": "current-multifactor-v1",
            "eligible_count": screening.eligible_count,
            "excluded_count": screening.excluded_count,
            "rows": [row.to_dict() for row in screening.rows],
            "created_at": datetime.now(UTC),
        }
        payload = jsonable(payload)
        record = ScreeningRecord(
            screening_id,
            snapshot.id,
            mode,
            snapshot.latest_session,
            "current-multifactor-v1",
            payload,
            key,
            datetime.now(UTC),
        )
        try:
            with UnitOfWork(self.database) as unit:
                unit.screenings.add(record)
                unit.commit()
        except IntegrityError:
            with self.database.session_factory() as session:
                existing = session.scalar(
                    select(ScreeningORM).where(ScreeningORM.idempotency_key == key)
                )
                if existing is None:
                    raise
                return dict(existing.payload_json)
        return payload

    def get(self, screening_id: str) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            row = session.get(ScreeningORM, screening_id)
            return dict(row.payload_json) if row else None

    def latest(self, mode: DataMode | None = None) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(mode)
        with self.database.session_factory() as session:
            row = session.scalar(
                select(ScreeningORM)
                .where(ScreeningORM.mode == snapshot.mode.value)
                .order_by(ScreeningORM.created_at.desc(), ScreeningORM.id.desc())
                .limit(1)
            )
            if row is not None and row.snapshot_id == snapshot.id:
                return dict(row.payload_json)
        return self.create(snapshot.mode)


class StockService:
    def __init__(self, data: DataService, screenings: ScreeningService) -> None:
        self.data = data
        self.screenings = screenings

    def _ticker_data(
        self, ticker: str, mode: DataMode | None = None
    ) -> tuple[DataMode, pd.DataFrame, pd.Series]:
        snapshot = self.data.active_snapshot(mode)
        ticker = ticker.upper()
        bars = self.data.read_frame("bars", snapshot.mode)
        history = bars[bars["ticker"] == ticker].sort_values("session")
        universe = self.data.read_frame("universe", snapshot.mode)
        match = universe[universe["ticker"] == ticker]
        if history.empty or match.empty:
            raise KeyError(ticker)
        return snapshot.mode, history, match.iloc[0]

    def detail(self, ticker: str, mode: DataMode | None = None) -> dict[str, Any]:
        mode, history, member = self._ticker_data(ticker, mode)
        latest = history.iloc[-1]
        previous = history.iloc[-2]
        screening = self.screenings.latest(mode)
        factor = next((row for row in screening["rows"] if row["ticker"] == ticker.upper()), None)
        return {
            "ticker": ticker.upper(),
            "name": member["name"],
            "sector": member["sector"],
            "session": latest["session"],
            "price": float(latest["adjusted_close"]),
            "change": float(latest["adjusted_close"] / previous["adjusted_close"] - 1),
            "screening": factor,
        }

    def bars(self, ticker: str, range_name: str, mode: DataMode | None = None) -> dict[str, Any]:
        _, history, _ = self._ticker_data(ticker, mode)
        lengths = {"1m": 21, "3m": 63, "6m": 126, "1y": 252, "5y": 1260, "max": len(history)}
        length = lengths.get(range_name, 252)
        selected = history.iloc[-length:]
        columns = ["session", "open", "high", "low", "close", "adjusted_close", "volume"]
        return {
            "ticker": ticker.upper(),
            "range": range_name,
            "bars": jsonable(selected[columns].to_dict("records")),
        }

    def factors(self, ticker: str, mode: DataMode | None = None) -> dict[str, Any]:
        mode, _, _ = self._ticker_data(ticker, mode)
        row = next(
            (
                item
                for item in self.screenings.latest(mode)["rows"]
                if item["ticker"] == ticker.upper()
            ),
            None,
        )
        if row is None:
            raise KeyError(ticker)
        return row


class PortfolioService:
    def __init__(self, database: Database, data: DataService, screenings: ScreeningService) -> None:
        self.database = database
        self.data = data
        self.screenings = screenings

    def import_portfolio(self, name: str, positions: list[dict[str, Any]]) -> dict[str, Any]:
        snapshot = self.data.active_snapshot()
        universe = set(self.data.read_frame("universe", snapshot.mode)["ticker"].astype(str))
        valid = [item for item in positions if item["ticker"].upper() in universe]
        invalid = sorted(
            {item["ticker"].upper() for item in positions if item["ticker"].upper() not in universe}
        )
        if not valid:
            raise ValueError("portfolio contains no valid tickers")
        portfolio_id = f"portfolio-{uuid4().hex[:16]}"
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            session.add(
                PortfolioORM(
                    id=portfolio_id,
                    name=name,
                    mode=snapshot.mode.value,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add_all(
                [
                    PositionORM(
                        portfolio_id=portfolio_id,
                        ticker=item["ticker"].upper(),
                        shares=float(item["shares"]),
                        cost_basis=item.get("cost_basis"),
                    )
                    for item in valid
                ]
            )
        return {
            "id": portfolio_id,
            "name": name,
            "mode": snapshot.mode.value,
            "invalid_tickers": invalid,
        }

    def default(self) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            portfolio = session.scalar(
                select(PortfolioORM).order_by(PortfolioORM.updated_at.desc()).limit(1)
            )
            if portfolio is None:
                return None
            positions = session.scalars(
                select(PositionORM).where(PositionORM.portfolio_id == portfolio.id)
            ).all()
            return {
                "id": portfolio.id,
                "name": portfolio.name,
                "mode": portfolio.mode,
                "positions": [
                    {"ticker": item.ticker, "shares": item.shares, "cost_basis": item.cost_basis}
                    for item in positions
                ],
            }

    def analysis(self, portfolio_id: str) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            portfolio = session.get(PortfolioORM, portfolio_id)
            if portfolio is None:
                return None
            positions = session.scalars(
                select(PositionORM).where(PositionORM.portfolio_id == portfolio_id)
            ).all()
        mode = DataMode(portfolio.mode)
        bars = self.data.read_frame("bars", mode)
        histories = {
            ticker: group.sort_values("session") for ticker, group in bars.groupby("ticker")
        }
        values = {
            position.ticker: position.shares
            * float(histories[position.ticker].iloc[-1]["adjusted_close"])
            for position in positions
        }
        total = sum(values.values())
        weights = {ticker: value / total for ticker, value in values.items()}
        returns = (
            pd.DataFrame(
                {
                    ticker: history.set_index("session")["adjusted_close"]
                    .astype(float)
                    .pct_change(fill_method=None)
                    for ticker, history in histories.items()
                    if ticker in weights
                }
            )
            .dropna()
            .iloc[-252:]
        )
        market = self.data.read_frame("market", mode)
        benchmark = (
            market[market["series"] == "SPY"]
            .sort_values("session")
            .set_index("session")["value"]
            .astype(float)
            .pct_change(fill_method=None)
            .reindex(returns.index)
        )
        universe = self.data.read_frame("universe", mode).set_index("ticker")
        sectors = {ticker: str(universe.loc[ticker, "sector"]) for ticker in weights}
        screening = self.screenings.latest(mode)
        candidates = [
            PortfolioCandidate(row["ticker"], row["sector"], row["rank"], row["total_score"])
            for row in screening["rows"]
            if row["eligible"]
        ]
        plan = build_target_portfolio(candidates, set(weights))
        target_weights = {position.ticker: position.weight for position in plan.positions}
        risk = analyze_return_risk(
            weights, returns, benchmark, sectors, target_weights=target_weights
        )
        return {
            "portfolio_id": portfolio_id,
            "session": screening["session"],
            "weights": risk.weights,
            "volatility": risk.volatility,
            "beta": risk.beta,
            "maximum_drawdown": risk.maximum_drawdown,
            "position_concentration": risk.position_concentration,
            "sector_weights": risk.sector_weights,
            "correlation": jsonable(risk.correlation.to_dict()),
            "risk_contributions": risk.risk_contributions,
            "turnover": risk.turnover,
            "actions": [jsonable(asdict(item)) for item in plan.actions],
            "target_positions": [jsonable(asdict(item)) for item in plan.positions],
            "cash_weight": plan.cash_weight,
        }


class BacktestService:
    def __init__(self, database: Database, data: DataService) -> None:
        self.database = database
        self.data = data

    def create(self, mode: DataMode, parameters: dict[str, Any] | None = None) -> str:
        snapshot = self.data.active_snapshot(mode)
        parameters = {"cost_bps": 15.0, "target_size": 20, **(parameters or {})}
        checksum = canonical_checksum(
            {"snapshot_id": snapshot.id, "strategy": "price-baseline-v1", "parameters": parameters}
        )
        with self.database.session_factory() as session:
            existing = session.scalar(select(BacktestORM).where(BacktestORM.checksum == checksum))
            if existing is not None:
                return existing.id

        bars = self.data.read_frame("bars", mode)
        result = run_price_baseline_backtest(
            bars,
            cost_bps=float(parameters["cost_bps"]),
            target_size=int(parameters["target_size"]),
        )
        nav = pd.Series(
            [point.nav for point in result.daily],
            index=pd.to_datetime([point.session for point in result.daily]),
        )
        market = self.data.read_frame("market", mode)
        spy = market[market["series"] == "SPY"].sort_values("session")
        benchmark = (
            pd.Series(spy["value"].astype(float).to_numpy(), index=pd.to_datetime(spy["session"]))
            .reindex(nav.index)
            .ffill()
        )
        benchmark = benchmark / benchmark.iloc[0] * nav.iloc[0]
        performance = compute_performance(
            nav, benchmark, turnover=result.turnover, costs=result.total_costs
        )
        backtest_id = f"backtest-{checksum[:16]}"
        metrics = jsonable(asdict(performance))
        drawdown = nav / nav.cummax() - 1.0
        with self.database.session_factory.begin() as session:
            session.add(
                BacktestORM(
                    id=backtest_id,
                    snapshot_id=snapshot.id,
                    mode=mode.value,
                    strategy="price-baseline-v1",
                    parameters_json=parameters,
                    metrics_json=metrics,
                    checksum=checksum,
                    created_at=datetime.now(UTC),
                )
            )
            session.flush()
            session.add_all(
                [
                    BacktestEquityORM(
                        backtest_id=backtest_id,
                        session=point.session,
                        nav=point.nav,
                        benchmark_nav=float(benchmark.loc[pd.Timestamp(point.session)]),
                        drawdown=float(drawdown.loc[pd.Timestamp(point.session)]),
                    )
                    for point in result.daily
                ]
            )
            session.add_all(
                [
                    BacktestTradeORM(
                        backtest_id=backtest_id,
                        signal_session=trade.signal_session,
                        session=trade.session,
                        ticker=trade.ticker,
                        shares=trade.shares,
                        price=trade.price,
                        cost=trade.cost,
                    )
                    for trade in result.trades
                ]
            )
        return backtest_id

    def get(self, backtest_id: str) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            row = session.get(BacktestORM, backtest_id)
            if row is None:
                return None
            return {
                "id": row.id,
                "snapshot_id": row.snapshot_id,
                "mode": row.mode,
                "strategy": row.strategy,
                "parameters": row.parameters_json,
                "metrics": row.metrics_json,
                "checksum": row.checksum,
                "created_at": row.created_at,
            }

    def list(self) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(BacktestORM).order_by(BacktestORM.created_at.desc())
            ).all()
            return [self.get(row.id) for row in rows if self.get(row.id) is not None]  # type: ignore[misc]

    def equity(self, backtest_id: str) -> list[dict[str, Any]] | None:
        with self.database.session_factory() as session:
            if session.get(BacktestORM, backtest_id) is None:
                return None
            rows = session.scalars(
                select(BacktestEquityORM)
                .where(BacktestEquityORM.backtest_id == backtest_id)
                .order_by(BacktestEquityORM.session)
            ).all()
            return [
                {
                    "session": row.session,
                    "nav": row.nav,
                    "benchmark_nav": row.benchmark_nav,
                    "drawdown": row.drawdown,
                }
                for row in rows
            ]

    def trades(self, backtest_id: str) -> list[dict[str, Any]] | None:
        with self.database.session_factory() as session:
            if session.get(BacktestORM, backtest_id) is None:
                return None
            rows = session.scalars(
                select(BacktestTradeORM)
                .where(BacktestTradeORM.backtest_id == backtest_id)
                .order_by(BacktestTradeORM.session, BacktestTradeORM.id)
            ).all()
            return [
                {
                    "signal_session": row.signal_session,
                    "session": row.session,
                    "ticker": row.ticker,
                    "shares": row.shares,
                    "price": row.price,
                    "cost": row.cost,
                }
                for row in rows
            ]


class ResearchService:
    def __init__(
        self,
        database: Database,
        data: DataService,
        screenings: ScreeningService,
        backtests: BacktestService,
    ) -> None:
        self.database = database
        self.data = data
        self.screenings = screenings
        self.backtests = backtests

    def create_factor_study(self, factor: str = "momentum") -> str:
        snapshot = self.data.active_snapshot()
        bars = self.data.read_frame("bars", snapshot.mode)
        pivot = bars.pivot(index="session", columns="ticker", values="adjusted_close").sort_index()
        month_ends = pivot.groupby(pd.to_datetime(pivot.index).to_period("M")).tail(1).index
        selected_dates = list(month_ends[-15:-1])
        rows: list[dict[str, Any]] = []
        for as_of in selected_dates:
            location = pivot.index.get_loc(as_of)
            if (
                not isinstance(location, (int, np.integer))
                or location < 126
                or location + 20 >= len(pivot)
            ):
                continue
            for ticker in pivot.columns:
                values = pivot[ticker]
                current = values.iloc[location]
                prior = values.iloc[location - 126]
                if pd.isna(current) or pd.isna(prior):
                    continue
                rows.append(
                    {
                        "as_of": as_of,
                        "ticker": ticker,
                        "factor": float(current / prior - 1.0),
                        "feature_observed_at": as_of,
                        "future_return_1d": float(values.iloc[location + 1] / current - 1.0),
                        "future_return_5d": float(values.iloc[location + 5] / current - 1.0),
                        "future_return_20d": float(values.iloc[location + 20] / current - 1.0),
                    }
                )
        study = analyze_factor(pd.DataFrame(rows))
        metrics = jsonable(asdict(study))
        checksum = canonical_checksum(
            {"snapshot_id": snapshot.id, "factor": factor, "metrics": metrics}
        )
        study_id = f"factor-{checksum[:16]}"
        with self.database.session_factory.begin() as session:
            existing = session.scalar(
                select(FactorStudyORM).where(FactorStudyORM.checksum == checksum)
            )
            if existing is not None:
                return existing.id
            session.add(
                FactorStudyORM(
                    id=study_id,
                    snapshot_id=snapshot.id,
                    mode=snapshot.mode.value,
                    factor=factor,
                    metrics_json=metrics,
                    checksum=checksum,
                    created_at=datetime.now(UTC),
                )
            )
        return study_id

    def factor_studies(self) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(FactorStudyORM).order_by(FactorStudyORM.created_at.desc())
            ).all()
            return [
                {
                    "id": row.id,
                    "snapshot_id": row.snapshot_id,
                    "mode": row.mode,
                    "factor": row.factor,
                    "metrics": row.metrics_json,
                    "checksum": row.checksum,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    def create_experiment(self, name: str) -> str:
        snapshot = self.data.active_snapshot()
        backtests = self.backtests.list()
        backtest_id = backtests[0]["id"] if backtests else self.backtests.create(snapshot.mode)
        backtest = self.backtests.get(str(backtest_id))
        assert backtest is not None
        experiment_id = f"experiment-{uuid4().hex[:16]}"
        manifest = ExperimentManifest.create(
            id=experiment_id,
            name=name,
            git_commit="local-worktree",
            snapshot_id=snapshot.id,
            mode=snapshot.mode,
            parameters=backtest["parameters"],
            metrics=backtest["metrics"],
            created_at=datetime.now(UTC),
        )
        with UnitOfWork(self.database) as unit:
            unit.research.add_experiment(manifest)
            unit.commit()
        return experiment_id

    def experiments(self) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(ExperimentORM).order_by(ExperimentORM.created_at.desc())
            ).all()
            return [
                {
                    "id": row.id,
                    "name": row.name,
                    "git_commit": row.git_commit,
                    "snapshot_id": row.snapshot_id,
                    "mode": row.mode,
                    "parameters": row.parameters_json,
                    "metrics": row.metrics_json,
                    "checksum": row.checksum,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    def add_note(self, experiment_id: str, content: str) -> dict[str, Any] | None:
        with self.database.session_factory.begin() as session:
            if session.get(ExperimentORM, experiment_id) is None:
                return None
            row = ResearchNoteORM(
                id=f"note-{uuid4().hex[:16]}",
                experiment_id=experiment_id,
                content=content.strip(),
                created_at=datetime.now(UTC),
            )
            session.add(row)
        return {
            "id": row.id,
            "experiment_id": row.experiment_id,
            "content": row.content,
            "created_at": row.created_at,
        }

    def notes(self, experiment_id: str) -> list[dict[str, Any]] | None:
        with self.database.session_factory() as session:
            if session.get(ExperimentORM, experiment_id) is None:
                return None
            rows = session.scalars(
                select(ResearchNoteORM)
                .where(ResearchNoteORM.experiment_id == experiment_id)
                .order_by(ResearchNoteORM.created_at)
            ).all()
            return [
                {
                    "id": row.id,
                    "experiment_id": row.experiment_id,
                    "content": row.content,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    def create_signals(self, mode: DataMode) -> str:
        snapshot = self.data.active_snapshot(mode)
        if snapshot.state not in {DataState.FRESH, DataState.PARTIAL}:
            raise StaleDataError("Latest snapshot is not fresh enough to generate signals.")
        screening = self.screenings.latest(mode)
        parameters = {"screening_id": screening["id"], "target_size": 20}
        batch_key = signal_batch_key(
            "current-multifactor-v1",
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
        batch_id = f"signals-{batch_key[:16]}"
        rows = [row for row in screening["rows"] if row["status"] == "candidate"]
        with self.database.session_factory.begin() as session:
            session.add(
                SignalBatchORM(
                    id=batch_id,
                    batch_key=batch_key,
                    strategy="current-multifactor-v1",
                    session=snapshot.latest_session,
                    snapshot_id=snapshot.id,
                    mode=mode.value,
                    parameters_checksum=canonical_checksum(parameters),
                    created_at=datetime.now(UTC),
                )
            )
            session.add_all(
                [
                    SignalORM(
                        id=f"signal-{batch_key[:10]}-{row['ticker']}",
                        batch_id=batch_id,
                        ticker=row["ticker"],
                        rank=row["rank"],
                        score=row["total_score"],
                        action=PortfolioAction.ADD.value,
                        reasons_json=row["positive_drivers"],
                    )
                    for row in rows
                ]
            )
        return batch_id

    def signals(self) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            batches = session.scalars(
                select(SignalBatchORM).order_by(SignalBatchORM.created_at.desc())
            ).all()
            result = []
            for batch in batches:
                signals = session.scalars(
                    select(SignalORM).where(SignalORM.batch_id == batch.id).order_by(SignalORM.rank)
                ).all()
                ids = [signal.id for signal in signals]
                outcomes = (
                    session.scalars(
                        select(SignalOutcomeORM).where(SignalOutcomeORM.signal_id.in_(ids))
                    ).all()
                    if ids
                    else []
                )
                by_signal: dict[str, list[dict[str, Any]]] = {}
                for outcome in outcomes:
                    by_signal.setdefault(outcome.signal_id, []).append(
                        {
                            "horizon": outcome.horizon,
                            "outcome_session": outcome.outcome_session,
                            "return_value": outcome.return_value,
                        }
                    )
                result.append(
                    {
                        "id": batch.id,
                        "key": batch.batch_key,
                        "strategy": batch.strategy,
                        "session": batch.session,
                        "snapshot_id": batch.snapshot_id,
                        "mode": batch.mode,
                        "parameters_checksum": batch.parameters_checksum,
                        "created_at": batch.created_at,
                        "signals": [
                            {
                                "id": signal.id,
                                "ticker": signal.ticker,
                                "rank": signal.rank,
                                "score": signal.score,
                                "action": signal.action,
                                "reasons": signal.reasons_json,
                                "outcomes": by_signal.get(signal.id, []),
                            }
                            for signal in signals
                        ],
                    }
                )
            return result
