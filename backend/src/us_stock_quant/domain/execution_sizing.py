from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from types import MappingProxyType
from typing import Literal

from us_stock_quant.domain.decision_readiness import DecisionReadinessState
from us_stock_quant.domain.decision_risk import daily_loss_halted
from us_stock_quant.domain.execution_profile import ExecutionProfile


@dataclass(frozen=True, slots=True)
class PositionInput:
    ticker: str
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class SizingRequest:
    readiness: DecisionReadinessState
    settled_cash: Decimal
    positions: tuple[PositionInput, ...]
    prices: Mapping[str, Decimal]
    target_weights: Mapping[str, Decimal]
    sectors: Mapping[str, str]
    profile: ExecutionProfile
    risk_exits: Mapping[str, Decimal] = field(default_factory=dict)
    kelly_caps: Mapping[str, Decimal] = field(default_factory=dict)
    opening_equity: Decimal | None = None
    current_equity: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ResearchTarget:
    ticker: str
    target_weight: Decimal
    target_notional: Decimal


@dataclass(frozen=True, slots=True)
class ManualOrder:
    ticker: str
    side: Literal["buy", "sell"]
    quantity: Decimal
    reference_price: Decimal
    notional: Decimal
    estimated_fee: Decimal
    risk_exit: Decimal | None = None
    planned_max_loss: Decimal | None = None
    risk_budget: Decimal | None = None
    kelly_cap: Decimal | None = None
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SizingResult:
    research_targets: Mapping[str, ResearchTarget]
    orders: tuple[ManualOrder, ...]
    reason_codes: tuple[str, ...]
    total_buy_notional: Decimal
    total_sell_notional: Decimal
    total_fees: Decimal
    estimated_cash_after: Decimal


def _round_quantity(value: Decimal, increment: Decimal, *, up: bool = False) -> Decimal:
    units = (value / increment).to_integral_value(rounding=ROUND_UP if up else ROUND_DOWN)
    return units * increment


def _fee(profile: ExecutionProfile, notional: Decimal) -> Decimal:
    return profile.fee_fixed + notional * profile.fee_rate


def size_manual_actions(request: SizingRequest) -> SizingResult:
    if request.settled_cash < 0:
        raise ValueError("settled cash cannot be negative")
    tickers = set(request.target_weights)
    if any(weight < 0 for weight in request.target_weights.values()):
        raise ValueError("target weights cannot be negative")
    if sum(request.target_weights.values(), Decimal("0")) > Decimal("1.0000001"):
        raise ValueError("target weights exceed one")
    required_prices = tickers | {item.ticker for item in request.positions}
    if any(
        ticker not in request.prices or request.prices[ticker] <= 0 for ticker in required_prices
    ):
        raise ValueError("target or current-position price is unavailable")
    current_quantities = {item.ticker: item.quantity for item in request.positions}
    equity = request.settled_cash + sum(
        (
            quantity * request.prices[ticker]
            for ticker, quantity in current_quantities.items()
            if ticker in request.prices
        ),
        Decimal("0"),
    )
    targets = MappingProxyType(
        {
            ticker: ResearchTarget(ticker, weight, equity * weight)
            for ticker, weight in sorted(request.target_weights.items())
        }
    )
    if request.readiness is not DecisionReadinessState.MANUAL_ACTIONABLE:
        return SizingResult(
            targets,
            (),
            ("decision_not_manual_actionable",),
            Decimal("0"),
            Decimal("0"),
            Decimal("0"),
            request.settled_cash,
        )

    band_notional = equity * request.profile.rebalance_band_ratio
    halt = daily_loss_halted(
        request.opening_equity,
        request.current_equity,
        request.profile.daily_loss_halt_ratio,
    )
    sells: list[ManualOrder] = []
    buy_needs: list[tuple[str, Decimal]] = []
    for ticker in sorted(tickers | set(current_quantities)):
        price = request.prices.get(ticker)
        if price is None or price <= 0:
            continue
        current_notional = current_quantities.get(ticker, Decimal("0")) * price
        target_notional = targets.get(
            ticker, ResearchTarget(ticker, Decimal("0"), Decimal("0"))
        ).target_notional
        delta = target_notional - current_notional
        if abs(delta) <= band_notional:
            continue
        if delta < 0:
            quantity = min(
                current_quantities.get(ticker, Decimal("0")),
                _round_quantity((-delta) / price, request.profile.quantity_increment),
            )
            notional = quantity * price
            if quantity > 0 and notional >= request.profile.minimum_order_notional:
                fee = _fee(request.profile, notional)
                if fee > request.settled_cash + notional:
                    continue
                sells.append(
                    ManualOrder(
                        ticker,
                        "sell",
                        quantity,
                        price,
                        notional,
                        fee,
                    )
                )
        else:
            buy_needs.append((ticker, delta))

    sell_notional = sum((order.notional for order in sells), Decimal("0"))
    sell_fees = sum((order.estimated_fee for order in sells), Decimal("0"))
    reserve = equity * request.profile.cash_buffer_ratio
    available = max(Decimal("0"), request.settled_cash - reserve - sell_fees)
    if request.profile.allow_unsettled_sale_proceeds:
        available += sell_notional
    buys: list[ManualOrder] = []
    risk_evidence_missing = False
    for ticker, desired in sorted(buy_needs, key=lambda item: (-item[1], item[0])):
        if halt is not False:
            continue
        price = request.prices[ticker]
        risk_exit = request.risk_exits.get(ticker)
        kelly_cap = request.kelly_caps.get(ticker)
        if (
            risk_exit is None
            or not risk_exit.is_finite()
            or risk_exit < 0
            or risk_exit >= price
            or kelly_cap is None
            or not kelly_cap.is_finite()
            or not Decimal("0") <= kelly_cap <= Decimal("1")
        ):
            risk_evidence_missing = True
            continue
        risk_budget = equity * request.profile.single_trade_risk_ratio
        risk_quantity = _round_quantity(
            risk_budget / (price - risk_exit),
            request.profile.quantity_increment,
        )
        target_weight = request.target_weights[ticker]
        kelly_quantity = _round_quantity(
            equity * min(target_weight, kelly_cap) / price,
            request.profile.quantity_increment,
        )
        maximum_before_fee = max(Decimal("0"), available - request.profile.fee_fixed)
        if request.profile.fee_rate > 0:
            maximum_before_fee /= Decimal("1") + request.profile.fee_rate
        notional_budget = min(desired, maximum_before_fee)
        quantity = min(
            _round_quantity(notional_budget / price, request.profile.quantity_increment),
            risk_quantity,
            kelly_quantity,
        )
        notional = quantity * price
        fee = _fee(request.profile, notional) if quantity > 0 else Decimal("0")
        if quantity <= 0 or notional < request.profile.minimum_order_notional:
            continue
        if notional + fee > available:
            continue
        buys.append(
            ManualOrder(
                ticker,
                "buy",
                quantity,
                price,
                notional,
                fee,
                risk_exit=risk_exit,
                planned_max_loss=quantity * (price - risk_exit),
                risk_budget=risk_budget,
                kelly_cap=kelly_cap,
            )
        )
        available -= notional + fee
    buy_notional = sum((order.notional for order in buys), Decimal("0"))
    buy_fees = sum((order.estimated_fee for order in buys), Decimal("0"))
    total_fees = sell_fees + buy_fees
    cash_after = request.settled_cash + sell_notional - buy_notional - total_fees
    reasons: list[str] = []
    if halt is True:
        reasons.append("daily_risk_halt")
    elif halt is None and buy_needs:
        reasons.append("daily_halt_evidence_unavailable")
    if risk_evidence_missing:
        reasons.append("risk_sizing_evidence_unavailable")
    if buy_needs and len(buys) < len(buy_needs):
        reasons.append("cash_or_minimum_notional_constrained")
    return SizingResult(
        targets,
        tuple([*sells, *buys]),
        tuple(reasons),
        buy_notional,
        sell_notional,
        total_fees,
        cash_after,
    )
