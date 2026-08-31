from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.screening import factor_driver_labels

_NEWS_FIELDS = frozenset(
    {
        "id",
        "title",
        "event_type",
        "importance",
        "published_at",
        "match_basis",
        "sources",
        "source_count",
    }
)


class HoldingDecisionBuilder:
    def __init__(self, news_repository: Any | None = None) -> None:
        self.news_repository = news_repository

    def recent_news(self, ticker: str, mode: DataMode) -> tuple[Mapping[str, object], ...] | None:
        if self.news_repository is None:
            return None
        try:
            return self.news_repository.recent_ticker_evidence(ticker, mode=mode, limit=3)
        except SQLAlchemyError:
            return None

    def recent_news_batch(
        self,
        tickers: Sequence[str],
        mode: DataMode,
    ) -> dict[str, tuple[Mapping[str, object], ...] | None]:
        normalized = tuple(sorted({str(ticker).strip().upper() for ticker in tickers if ticker}))
        if self.news_repository is None:
            return dict.fromkeys(normalized)
        batch_reader = getattr(self.news_repository, "recent_ticker_evidence_batch", None)
        if batch_reader is None:
            return {ticker: self.recent_news(ticker, mode) for ticker in normalized}
        try:
            values = batch_reader(normalized, mode=mode, limit=3)
            return {ticker: values.get(ticker, ()) for ticker in normalized}
        except SQLAlchemyError:
            return dict.fromkeys(normalized)

    @staticmethod
    def _news_evidence(
        news: Sequence[Mapping[str, object]] | None,
    ) -> list[dict[str, object]]:
        if news is None:
            return []
        return [
            {key: value for key, value in item.items() if key in _NEWS_FIELDS} for item in news[:3]
        ]

    def build(
        self,
        position: Mapping[str, object],
        *,
        target: Mapping[str, object] | None,
        account_value: float,
        volatility: float,
        risk_contribution: float | None,
        news: Sequence[Mapping[str, object]] | None = None,
        weight_tolerance: float = 0.005,
    ) -> dict[str, object]:
        ticker = str(position["ticker"])
        shares = float(position["shares"])
        price = float(position["reference_price"])
        if (
            not ticker
            or not math.isfinite(shares)
            or shares <= 0
            or not math.isfinite(price)
            or price <= 0
            or not math.isfinite(account_value)
            or account_value <= 0
        ):
            raise ValueError("holding decision inputs are invalid")
        evidence = position.get("factor_evidence")
        factor = dict(evidence) if isinstance(evidence, Mapping) else {}
        raw_groups = factor.get("group_scores")
        groups = dict(raw_groups) if isinstance(raw_groups, Mapping) else None
        positive_drivers, risk_driver = (
            factor_driver_labels(groups) if groups is not None else ((), "")
        )
        reason_codes = list(factor.get("reason_codes", []))
        current_value = shares * price
        current_weight = current_value / account_value
        cost_basis = position.get("cost_basis")
        cost = float(cost_basis) if cost_basis is not None else None
        risk_share = (
            float(risk_contribution) / volatility
            if risk_contribution is not None and volatility > 0
            else None
        )
        common: dict[str, object] = {
            "ticker": ticker,
            "company_name": position.get("company_name", ticker),
            "rank": factor.get("shadow_rank"),
            "score": factor.get("shadow_score"),
            "current_holding": True,
            "sector": position.get("sector"),
            "current_shares": shares,
            "current_price": price,
            "current_value": current_value,
            "current_weight": current_weight,
            "cost_basis": cost,
            "unrealized_return": price / cost - 1 if cost is not None and cost > 0 else None,
            "risk_share": risk_share,
            "positive_drivers": list(positive_drivers),
            "risk_driver": risk_driver or None,
            "factor_details": (
                None
                if groups is None
                else {
                    "group_scores": groups,
                    "reason_codes": reason_codes,
                }
            ),
            "analysis_origin": "holding_overlay",
            "data_status": position.get("sync_state", "ready"),
            "factor_coverage": factor.get("factor_coverage"),
            "shadow_score": factor.get("shadow_score"),
            "shadow_rank": factor.get("shadow_rank"),
            "reason_codes": reason_codes,
            "data_coverage": position.get("data_coverage"),
            "reference_session": (
                position.get("data_coverage", {}).get("last_session")
                if isinstance(position.get("data_coverage"), Mapping)
                else None
            ),
            "price_source": "holding_overlay_adjusted_close",
            "news_evidence": self._news_evidence(news),
            "news_evidence_state": "unavailable" if news is None else "available",
        }
        if target is None and factor.get("eligible") is not True:
            return {
                **common,
                "action": "review",
                "side": "hold",
                "reason": "证据不足或未进入组合约束，保留当前仓位并建议专项复核。",
                "target_shares": None,
                "share_delta": None,
                "target_value": None,
                "dollar_delta": None,
                "target_weight": None,
                "weight_delta": None,
            }

        if target is None:
            return {
                **common,
                "action": "exit",
                "side": "sell",
                "reason": "持仓证据完整但未进入受约束目标组合，模型目标权重为 0%。",
                "target_shares": 0.0,
                "share_delta": -shares,
                "target_value": 0.0,
                "dollar_delta": -current_value,
                "target_weight": 0.0,
                "weight_delta": -current_weight,
            }

        target_weight = float(target["weight"])
        if not math.isfinite(target_weight) or not 0 < target_weight <= 1:
            raise ValueError("holding target weight is invalid")
        target_value = account_value * target_weight
        target_shares = target_value / price
        share_delta = target_shares - shares
        dollar_delta = target_value - current_value
        weight_delta = target_weight - current_weight
        if weight_delta < -weight_tolerance:
            action = "reduce"
            side = "sell"
            reason = (
                f"当前权重 {current_weight:.1%} 高于模型目标 {target_weight:.1%}，"
                f"建议降低 {abs(weight_delta):.1%}。"
            )
        elif weight_delta > weight_tolerance:
            action = "increase"
            side = "buy"
            reason = (
                f"当前权重 {current_weight:.1%} 低于模型目标 {target_weight:.1%}，"
                f"建议增加 {weight_delta:.1%}。"
            )
        else:
            action = "hold"
            side = "hold"
            reason = "当前权重已接近模型目标，保持仓位。"
        return {
            **common,
            "rank": target.get("rank", common["rank"]),
            "score": target.get("score", common["score"]),
            "sector": target.get("sector", common["sector"]),
            "action": action,
            "side": side,
            "reason": reason,
            "target_shares": target_shares,
            "share_delta": share_delta,
            "target_value": target_value,
            "dollar_delta": dollar_delta,
            "target_weight": target_weight,
            "weight_delta": weight_delta,
        }
