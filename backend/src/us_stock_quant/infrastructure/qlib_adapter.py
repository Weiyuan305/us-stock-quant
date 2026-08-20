from __future__ import annotations

import importlib.util
import json
import math
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, Literal

from us_stock_quant.domain.signals import canonical_checksum

_HEX = frozenset("0123456789abcdef")
_FEATURE_FAMILY = "qlib-alpha158-v1"
_SAFE_REASONS = frozenset(
    {
        "qlib_not_installed",
        "qlib_worker_failed",
        "qlib_worker_timeout",
        "qlib_result_invalid",
        "authoritative_vwap_unavailable",
        "corporate_action_evidence_unavailable",
        "insufficient_qlib_history",
    }
)


def _checksum(value: object, field: str) -> str:
    if type(value) is not str or len(value) != 64 or set(value) - _HEX:
        raise ValueError(f"{field} must be a SHA-256 checksum")
    return value


def _safe_id(value: object, field: str) -> str:
    if type(value) is not str or not value or value != value.strip() or len(value) > 64:
        raise ValueError(f"{field} is invalid")
    return value


def _finite(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be finite")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    return result


def _owned_regular_file(root: Path, path: Path) -> tuple[Path, Path]:
    if root.is_symlink():
        raise ValueError("Qlib owned root cannot be a symlink")
    canonical_root = root.resolve(strict=True)
    if not canonical_root.is_dir():
        raise ValueError("Qlib owned root must be a directory")
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError("Qlib dataset must be a regular file") from None
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_nlink != 1
    ):
        raise ValueError("Qlib dataset must be a regular file")
    canonical_path = path.resolve(strict=True)
    try:
        canonical_path.relative_to(canonical_root)
    except ValueError:
        raise ValueError("Qlib dataset must remain inside the owned root") from None
    if metadata.st_size < 4 or metadata.st_size > 2 * 1024 * 1024 * 1024:
        raise ValueError("Qlib dataset size is invalid")
    return canonical_root, canonical_path


@dataclass(frozen=True, slots=True)
class QlibRunRequest:
    root: Path
    dataset_path: Path
    context_snapshot_id: str
    dataset_checksum: str
    feature_family: Literal["qlib-alpha158-v1"]
    train_end: str
    validation_end: str
    test_end: str
    seeds: tuple[int, ...]
    checksum: str = ""

    def __post_init__(self) -> None:
        root, dataset = _owned_regular_file(Path(self.root), Path(self.dataset_path))
        object.__setattr__(self, "root", root)
        object.__setattr__(self, "dataset_path", dataset)
        _safe_id(self.context_snapshot_id, "Qlib context snapshot id")
        _checksum(self.dataset_checksum, "Qlib dataset checksum")
        if self.feature_family != _FEATURE_FAMILY:
            raise ValueError("Qlib feature family is invalid")
        dates = (self.train_end, self.validation_end, self.test_end)
        if any(type(item) is not str or len(item) != 10 for item in dates) or not (
            dates[0] < dates[1] < dates[2]
        ):
            raise ValueError("Qlib split dates are invalid")
        if (
            not isinstance(self.seeds, tuple)
            or len(self.seeds) != 20
            or any(type(seed) is not int or seed < 0 or seed > 2**31 - 1 for seed in self.seeds)
            or len(set(self.seeds)) != 20
        ):
            raise ValueError("Qlib validation requires twenty unique deterministic seeds")
        expected = canonical_checksum(self.identity_json())
        if self.checksum and self.checksum != expected:
            raise ValueError("Qlib request checksum is invalid")
        object.__setattr__(self, "checksum", expected)

    def identity_json(self) -> dict[str, object]:
        return {
            "context_snapshot_id": self.context_snapshot_id,
            "dataset_checksum": self.dataset_checksum,
            "feature_family": self.feature_family,
            "train_end": self.train_end,
            "validation_end": self.validation_end,
            "test_end": self.test_end,
            "seeds": list(self.seeds),
        }

    def to_json(self) -> dict[str, object]:
        return {
            **self.identity_json(),
            "dataset_path": self.dataset_path.relative_to(self.root).as_posix(),
            "checksum": self.checksum,
        }

    def to_constructor(self) -> dict[str, object]:
        return {
            "root": self.root,
            "dataset_path": self.dataset_path,
            "context_snapshot_id": self.context_snapshot_id,
            "dataset_checksum": self.dataset_checksum,
            "feature_family": self.feature_family,
            "train_end": self.train_end,
            "validation_end": self.validation_end,
            "test_end": self.test_end,
            "seeds": self.seeds,
        }


@dataclass(frozen=True, slots=True)
class QlibRunResult:
    status: Literal["completed", "unavailable", "failed"]
    request_checksum: str
    reason_code: str | None
    qlib_version: str | None
    feature_count: int
    train_rows: int
    validation_rows: int
    test_rows: int
    seed_count: int
    linear_rank_ic: float | None
    lightgbm_rank_ics: tuple[float, ...]
    median_lightgbm_rank_ic: float | None
    incremental_rank_ic: float | None
    artifact_checksum: str | None
    checksum: str = ""

    def __post_init__(self) -> None:
        _checksum(self.request_checksum, "Qlib request checksum")
        for field in ("feature_count", "train_rows", "validation_rows", "test_rows", "seed_count"):
            value = getattr(self, field)
            if type(value) is not int or value < 0:
                raise ValueError(f"Qlib {field} is invalid")
        if self.status == "completed":
            if self.reason_code is not None:
                raise ValueError("completed Qlib result cannot contain a reason")
            if (
                type(self.qlib_version) is not str
                or not self.qlib_version
                or self.feature_count != 158
                or min(self.train_rows, self.validation_rows, self.test_rows) < 1
                or self.seed_count != 20
                or len(self.lightgbm_rank_ics) != 20
                or self.linear_rank_ic is None
                or self.median_lightgbm_rank_ic is None
                or self.incremental_rank_ic is None
                or self.artifact_checksum is None
            ):
                raise ValueError("completed Qlib result is incomplete")
            linear = _finite(self.linear_rank_ic, "Qlib linear rank IC")
            values = tuple(
                _finite(item, "Qlib LightGBM rank IC") for item in self.lightgbm_rank_ics
            )
            expected_median = float(median(values))
            if not math.isclose(self.median_lightgbm_rank_ic, expected_median, abs_tol=1e-15):
                raise ValueError("Qlib median rank IC is not canonical")
            if not math.isclose(self.incremental_rank_ic, expected_median - linear, abs_tol=1e-15):
                raise ValueError("Qlib incremental rank IC is not canonical")
            _checksum(self.artifact_checksum, "Qlib artifact checksum")
        else:
            if (
                self.status not in {"unavailable", "failed"}
                or self.reason_code not in _SAFE_REASONS
            ):
                raise ValueError("Qlib result reason is invalid")
            if (
                any(
                    value is not None
                    for value in (
                        self.qlib_version,
                        self.linear_rank_ic,
                        self.median_lightgbm_rank_ic,
                        self.incremental_rank_ic,
                        self.artifact_checksum,
                    )
                )
                or self.lightgbm_rank_ics
            ):
                raise ValueError("incomplete Qlib result contains model evidence")
        expected = canonical_checksum(self.identity_json())
        if self.checksum and self.checksum != expected:
            raise ValueError("Qlib result checksum is invalid")
        object.__setattr__(self, "checksum", expected)

    @classmethod
    def completed(
        cls,
        *,
        request: QlibRunRequest,
        qlib_version: str,
        linear_rank_ic: float,
        lightgbm_rank_ics: tuple[float, ...],
        feature_count: int,
        train_rows: int,
        validation_rows: int,
        test_rows: int,
        artifact_checksum: str,
    ) -> QlibRunResult:
        values = tuple(_finite(item, "Qlib LightGBM rank IC") for item in lightgbm_rank_ics)
        middle = float(median(values))
        return cls(
            status="completed",
            request_checksum=request.checksum,
            reason_code=None,
            qlib_version=qlib_version,
            feature_count=feature_count,
            train_rows=train_rows,
            validation_rows=validation_rows,
            test_rows=test_rows,
            seed_count=len(values),
            linear_rank_ic=linear_rank_ic,
            lightgbm_rank_ics=values,
            median_lightgbm_rank_ic=middle,
            incremental_rank_ic=middle - linear_rank_ic,
            artifact_checksum=artifact_checksum,
        )

    @classmethod
    def incomplete(
        cls,
        request: QlibRunRequest,
        *,
        status: Literal["unavailable", "failed"],
        reason_code: str,
    ) -> QlibRunResult:
        return cls(
            status=status,
            request_checksum=request.checksum,
            reason_code=reason_code,
            qlib_version=None,
            feature_count=0,
            train_rows=0,
            validation_rows=0,
            test_rows=0,
            seed_count=0,
            linear_rank_ic=None,
            lightgbm_rank_ics=(),
            median_lightgbm_rank_ic=None,
            incremental_rank_ic=None,
            artifact_checksum=None,
        )

    def identity_json(self) -> dict[str, object]:
        return {
            "status": self.status,
            "request_checksum": self.request_checksum,
            "reason_code": self.reason_code,
            "qlib_version": self.qlib_version,
            "feature_count": self.feature_count,
            "train_rows": self.train_rows,
            "validation_rows": self.validation_rows,
            "test_rows": self.test_rows,
            "seed_count": self.seed_count,
            "linear_rank_ic": self.linear_rank_ic,
            "lightgbm_rank_ics": list(self.lightgbm_rank_ics),
            "median_lightgbm_rank_ic": self.median_lightgbm_rank_ic,
            "incremental_rank_ic": self.incremental_rank_ic,
            "artifact_checksum": self.artifact_checksum,
        }

    def to_json(self) -> dict[str, object]:
        return {**self.identity_json(), "checksum": self.checksum}

    @classmethod
    def from_json(cls, value: Mapping[str, object]) -> QlibRunResult:
        expected = {
            "status",
            "request_checksum",
            "reason_code",
            "qlib_version",
            "feature_count",
            "train_rows",
            "validation_rows",
            "test_rows",
            "seed_count",
            "linear_rank_ic",
            "lightgbm_rank_ics",
            "median_lightgbm_rank_ic",
            "incremental_rank_ic",
            "artifact_checksum",
            "checksum",
        }
        if not isinstance(value, Mapping) or set(value) != expected:
            raise ValueError("Qlib result shape is invalid")
        values = value["lightgbm_rank_ics"]
        if not isinstance(values, list):
            raise ValueError("Qlib result seed evidence is invalid")
        return cls(
            status=value["status"],  # type: ignore[arg-type]
            request_checksum=value["request_checksum"],  # type: ignore[arg-type]
            reason_code=value["reason_code"],  # type: ignore[arg-type]
            qlib_version=value["qlib_version"],  # type: ignore[arg-type]
            feature_count=value["feature_count"],  # type: ignore[arg-type]
            train_rows=value["train_rows"],  # type: ignore[arg-type]
            validation_rows=value["validation_rows"],  # type: ignore[arg-type]
            test_rows=value["test_rows"],  # type: ignore[arg-type]
            seed_count=value["seed_count"],  # type: ignore[arg-type]
            linear_rank_ic=value["linear_rank_ic"],  # type: ignore[arg-type]
            lightgbm_rank_ics=tuple(values),  # type: ignore[arg-type]
            median_lightgbm_rank_ic=value["median_lightgbm_rank_ic"],  # type: ignore[arg-type]
            incremental_rank_ic=value["incremental_rank_ic"],  # type: ignore[arg-type]
            artifact_checksum=value["artifact_checksum"],  # type: ignore[arg-type]
            checksum=value["checksum"],  # type: ignore[arg-type]
        )


class QlibAdapter:
    def __init__(
        self,
        *,
        module_finder: Callable[[str], object | None] = importlib.util.find_spec,
        python_executable: str = sys.executable,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self._module_finder = module_finder
        self._python = python_executable
        self._runner = runner

    def available(self) -> bool:
        return self._module_finder("qlib") is not None

    def status(self) -> dict[str, Any]:
        installed = self.available()
        return {
            "installed": installed,
            "required_for_capital_reference": True,
            "message": (
                "Qlib validation is available." if installed else "Qlib validation is unavailable."
            ),
        }

    def run(self, request: QlibRunRequest) -> QlibRunResult:
        if not isinstance(request, QlibRunRequest):
            raise TypeError("Qlib run request is invalid")
        if not self.available():
            return QlibRunResult.incomplete(
                request, status="unavailable", reason_code="qlib_not_installed"
            )
        request_path = request.root / "qlib-request.json"
        result_path = request.root / "qlib-result.json"
        if request_path.exists() or result_path.exists():
            raise RuntimeError("Qlib worker boundary already exists")
        self._write_exclusive(request_path, request.to_json())
        try:
            try:
                completed = self._runner(
                    [
                        self._python,
                        "-m",
                        "us_stock_quant.infrastructure.qlib_worker",
                        str(request_path),
                        str(result_path),
                    ],
                    cwd=request.root,
                    timeout=1800,
                    capture_output=True,
                    text=True,
                    check=False,
                    env={
                        "HOME": str(request.root / "home"),
                        "PYTHONHASHSEED": "0",
                        "OMP_NUM_THREADS": "1",
                        "OPENBLAS_NUM_THREADS": "1",
                        "MKL_NUM_THREADS": "1",
                    },
                )
            except subprocess.TimeoutExpired:
                return QlibRunResult.incomplete(
                    request, status="failed", reason_code="qlib_worker_timeout"
                )
            if completed.returncode != 0:
                return QlibRunResult.incomplete(
                    request, status="failed", reason_code="qlib_worker_failed"
                )
            try:
                metadata = os.lstat(result_path)
                if (
                    stat.S_ISLNK(metadata.st_mode)
                    or not stat.S_ISREG(metadata.st_mode)
                    or metadata.st_nlink != 1
                    or metadata.st_size > 1024 * 1024
                ):
                    raise ValueError("invalid result file")
                payload = json.loads(result_path.read_text(encoding="utf-8"))
                result = QlibRunResult.from_json(payload)
                if result.request_checksum != request.checksum:
                    raise ValueError("result is not request-bound")
                return result
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                return QlibRunResult.incomplete(
                    request, status="failed", reason_code="qlib_result_invalid"
                )
        finally:
            for path in (request_path, result_path):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass

    @staticmethod
    def _write_exclusive(path: Path, payload: Mapping[str, object]) -> None:
        data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(descriptor, data)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


__all__ = ["QlibAdapter", "QlibRunRequest", "QlibRunResult"]
