from __future__ import annotations

import json
import math
import os
import struct
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.qlib_adapter import QlibRunRequest, QlibRunResult

_BAR_COLUMNS = ("session", "ticker", "open", "high", "low", "close", "vwap", "volume")


class _Unavailable(Exception):
    def __init__(self, request: QlibRunRequest, code: str) -> None:
        self.request = request
        self.code = code
        super().__init__(code)


def _safe_dataset(root: Path, request: dict[str, object]) -> tuple[QlibRunRequest, pd.DataFrame]:
    if set(request) != {
        "context_snapshot_id",
        "dataset_checksum",
        "feature_family",
        "train_end",
        "validation_end",
        "test_end",
        "seeds",
        "dataset_path",
        "checksum",
    }:
        raise ValueError("Qlib worker request shape is invalid")
    relative = request["dataset_path"]
    if type(relative) is not str:
        raise ValueError("Qlib worker dataset path is invalid")
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Qlib worker dataset path is invalid")
    seeds = request["seeds"]
    if not isinstance(seeds, list):
        raise ValueError("Qlib worker seeds are invalid")
    parsed = QlibRunRequest(
        root=root,
        dataset_path=root.joinpath(*parts),
        context_snapshot_id=request["context_snapshot_id"],  # type: ignore[arg-type]
        dataset_checksum=request["dataset_checksum"],  # type: ignore[arg-type]
        feature_family=request["feature_family"],  # type: ignore[arg-type]
        train_end=request["train_end"],  # type: ignore[arg-type]
        validation_end=request["validation_end"],  # type: ignore[arg-type]
        test_end=request["test_end"],  # type: ignore[arg-type]
        seeds=tuple(seeds),  # type: ignore[arg-type]
        checksum=request["checksum"],  # type: ignore[arg-type]
    )
    frame = pd.read_parquet(parsed.dataset_path)
    if tuple(frame.columns) != _BAR_COLUMNS:
        if "vwap" not in frame.columns:
            raise _Unavailable(parsed, "authoritative_vwap_unavailable")
        raise ValueError("Qlib Alpha158 requires exact authoritative OHLCVW schema")
    if len(frame) < 1 or len(frame) > 5_000_000:
        raise ValueError("Qlib dataset rows are out of bounds")
    if frame.duplicated(["session", "ticker"]).any():
        raise ValueError("Qlib dataset contains duplicate observations")
    if not pd.api.types.is_datetime64_any_dtype(frame["session"]):
        raise ValueError("Qlib sessions must be datetime64")
    if not pd.api.types.is_string_dtype(frame["ticker"]):
        raise ValueError("Qlib tickers must be strings")
    if (
        frame["ticker"].isna().any()
        or frame["ticker"].str.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,15}").eq(False).any()
    ):
        raise ValueError("Qlib tickers are invalid")
    numeric = frame.loc[:, _BAR_COLUMNS[2:]]
    if any(not pd.api.types.is_float_dtype(numeric[column]) for column in numeric):
        raise ValueError("Qlib market fields must be float typed")
    if not np.isfinite(numeric.to_numpy(dtype=float)).all():
        raise ValueError("Qlib market fields must be finite")
    if (frame.loc[:, ("open", "high", "low", "close", "vwap")] <= 0).any().any():
        raise ValueError("Qlib prices must be positive")
    if (frame["volume"] < 0).any():
        raise ValueError("Qlib volume must be nonnegative")
    actual_checksum = canonical_checksum(
        {
            "columns": list(_BAR_COLUMNS),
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
    if actual_checksum != parsed.dataset_checksum:
        raise ValueError("Qlib dataset checksum is invalid")
    return parsed, frame.sort_values(["session", "ticker"], kind="mergesort").reset_index(drop=True)


def _write_provider(frame: pd.DataFrame, provider: Path) -> None:
    sessions = tuple(
        pd.Timestamp(item) for item in frame["session"].drop_duplicates().sort_values()
    )
    if len(sessions) < 260:
        raise LookupError("insufficient_qlib_history")
    calendar = TradingCalendar()
    expected = [sessions[0].date()]
    while expected[-1] < sessions[-1].date():
        expected.append(calendar.next_session(expected[-1]))
    if tuple(item.date() for item in sessions) != tuple(expected):
        raise ValueError("Qlib dataset must use the exact XNYS session axis")
    tickers = tuple(sorted(frame["ticker"].unique()))
    provider.joinpath("calendars").mkdir(parents=True)
    provider.joinpath("instruments").mkdir()
    provider.joinpath("calendars", "day.txt").write_text(
        "\n".join(item.strftime("%Y-%m-%d") for item in sessions) + "\n",
        encoding="utf-8",
    )
    provider.joinpath("instruments", "all.txt").write_text(
        "\n".join(
            f"{ticker}\t{sessions[0]:%Y-%m-%d}\t{sessions[-1]:%Y-%m-%d}" for ticker in tickers
        )
        + "\n",
        encoding="utf-8",
    )
    indexed = frame.set_index(["session", "ticker"])
    full_index = pd.MultiIndex.from_product([sessions, tickers], names=["session", "ticker"])
    aligned = indexed.reindex(full_index)
    for ticker in tickers:
        directory = provider / "features" / ticker.lower()
        directory.mkdir(parents=True)
        ticker_frame = aligned.xs(ticker, level="ticker")
        for column in _BAR_COLUMNS[2:]:
            values = ticker_frame[column].to_numpy(dtype="<f4")
            path = directory / f"{column}.day.bin"
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(descriptor, struct.pack("<f", 0.0))
                os.write(descriptor, values.tobytes())
                os.fsync(descriptor)
            finally:
                os.close(descriptor)


def _mean_daily_rank_ic(prediction: pd.Series, label: pd.DataFrame) -> float:
    target = label.iloc[:, 0].rename("label")
    values = pd.concat([prediction.rename("prediction"), target], axis=1).dropna()
    if values.empty:
        raise ValueError("Qlib prediction contains no comparable observations")
    level = "datetime" if "datetime" in values.index.names else values.index.names[0]
    daily = values.groupby(level=level).apply(
        lambda item: (
            item["prediction"].corr(item["label"], method="spearman") if len(item) >= 3 else np.nan
        ),
        include_groups=False,
    )
    result = float(daily.dropna().mean())
    if not math.isfinite(result):
        raise ValueError("Qlib rank IC is unavailable")
    return result


def _run_models(request: QlibRunRequest, frame: pd.DataFrame) -> QlibRunResult:
    import qlib  # type: ignore[import-not-found]
    from qlib.contrib.data.handler import Alpha158  # type: ignore[import-not-found]
    from qlib.contrib.model.gbdt import LGBModel  # type: ignore[import-not-found]
    from qlib.contrib.model.linear import LinearModel  # type: ignore[import-not-found]
    from qlib.data.dataset import DatasetH  # type: ignore[import-not-found]

    provider = request.root / "qlib-provider"
    if provider.exists():
        raise RuntimeError("Qlib provider artifact already exists")
    _write_provider(frame, provider)
    session_values = tuple(
        item.strftime("%Y-%m-%d") for item in frame["session"].drop_duplicates().sort_values()
    )
    for boundary in (request.train_end, request.validation_end, request.test_end):
        if boundary not in session_values:
            raise ValueError("Qlib split boundary is not an observed session")
    train_end_index = session_values.index(request.train_end)
    validation_end_index = session_values.index(request.validation_end)
    test_end_index = session_values.index(request.test_end)
    if train_end_index < 180 or validation_end_index - train_end_index < 42:
        raise LookupError("insufficient_qlib_history")
    segments = {
        "train": (session_values[0], session_values[train_end_index - 2]),
        "valid": (session_values[train_end_index + 1], session_values[validation_end_index - 2]),
        "test": (session_values[validation_end_index + 1], session_values[test_end_index - 2]),
    }
    home = request.root / "home"
    home.mkdir(exist_ok=True)
    qlib.init(
        provider_uri=str(provider),
        region="us",
        kernels=1,
        logging_level=40,
        exp_manager={
            "class": "MLflowExpManager",
            "module_path": "qlib.workflow.expm",
            "kwargs": {
                "uri": f"sqlite:///{request.root / 'qlib-mlflow.sqlite'}",
                "default_exp_name": f"northstar-{request.checksum[:12]}",
            },
        },
    )
    handler = Alpha158(
        instruments="all",
        start_time=session_values[0],
        end_time=session_values[test_end_index],
        fit_start_time=session_values[0],
        fit_end_time=session_values[train_end_index - 2],
        infer_processors=[
            {
                "class": "RobustZScoreNorm",
                "kwargs": {"fields_group": "feature", "clip_outlier": True},
            },
            {"class": "Fillna", "kwargs": {"fields_group": "feature"}},
        ],
        learn_processors=[
            {"class": "DropnaLabel"},
            {"class": "CSZScoreNorm", "kwargs": {"fields_group": "label"}},
        ],
    )
    dataset = DatasetH(handler=handler, segments=segments)
    label = dataset.prepare("test", col_set="label")
    counts = {name: len(dataset.prepare(name, col_set=["feature", "label"])) for name in segments}
    features = dataset.prepare("train", col_set="feature")
    if features.shape[1] != 158:
        raise RuntimeError("Qlib Alpha158 feature count is invalid")
    linear = LinearModel(estimator="ols", fit_intercept=True, include_valid=True)
    linear.fit(dataset)
    linear_rank_ic = _mean_daily_rank_ic(linear.predict(dataset, segment="test"), label)
    lightgbm_rank_ics: list[float] = []
    for seed in request.seeds:
        model = LGBModel(
            loss="mse",
            early_stopping_rounds=20,
            num_boost_round=200,
            learning_rate=0.05,
            num_leaves=31,
            max_depth=-1,
            subsample=0.8,
            colsample_bytree=0.8,
            seed=seed,
            feature_fraction_seed=seed,
            bagging_seed=seed,
            data_random_seed=seed,
            deterministic=True,
            force_col_wise=True,
            num_threads=1,
            verbosity=-1,
        )
        model.fit(dataset, verbose_eval=False)
        lightgbm_rank_ics.append(_mean_daily_rank_ic(model.predict(dataset, segment="test"), label))
    artifact_checksum = canonical_checksum(
        {
            "protocol": "qlib-alpha158-linear-lightgbm-v1",
            "request_checksum": request.checksum,
            "qlib_version": qlib.__version__,
            "segments": segments,
            "linear_rank_ic": linear_rank_ic,
            "lightgbm_rank_ics": lightgbm_rank_ics,
            "feature_count": 158,
            "rows": counts,
        }
    )
    return QlibRunResult.completed(
        request=request,
        qlib_version=qlib.__version__,
        linear_rank_ic=linear_rank_ic,
        lightgbm_rank_ics=tuple(lightgbm_rank_ics),
        feature_count=158,
        train_rows=counts["train"],
        validation_rows=counts["valid"],
        test_rows=counts["test"],
        artifact_checksum=artifact_checksum,
    )


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    temporary = path.with_name(f".{path.name}.creating")
    data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(descriptor, data)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 2:
        return 2
    request_path = Path(arguments[0])
    result_path = Path(arguments[1])
    try:
        if request_path.parent != result_path.parent:
            return 2
        root = request_path.parent.resolve(strict=True)
        request_payload = json.loads(request_path.read_text(encoding="utf-8"))
        if not isinstance(request_payload, dict):
            return 2
        request, frame = _safe_dataset(root, request_payload)
        try:
            result = _run_models(request, frame)
        except LookupError as error:
            code = str(error)
            if code not in {"insufficient_qlib_history"}:
                return 2
            result = QlibRunResult.incomplete(request, status="unavailable", reason_code=code)
        _atomic_json(result_path, result.to_json())
        return 0
    except _Unavailable as unavailable:
        result = QlibRunResult.incomplete(
            unavailable.request,
            status="unavailable",
            reason_code=unavailable.code,
        )
        _atomic_json(result_path, result.to_json())
        return 0
    except BaseException:
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
