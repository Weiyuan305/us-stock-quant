from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest


def _runtime(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    vendor_root = Path(__file__).resolve().parents[3] / "third_party" / "autoquant-v2"
    monkeypatch.syspath_prepend(str(vendor_root))
    return importlib.import_module("autoquant.factor_runtime")


def test_causality_audit_allows_a_legitimate_long_warmup_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(monkeypatch)
    timestamps = pd.date_range("2024-01-02", periods=300, freq="B", tz="UTC")
    frame = pd.DataFrame(
        {
            "timestamp": timestamps,
            "open": range(100, 400),
            "high": range(100, 400),
            "low": range(100, 400),
            "close": range(100, 400),
            "volume": 1.0,
        }
    )
    panel = runtime.build_factor_panel(
        {"AAPL": frame.copy(), "MSFT": frame.copy()},
        universe=["AAPL", "MSFT"],
    )

    def compute_factor(value: pd.DataFrame) -> pd.Series:
        return value.groupby("asset", sort=False)["close"].pct_change(
            252,
            fill_method=None,
        )

    def compute_factor_components(value: pd.DataFrame) -> pd.DataFrame:
        return pd.DataFrame({"momentum_252d": compute_factor(value)}, index=value.index)

    module = SimpleNamespace(
        FACTOR_COMPONENTS={
            "momentum_252d": {
                "label": "252-session momentum",
                "role": "cross-sectional-score",
                "intervals": ["base"],
                "hypothesis": "Long-horizon momentum may rank future returns.",
            }
        },
        compute_factor=compute_factor,
        compute_factor_components=compute_factor_components,
    )

    result = runtime.evaluate_factor(module, panel)

    assert result.values.notna().sum() == 96
    assert len(result.causality_cuts) == 3


def test_full_sample_without_any_finite_factor_value_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(monkeypatch)
    timestamps = pd.date_range("2024-01-02", periods=20, freq="B", tz="UTC")
    frame = pd.DataFrame(
        {
            "timestamp": timestamps,
            "open": range(20),
            "high": range(20),
            "low": range(20),
            "close": range(20),
            "volume": 1.0,
        }
    )
    panel = runtime.build_factor_panel({"AAPL": frame}, universe=["AAPL"])
    module = SimpleNamespace(
        compute_factor=lambda value: pd.Series(float("nan"), index=value.index)
    )

    with pytest.raises(runtime.FactorRuntimeError, match="no finite observation") as error:
        runtime.evaluate_factor(module, panel)

    assert error.value.code == "factor.empty"
