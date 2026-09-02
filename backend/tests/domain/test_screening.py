import json

import pandas as pd
import pytest

from tests.application.test_active_strategy import _resolved
from us_stock_quant.domain.models import ScreeningStatus
from us_stock_quant.domain.screening import factor_driver_labels, run_screening


def make_row(index: int) -> dict[str, object]:
    value = float(index + 1)
    return {
        "ticker": f"T{index:03d}",
        "sector": f"Sector {index % 9}",
        "price": 20 + value,
        "median_dollar_volume_20d": 30_000_000 + value,
        "valid_sessions": 300,
        "price_coverage": 1.0,
        "price_state": "fresh",
        "momentum_12_1": value,
        "momentum_6_1": value,
        "roe": value,
        "net_margin": value,
        "fcf_margin": value,
        "debt_to_equity": 100 - value,
        "earnings_yield": value,
        "fcf_yield": value,
        "volatility_63d": 100 - value,
        "max_drawdown_252d": 100 - value,
        "beta_252d": 2 - value / 100,
    }


def test_screening_enforces_eligibility_and_assigns_rank_statuses() -> None:
    rows = [make_row(index) for index in range(45)]
    rows.append({**make_row(45), "ticker": "PENNY", "price": 5.0})
    rows.append({**make_row(46), "ticker": "ILLIQ", "median_dollar_volume_20d": 1_000_000})
    rows.append({**make_row(47), "ticker": "SHORT", "valid_sessions": 200})
    rows.append({**make_row(48), "ticker": "GAPS", "price_coverage": 0.5})
    rows.append({**make_row(49), "ticker": "BLOCK", "price_state": "blocked"})

    result = run_screening(pd.DataFrame(rows))
    eligible = [row for row in result.rows if row.eligible]
    excluded = {row.ticker: row for row in result.rows if not row.eligible}

    # Winsorization clips the two upper extremes to the same value; ticker is the stable tiebreak.
    assert [row.ticker for row in eligible[:3]] == ["T043", "T044", "T042"]
    assert all(row.status is ScreeningStatus.CANDIDATE for row in eligible[:20])
    assert all(row.status is ScreeningStatus.WATCH for row in eligible[20:40])
    assert all(row.status is ScreeningStatus.OUTSIDE for row in eligible[40:])
    assert eligible[0].reference_price == 64.0
    assert excluded["PENNY"].reference_price == 5.0
    assert {reason.code for reason in excluded["PENNY"].exclusion_reasons} == {
        "price_below_minimum"
    }
    assert {reason.code for reason in excluded["ILLIQ"].exclusion_reasons} == {
        "liquidity_below_minimum"
    }
    assert {reason.code for reason in excluded["SHORT"].exclusion_reasons} == {
        "insufficient_history"
    }
    assert {reason.code for reason in excluded["GAPS"].exclusion_reasons} == {"low_coverage"}
    assert {reason.code for reason in excluded["BLOCK"].exclusion_reasons} == {"blocked_price_data"}


def test_screening_is_stable_across_input_order_and_explains_drivers() -> None:
    frame = pd.DataFrame([make_row(index) for index in range(12)])

    forward = run_screening(frame)
    reversed_result = run_screening(frame.iloc[::-1].reset_index(drop=True))

    assert [row.to_dict() for row in forward.rows] == [
        row.to_dict() for row in reversed_result.rows
    ]
    first = forward.rows[0]
    assert len(first.positive_drivers) == 2
    assert first.risk_driver
    assert 0 <= first.total_score <= 100


def test_screening_keeps_eligible_rows_with_an_explicit_missing_factor_group() -> None:
    rows = [make_row(index) for index in range(12)]
    rows[0] = {
        **rows[0],
        "ticker": "AEP",
        "roe": None,
        "net_margin": None,
        "fcf_margin": None,
        "debt_to_equity": None,
    }

    result = run_screening(pd.DataFrame(rows))
    aep = next(row for row in result.rows if row.ticker == "AEP")

    assert aep.eligible is True
    assert aep.factor_coverage == 0.75
    assert aep.quality_score is None
    assert all(not driver.startswith("质量") for driver in aep.positive_drivers)
    assert not aep.risk_driver.startswith("质量")
    assert '"quality_score": null' in json.dumps(aep.to_dict(), allow_nan=False)


def test_factor_driver_labels_are_shared_and_deterministic_for_holding_evidence() -> None:
    positive, risk = factor_driver_labels(
        {"momentum": 61.2, "quality": 82.4, "value": 45.1, "risk": 70.0}
    )

    assert positive == ("质量 82", "风险 70")
    assert risk == "估值 45"

    tied, tied_risk = factor_driver_labels(
        {"momentum": 50.0, "quality": 50.0, "value": None, "risk": 50.0}
    )
    assert tied == ("动量 50", "质量 50")
    assert tied_risk == "动量 50"

    with pytest.raises(ValueError, match="score is invalid"):
        factor_driver_labels(
            {"momentum": float("nan"), "quality": 50.0, "value": 40.0, "risk": 30.0}
        )


def test_versioned_screening_exposes_only_active_factor_contributions() -> None:
    frame = pd.DataFrame([make_row(index) for index in range(12)])
    frame["alpha"] = [float(index) for index in range(len(frame))]
    frame["beta"] = [float(index) / 2.0 for index in range(len(frame))]
    resolved = _resolved((0.6, 0.4))

    result = run_screening(frame, resolved)
    row = next(item for item in result.rows if item.eligible)

    assert [item.factor_version_id for item in row.factor_contributions] == [
        link.factor_version_id for link in resolved.recipe.factors
    ]
    assert all(item.state == "available" for item in row.factor_contributions)
    assert sum(item.contribution or 0.0 for item in row.factor_contributions) == pytest.approx(
        row.total_score
    )
