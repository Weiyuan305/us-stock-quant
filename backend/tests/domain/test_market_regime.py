import pytest

from us_stock_quant.domain.market_regime import MarketRegimeInputs, score_regime


def test_regime_boundaries_and_labels() -> None:
    risk_off = score_regime(MarketRegimeInputs(400, 410, 420, 0.30, 35, -0.10, 4.2))
    neutral = score_regime(MarketRegimeInputs(410, 405, 400, 0.45, 25, 0.0, 4.2))
    risk_on = score_regime(MarketRegimeInputs(430, 420, 400, 0.70, 15, 0.10, 4.2))

    assert risk_off.label == "risk_off"
    assert risk_off.score == pytest.approx(0)
    assert neutral.label == "neutral"
    assert risk_on.label == "risk_on"
    assert risk_on.score == pytest.approx(100)


def test_components_are_clipped_monotonic_and_ten_year_is_display_only() -> None:
    base = MarketRegimeInputs(430, 420, 400, 0.50, 25, 0.0, 3.0)
    result = score_regime(base)
    changed_yield = score_regime(MarketRegimeInputs(430, 420, 400, 0.50, 25, 0.0, 6.0))

    assert result.components == {
        "spy_above_ma200": pytest.approx(20),
        "ma50_above_ma200": pytest.approx(15),
        "breadth": pytest.approx(15),
        "vix": pytest.approx(12.5),
        "relative_strength": pytest.approx(5),
    }
    assert result.score == changed_yield.score
    assert result.ten_year_yield == pytest.approx(3.0)

    clipped = score_regime(MarketRegimeInputs(430, 420, 400, 0.99, 1, 1.0, 3.0))
    assert clipped.components["breadth"] == 30
    assert clipped.components["vix"] == 25
    assert clipped.components["relative_strength"] == 10
