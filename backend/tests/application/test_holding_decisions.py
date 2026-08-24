from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError

from us_stock_quant.application.holding_decisions import HoldingDecisionBuilder
from us_stock_quant.domain.models import DataMode


def _holding(*, eligible: bool) -> dict[str, object]:
    return {
        "ticker": "INTC",
        "shares": 10,
        "cost_basis": 22,
        "reference_price": 20,
        "sector": "Technology",
        "analysis_origin": "holding_overlay",
        "sync_state": "ready",
        "factor_evidence": {
            "eligible": eligible,
            "factor_coverage": 0.8,
            "shadow_score": 70.0 if eligible else None,
            "shadow_rank": 18 if eligible else None,
            "group_scores": {
                "momentum": 61.2,
                "quality": 82.4,
                "value": 45.1,
                "risk": 70.0,
            },
            "reason_codes": [] if eligible else ["low_factor_coverage"],
        },
        "data_coverage": {
            "sessions": 253,
            "first_session": "2025-08-13",
            "last_session": "2026-08-13",
        },
    }


def test_eligible_overlay_gets_real_five_percent_amount_and_shares() -> None:
    result = HoldingDecisionBuilder().build(
        _holding(eligible=True),
        target={"ticker": "INTC", "sector": "Technology", "rank": 18, "score": 70, "weight": 0.05},
        account_value=10_000,
        volatility=0.2,
        risk_contribution=0.03,
    )

    assert result["action"] == "increase"
    assert result["target_weight"] == 0.05
    assert result["target_value"] == 500
    assert result["target_shares"] == 25
    assert result["share_delta"] == 15
    assert result["dollar_delta"] == 300
    assert result["analysis_origin"] == "holding_overlay"
    assert result["factor_coverage"] == 0.8
    assert result["shadow_rank"] == 18
    assert result["positive_drivers"] == ["质量 82", "风险 70"]
    assert result["risk_driver"] == "估值 45"
    assert result["factor_details"] == {
        "group_scores": {
            "momentum": 61.2,
            "quality": 82.4,
            "value": 45.1,
            "risk": 70.0,
        },
        "reason_codes": [],
    }
    assert result["news_evidence_state"] == "unavailable"


def test_ineligible_overlay_review_has_null_target_fields() -> None:
    result = HoldingDecisionBuilder().build(
        _holding(eligible=False),
        target=None,
        account_value=10_000,
        volatility=0.2,
        risk_contribution=0.03,
    )

    assert result["action"] == "review"
    assert result["side"] == "hold"
    assert result["reason_codes"] == ["low_factor_coverage"]
    assert result["positive_drivers"] == ["质量 82", "风险 70"]
    assert result["risk_driver"] == "估值 45"
    assert result["factor_details"]["reason_codes"] == ["low_factor_coverage"]
    for key in (
        "target_weight",
        "target_value",
        "target_shares",
        "share_delta",
        "dollar_delta",
        "weight_delta",
    ):
        assert result[key] is None


def test_eligible_overlay_outside_target_gets_an_explicit_exit() -> None:
    result = HoldingDecisionBuilder().build(
        _holding(eligible=True),
        target=None,
        account_value=10_000,
        volatility=0.2,
        risk_contribution=0.03,
    )

    assert result["action"] == "exit"
    assert result["side"] == "sell"
    assert result["target_weight"] == 0
    assert result["target_value"] == 0
    assert result["target_shares"] == 0
    assert result["share_delta"] == -10
    assert result["dollar_delta"] == -200
    assert result["weight_delta"] == pytest.approx(-0.02)


def test_news_evidence_never_changes_overlay_target_weight() -> None:
    builder = HoldingDecisionBuilder()
    target = {"ticker": "INTC", "sector": "Technology", "rank": 18, "score": 70, "weight": 0.05}
    positive = builder.build(
        _holding(eligible=True),
        target=target,
        account_value=10_000,
        volatility=0.2,
        risk_contribution=0.03,
        news=[{"title": "Demand accelerates", "importance": "high"}],
    )
    negative = builder.build(
        _holding(eligible=True),
        target=target,
        account_value=10_000,
        volatility=0.2,
        risk_contribution=0.03,
        news=[{"title": "Demand slows", "importance": "high"}],
    )

    assert positive["target_weight"] == negative["target_weight"] == pytest.approx(0.05)
    assert positive["news_evidence"] != negative["news_evidence"]
    assert positive["news_evidence_state"] == negative["news_evidence_state"] == "available"


def test_news_read_failure_does_not_block_quantitative_holding_decision() -> None:
    class BrokenNews:
        def recent_ticker_evidence(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise OperationalError("select", {}, RuntimeError("offline"))

    builder = HoldingDecisionBuilder(BrokenNews())

    news = builder.recent_news("INTC", DataMode.LIVE)
    result = builder.build(
        _holding(eligible=True),
        target={"ticker": "INTC", "sector": "Technology", "rank": 18, "score": 70, "weight": 0.05},
        account_value=10_000,
        volatility=0.2,
        risk_contribution=0.03,
        news=news,
    )

    assert result["target_weight"] == 0.05
    assert result["news_evidence"] == []
    assert result["news_evidence_state"] == "unavailable"
