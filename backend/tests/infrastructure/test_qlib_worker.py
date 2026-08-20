from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.qlib_adapter import QlibAdapter, QlibRunRequest


def _diagnostic_runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(command, **kwargs)  # type: ignore[arg-type]
    assert completed.returncode == 0, completed.stderr[-4000:]
    return completed


def _market_frame(sessions: tuple[object, ...]) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    tickers = ("AAPL", "AMZN", "META", "MSFT", "NVDA", "WMT")
    for ticker_index, ticker in enumerate(tickers):
        level = 80.0 + ticker_index * 13.0
        for index, session in enumerate(sessions):
            cycle = np.sin(index / (8.0 + ticker_index)) * 0.012
            close = level * (1.0 + 0.0004 * index + cycle)
            rows.append(
                {
                    "session": pd.Timestamp(session),
                    "ticker": ticker,
                    "open": float(close * (1.0 - 0.001)),
                    "high": float(close * (1.0 + 0.006)),
                    "low": float(close * (1.0 - 0.006)),
                    "close": float(close),
                    "vwap": float(close * (1.0 + np.cos(index / 11.0) * 0.0004)),
                    "volume": float(1_500_000 + ticker_index * 100_000 + index * 100),
                }
            )
    return pd.DataFrame(rows).sort_values(["session", "ticker"], kind="mergesort")


def _dataset_checksum(frame: pd.DataFrame) -> str:
    return canonical_checksum(
        {
            "columns": list(frame.columns),
            "rows": [
                [
                    row.session.isoformat(),
                    row.ticker,
                    row.open,
                    row.high,
                    row.low,
                    row.close,
                    row.vwap,
                    row.volume,
                ]
                for row in frame.itertuples(index=False)
            ],
        }
    )


def _sessions(count: int) -> tuple[object, ...]:
    calendar = TradingCalendar()
    result = [pd.Timestamp("2023-01-03").date()]
    assert calendar.is_session(result[0])
    while len(result) < count:
        result.append(calendar.next_session(result[-1]))
    return tuple(result)


def test_real_alpha158_linear_and_lightgbm_worker(tmp_path: Path) -> None:
    if importlib.util.find_spec("qlib") is None:
        pytest.skip("Qlib optional dependency is not installed")
    sessions = _sessions(360)
    frame = _market_frame(sessions)
    input_path = tmp_path / "input" / "bars.parquet"
    input_path.parent.mkdir()
    frame.to_parquet(input_path, index=False)
    request = QlibRunRequest(
        root=tmp_path,
        dataset_path=input_path,
        context_snapshot_id="context-real-alpha158",
        dataset_checksum=_dataset_checksum(frame),
        feature_family="qlib-alpha158-v1",
        train_end=sessions[239].isoformat(),
        validation_end=sessions[299].isoformat(),
        test_end=sessions[-1].isoformat(),
        seeds=tuple(range(20)),
    )

    result = QlibAdapter(runner=_diagnostic_runner).run(request)

    assert result.status == "completed", result.reason_code
    assert result.qlib_version is not None
    assert result.feature_count == 158
    assert result.seed_count == 20
    assert result.train_rows > 0
    assert result.validation_rows > 0
    assert result.test_rows > 0
    assert result.artifact_checksum is not None


def test_missing_authoritative_vwap_is_structured_unavailable(tmp_path: Path) -> None:
    if importlib.util.find_spec("qlib") is None:
        pytest.skip("Qlib optional dependency is not installed")
    sessions = _sessions(360)
    frame = _market_frame(sessions).drop(columns=["vwap"])
    input_path = tmp_path / "input" / "bars.parquet"
    input_path.parent.mkdir()
    frame.to_parquet(input_path, index=False)
    request = QlibRunRequest(
        root=tmp_path,
        dataset_path=input_path,
        context_snapshot_id="context-without-vwap",
        dataset_checksum="c" * 64,
        feature_family="qlib-alpha158-v1",
        train_end=sessions[239].isoformat(),
        validation_end=sessions[299].isoformat(),
        test_end=sessions[-1].isoformat(),
        seeds=tuple(range(20)),
    )

    result = QlibAdapter(runner=_diagnostic_runner).run(request)

    assert result.status == "unavailable"
    assert result.reason_code == "authoritative_vwap_unavailable"
