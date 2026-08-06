from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from us_stock_quant.domain.portfolio import PortfolioCandidate, build_target_portfolio
from us_stock_quant.domain.statistics import maximum_drawdown, percentile_score


@dataclass(frozen=True, slots=True)
class BacktestSignal:
    session: date
    ranked_tickers: tuple[str, ...]
    target_weights: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class BacktestTrade:
    signal_session: date
    session: date
    ticker: str
    shares: float
    shares_after: float
    price: float
    notional: float
    cost: float


@dataclass(frozen=True, slots=True)
class DailyAccount:
    session: date
    cash: float
    market_value: float
    nav: float
    weights: dict[str, float]
    cash_weight: float


@dataclass(frozen=True, slots=True)
class BacktestResult:
    signals: tuple[BacktestSignal, ...]
    trades: tuple[BacktestTrade, ...]
    daily: tuple[DailyAccount, ...]
    total_costs: float
    turnover: float


def _universe_on(
    session: date,
    all_tickers: set[str],
    universe_by_session: dict[date, set[str]] | None,
) -> set[str]:
    if not universe_by_session:
        return set(all_tickers)
    effective = [candidate for candidate in universe_by_session if candidate <= session]
    return set(universe_by_session[max(effective)]) if effective else set()


def _rank_at_close(
    histories: dict[str, pd.DataFrame],
    session: date,
    universe: set[str],
) -> list[PortfolioCandidate]:
    raw: list[dict[str, object]] = []
    for ticker in sorted(universe):
        full_history = histories.get(ticker)
        if full_history is None:
            continue
        end = int(
            np.searchsorted(
                full_history["_session_ordinal"].to_numpy(), session.toordinal(), side="right"
            )
        )
        ticker_history = full_history.iloc[:end]
        closes = pd.to_numeric(ticker_history["adjusted_close"], errors="coerce").dropna()
        if len(closes) < 253:
            continue
        momentum_12_1 = float(closes.iloc[-22] / closes.iloc[-253] - 1.0)
        momentum_6_1 = float(closes.iloc[-22] / closes.iloc[-127] - 1.0)
        momentum = momentum_12_1 * 0.6 + momentum_6_1 * 0.4
        returns = closes.pct_change(fill_method=None).dropna().iloc[-63:]
        volatility = float(returns.std(ddof=1) * np.sqrt(252))
        drawdown = maximum_drawdown(closes.iloc[-252:])
        sector = str(ticker_history.iloc[-1].get("sector", "Unknown"))
        raw.append(
            {
                "ticker": ticker,
                "sector": sector,
                "momentum": momentum,
                "risk": -(volatility * 0.4 + drawdown * 0.6),
            }
        )
    if not raw:
        return []
    scored = pd.DataFrame(raw)
    scored["momentum_score"] = percentile_score(scored["momentum"])
    scored["risk_score"] = percentile_score(scored["risk"])
    scored["score"] = scored["momentum_score"] * 0.65 + scored["risk_score"] * 0.35
    scored = scored.sort_values(["score", "ticker"], ascending=[False, True])
    return [
        PortfolioCandidate(
            ticker=str(row.ticker),
            sector=str(row.sector),
            rank=rank,
            score=float(row.score),
        )
        for rank, row in enumerate(scored.itertuples(index=False), start=1)
    ]


def run_price_baseline_backtest(
    bars: pd.DataFrame,
    *,
    universe_by_session: dict[date, set[str]] | None = None,
    initial_cash: float = 100_000.0,
    cost_bps: float = 15.0,
    target_size: int = 20,
) -> BacktestResult:
    required = {"session", "ticker", "adjusted_open", "adjusted_close"}
    missing = sorted(required.difference(bars.columns))
    if missing:
        raise ValueError(f"missing backtest columns: {', '.join(missing)}")
    history = bars.copy()
    history["session"] = pd.to_datetime(history["session"]).dt.date
    history = history.sort_values(["session", "ticker"]).drop_duplicates(["session", "ticker"])
    sessions = sorted(history["session"].unique())
    all_tickers = set(map(str, history["ticker"].unique()))
    histories = {}
    for ticker, group in history.groupby("ticker", sort=False):
        ticker_history = group.sort_values("session").reset_index(drop=True)
        ticker_history["_session_ordinal"] = ticker_history["session"].map(date.toordinal)
        histories[str(ticker)] = ticker_history
    close_lookup = history.pivot(index="session", columns="ticker", values="adjusted_close")
    open_lookup = history.pivot(index="session", columns="ticker", values="adjusted_open")

    cash = float(initial_cash)
    shares: dict[str, float] = {}
    signals: list[BacktestSignal] = []
    trades: list[BacktestTrade] = []
    daily: list[DailyAccount] = []
    pending: BacktestSignal | None = None
    total_traded = 0.0
    cost_rate = cost_bps / 10_000.0

    for session_index, session in enumerate(sessions):
        opens = open_lookup.loc[session]
        closes = close_lookup.loc[session]
        if pending is not None:
            target_weights = dict(pending.target_weights)
            equity_open = cash + sum(
                quantity * float(opens[ticker])
                for ticker, quantity in shares.items()
                if ticker in opens and pd.notna(opens[ticker])
            )
            deltas: dict[str, float] = {}
            for ticker in sorted(set(shares) | set(target_weights)):
                if ticker not in opens or pd.isna(opens[ticker]):
                    continue
                price = float(opens[ticker])
                current = shares.get(ticker, 0.0)
                desired = equity_open * target_weights.get(ticker, 0.0) / price
                deltas[ticker] = desired - current

            for ticker in sorted(deltas, key=lambda item: (deltas[item] >= 0, item)):
                delta = deltas[ticker]
                price = float(opens[ticker])
                if delta > 0:
                    affordable = max(0.0, cash / (price * (1.0 + cost_rate)))
                    delta = min(delta, affordable)
                if abs(delta) <= 1e-12:
                    continue
                notional = delta * price
                cost = abs(notional) * cost_rate
                cash -= notional + cost
                shares_after = max(0.0, shares.get(ticker, 0.0) + delta)
                if shares_after <= 1e-12:
                    shares.pop(ticker, None)
                    shares_after = 0.0
                else:
                    shares[ticker] = shares_after
                total_traded += abs(notional)
                trades.append(
                    BacktestTrade(
                        signal_session=pending.session,
                        session=session,
                        ticker=ticker,
                        shares=delta,
                        shares_after=shares_after,
                        price=price,
                        notional=notional,
                        cost=cost,
                    )
                )
            pending = None

        market_value = sum(
            quantity * float(closes[ticker])
            for ticker, quantity in shares.items()
            if ticker in closes and pd.notna(closes[ticker])
        )
        nav = cash + market_value
        weights = {
            ticker: quantity * float(closes[ticker]) / nav
            for ticker, quantity in sorted(shares.items())
            if nav > 0 and ticker in closes and pd.notna(closes[ticker])
        }
        cash_weight = cash / nav if nav > 0 else 1.0
        daily.append(DailyAccount(session, cash, market_value, nav, weights, cash_weight))

        is_month_end = (
            session_index < len(sessions) - 1 and sessions[session_index + 1].month != session.month
        )
        if is_month_end:
            universe = _universe_on(session, all_tickers, universe_by_session)
            candidates = _rank_at_close(histories, session, universe)
            if candidates:
                plan = build_target_portfolio(
                    candidates,
                    set(shares),
                    target_size=target_size,
                    position_weight=1.0 / target_size,
                )
                pending = BacktestSignal(
                    session=session,
                    ranked_tickers=tuple(candidate.ticker for candidate in candidates),
                    target_weights=tuple(
                        (position.ticker, position.weight) for position in plan.positions
                    ),
                )
                signals.append(pending)

    total_costs = sum(trade.cost for trade in trades)
    average_nav = float(np.mean([point.nav for point in daily])) if daily else initial_cash
    turnover = total_traded / average_nav if average_nav else 0.0
    return BacktestResult(tuple(signals), tuple(trades), tuple(daily), total_costs, turnover)
