import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.market_regime import (
    MarketRegimeInputs,
    realized_volatility_20,
    realized_volatility_percentile,
    score_regime,
)


def test_regime_boundaries_and_labels() -> None:
    risk_off = score_regime(MarketRegimeInputs(400, 410, 420, 0.30, 0.40, 1.0, -0.10, 4.2))
    neutral = score_regime(MarketRegimeInputs(410, 405, 400, 0.45, 0.25, 0.50, 0.0, 4.2))
    risk_on = score_regime(MarketRegimeInputs(430, 420, 400, 0.70, 0.10, 0.0, 0.10, 4.2))

    assert risk_off.label == "risk_off"
    assert risk_off.score == pytest.approx(0)
    assert neutral.label == "neutral"
    assert risk_on.label == "risk_on"
    assert risk_on.score == pytest.approx(100)


def test_components_are_clipped_monotonic_and_ten_year_is_display_only() -> None:
    base = MarketRegimeInputs(430, 420, 400, 0.50, 0.20, 0.50, 0.0, 3.0)
    result = score_regime(base)
    changed_yield = score_regime(
        MarketRegimeInputs(430, 420, 400, 0.50, 0.20, 0.50, 0.0, 6.0)
    )

    assert result.components == {
        "spy_above_ma200": pytest.approx(20),
        "ma50_above_ma200": pytest.approx(15),
        "breadth": pytest.approx(15),
        "spy_rv20": pytest.approx(12.5),
        "relative_strength": pytest.approx(5),
    }
    assert result.score == changed_yield.score
    assert result.ten_year_yield == pytest.approx(3.0)

    clipped = score_regime(MarketRegimeInputs(430, 420, 400, 0.99, 0.01, 0.0, 1.0, 3.0))
    assert clipped.components["breadth"] == 30
    assert clipped.components["spy_rv20"] == 25
    assert clipped.components["relative_strength"] == 10


def test_rv20_uses_log_returns_and_no_future_rows() -> None:
    values = pd.Series([100 * (1.01**index) for index in range(273)])

    rv = realized_volatility_20(values.iloc[:272])
    percentile = realized_volatility_percentile(values.iloc[:272], lookback=252)
    expected = float(
        np.log(values.iloc[:272]).diff().dropna().iloc[-20:].std(ddof=1)
        * np.sqrt(252)
    )

    assert rv == pytest.approx(expected, rel=1e-12, abs=1e-15)
    assert percentile == realized_volatility_percentile(
        values,
        lookback=252,
        as_of_index=271,
    )
