from __future__ import annotations

import pandas as pd
import pytest

from us_stock_quant.domain.holding_overlay import (
    HoldingSyncStage,
    HoldingSyncState,
    score_holding_against_reference,
)


def _row(index: int, *, ticker: str | None = None) -> dict[str, object]:
    value = float(index + 1)
    return {
        "ticker": ticker or f"T{index:03d}",
        "sector": f"Sector {index % 4}",
        "price": 20.0 + value,
        "median_dollar_volume_20d": 30_000_000.0 + value,
        "valid_sessions": 300,
        "price_coverage": 1.0,
        "price_state": "fresh",
        "momentum_12_1": value,
        "momentum_6_1": value,
        "roe": value,
        "net_margin": value,
        "fcf_margin": value,
        "debt_to_equity": 100.0 - value,
        "earnings_yield": value,
        "fcf_yield": value,
        "volatility_63d": 100.0 - value,
        "max_drawdown_252d": 100.0 - value,
        "beta_252d": 2.0 - value / 100.0,
    }


def _reference() -> pd.DataFrame:
    return pd.DataFrame([_row(index) for index in range(12)])


def test_external_score_does_not_mutate_reference_rows() -> None:
    reference = _reference()
    before = reference.copy(deep=True)

    evidence = score_holding_against_reference(reference, _row(20, ticker="INTC"))

    pd.testing.assert_frame_equal(reference, before)
    assert evidence.ticker == "INTC"
    assert evidence.analysis_origin == "holding_overlay"
    assert evidence.eligible is True
    assert evidence.factor_coverage == pytest.approx(1.0)
    assert evidence.shadow_score is not None
    assert evidence.shadow_rank == 1
    assert evidence.candidate is not None
    assert evidence.candidate.ticker == "INTC"
    assert evidence.candidate.rank == 1


def test_ineligible_holding_has_no_target_candidate() -> None:
    reference = _reference()
    illiquid = {
        **_row(8, ticker="INTC"),
        "median_dollar_volume_20d": 1_000_000.0,
    }

    evidence = score_holding_against_reference(reference, illiquid)

    assert evidence.eligible is False
    assert evidence.candidate is None
    assert evidence.reason_codes == ("liquidity_below_minimum",)


def test_low_factor_coverage_is_review_only() -> None:
    reference = _reference()
    price_only = {
        **_row(8, ticker="INTC"),
        "roe": None,
        "net_margin": None,
        "fcf_margin": None,
        "debt_to_equity": None,
        "earnings_yield": None,
        "fcf_yield": None,
    }

    evidence = score_holding_against_reference(reference, price_only)

    assert evidence.factor_coverage == pytest.approx(0.60)
    assert evidence.shadow_score is None
    assert evidence.shadow_rank is None
    assert evidence.eligible is False
    assert evidence.candidate is None
    assert evidence.reason_codes == ("low_factor_coverage",)


def test_sync_enums_expose_only_real_stages_and_states() -> None:
    assert [stage.value for stage in HoldingSyncStage] == [
        "validating",
        "prices",
        "fundamentals",
        "news",
        "decision",
        "complete",
    ]
    assert [state.value for state in HoldingSyncState] == [
        "queued",
        "running",
        "ready",
        "partial",
        "failed",
    ]
