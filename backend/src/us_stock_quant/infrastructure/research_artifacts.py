from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

import numpy as np
import pandas as pd

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_FORBIDDEN_TEXT = re.compile(
    r"(?:raw|provider|model|credential|secret|token|api[\s_-]*key|password|bearer)",
    re.IGNORECASE,
)
_ARTIFACTS = {
    "rolling_metrics": ("rolling-metrics.parquet", "parquet", 4, 1_000_000),
    "quintile_returns": ("quintile-returns.parquet", "parquet", 4, 1_000_000),
    "neutralization_residuals": (
        "neutralization-residuals.parquet",
        "parquet",
        1,
        1_000_000,
    ),
    "gate_evidence": ("gate-evidence.json", "json", 1, 256_000),
    "evaluation_metadata": ("evaluation-metadata.json", "json", 1, 64_000),
}
_PARQUET_COLUMNS = {
    "rolling_metrics": (
        "horizon",
        "pearson_ic",
        "rank_ic",
        "icir",
        "direction_hit_rate",
    ),
    "quintile_returns": ("horizon", "quintile_spread"),
    "neutralization_residuals": ("neutralized_rank_ic", "turnover"),
}
_PARQUET_DTYPES = {
    "rolling_metrics": ("int64", "float64", "float64", "float64", "float64"),
    "quintile_returns": ("int64", "float64"),
    "neutralization_residuals": ("float64", "float64"),
}
_ABLATION_KEYS = {
    "baseline_gross_sharpe",
    "baseline_net_sharpe",
    "baseline_turnover",
    "baseline_cost",
    "combined_gross_sharpe",
    "combined_net_sharpe",
    "combined_turnover",
    "combined_cost",
}
_METADATA_KEYS = {
    "schema_version",
    "mode",
    "evaluation_id",
    "factor_version_id",
    "context_snapshot_id",
    "data_manifest_checksum",
    "judge_policy_version",
    "verdict",
    "created_at",
}
_GATE_KEYS = {"code", "state", "actual", "threshold", "hard", "reason"}
_TOTAL_BYTES = 3_500_000
_MAX_JSON_DEPTH = 8
_MAX_JSON_STRING = 4096


def _lexical_absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _existing_ancestors(path: Path) -> Iterator[tuple[Path, os.stat_result]]:
    absolute = _lexical_absolute(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            yield current, os.lstat(current)
        except FileNotFoundError:
            return


def _reject_symlink_ancestors(path: Path) -> None:
    for current, metadata in _existing_ancestors(path):
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError(f"symlink ancestor is forbidden: {current.name}")


def _secure_mkdirs(path: Path, *, mode: int = 0o700) -> Path:
    absolute = _lexical_absolute(path)
    _reject_symlink_ancestors(absolute)
    missing: list[Path] = []
    current = absolute
    while True:
        try:
            metadata = os.lstat(current)
        except FileNotFoundError:
            missing.append(current)
            parent = current.parent
            if parent == current:
                raise ValueError("artifact directory root is unavailable") from None
            current = parent
            continue
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("artifact directory contains a symlink or non-directory")
        break
    for directory in reversed(missing):
        os.mkdir(directory, mode)
        metadata = os.lstat(directory)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("artifact directory creation was unsafe")
    return absolute


def _require_directory(path: Path) -> os.stat_result:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError("artifact integrity validation failed") from None
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("artifact directory must not be a symlink")
    return metadata


def _require_regular_single_link(path: Path) -> os.stat_result:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError("artifact integrity validation failed") from None
    if stat.S_ISLNK(metadata.st_mode):
        raise ValueError("artifact member must not be a symlink")
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise ValueError("artifact member must be a regular single-link file")
    return metadata


def _read_bytes(path: Path, maximum: int) -> bytes:
    metadata = _require_regular_single_link(path)
    if metadata.st_size > maximum:
        raise ValueError("artifact size limit exceeded")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        value = b""
        while len(value) <= maximum:
            block = os.read(descriptor, min(1024 * 1024, maximum + 1 - len(value)))
            if not block:
                break
            value += block
    finally:
        os.close(descriptor)
    if len(value) > maximum:
        raise ValueError("artifact size limit exceeded")
    return value


def _checksum(path: Path, maximum: int) -> str:
    return hashlib.sha256(_read_bytes(path, maximum)).hexdigest()


def _fsync_directory(path: Path) -> None:
    _require_directory(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_file(path: Path, writer) -> int:  # type: ignore[no-untyped-def]
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as target:
            writer(target)
            target.flush()
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return _require_regular_single_link(path).st_size


def _json_default(value: object) -> object:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError("artifact JSON contains an unsupported value")


def _canonical_json(value: object) -> bytes:
    return (
        json.dumps(
            value,
            allow_nan=False,
            default=_json_default,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    ).encode()


def _frame_records(frame: pd.DataFrame) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for record in frame.to_dict(orient="records"):
        records.append(
            {
                key: (
                    None
                    if value is None
                    or (
                        not isinstance(value, (tuple, list, dict, str, date, datetime))
                        and bool(pd.isna(value))
                    )
                    else value
                )
                for key, value in record.items()
            }
        )
    return records


def _validate_content(value: object, *, depth: int = 0) -> None:
    if depth > _MAX_JSON_DEPTH:
        raise ValueError("artifact schema depth exceeded")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if type(key) is not str or not key or len(key) > 128:
                raise ValueError("artifact size limit exceeded")
            if _FORBIDDEN_TEXT.search(key):
                raise ValueError("forbidden artifact content")
            _validate_content(item, depth=depth + 1)
        return
    if isinstance(value, (tuple, list)):
        for item in value:
            _validate_content(item, depth=depth + 1)
        return
    if value is None or type(value) in {bool, int}:
        return
    if type(value) is str:
        if len(value) > _MAX_JSON_STRING:
            raise ValueError("artifact size limit exceeded")
        if _FORBIDDEN_TEXT.search(value):
            raise ValueError("forbidden artifact content")
        return
    if isinstance(value, (float, np.floating, np.integer)):
        if not math.isfinite(float(value)):
            raise ValueError("forbidden artifact content")
        return
    if isinstance(value, (date, datetime)):
        return
    raise ValueError("forbidden artifact content")


def _optional_number(value: object) -> bool:
    return value is None or (
        type(value) in {int, float} and not isinstance(value, bool) and math.isfinite(float(value))
    )


def _validate_json_schema(name: str, value: object) -> None:
    if name == "gate_evidence":
        if not isinstance(value, Mapping) or set(value) != {"gates", "ablation"}:
            raise ValueError("artifact schema is invalid")
        gates = value["gates"]
        ablation = value["ablation"]
        if not isinstance(gates, list) or len(gates) > 64:
            raise ValueError("artifact size limit exceeded")
        for gate in gates:
            if not isinstance(gate, Mapping) or set(gate) != _GATE_KEYS:
                raise ValueError("artifact schema is invalid")
            if (
                type(gate["code"]) is not str
                or not gate["code"]
                or len(gate["code"]) > 128
                or gate["state"] not in {"passed", "failed", "warning", "not_applicable"}
                or not _optional_number(gate["actual"])
                or not _optional_number(gate["threshold"])
                or type(gate["hard"]) is not bool
                or type(gate["reason"]) is not str
                or len(gate["reason"]) > 500
            ):
                raise ValueError("artifact size limit exceeded")
        if (
            not isinstance(ablation, Mapping)
            or set(ablation) != _ABLATION_KEYS
            or not all(_optional_number(item) for item in ablation.values())
        ):
            raise ValueError("artifact schema is invalid")
        return
    if name == "evaluation_metadata":
        if not isinstance(value, Mapping) or set(value) != _METADATA_KEYS:
            raise ValueError("artifact schema is invalid")
        if (
            value["schema_version"] != 1
            or value["mode"] != "live"
            or _SHA256.fullmatch(str(value["evaluation_id"])) is None
            or _SHA256.fullmatch(str(value["factor_version_id"])) is None
            or type(value["context_snapshot_id"]) is not str
            or not value["context_snapshot_id"]
            or len(value["context_snapshot_id"]) > 64
            or _SHA256.fullmatch(str(value["data_manifest_checksum"])) is None
            or value["judge_policy_version"] != "factor-promotion-v1"
            or value["verdict"] not in {"blocked", "failed", "limited", "qualified"}
            or type(value["created_at"]) is not str
            or len(value["created_at"]) > 64
        ):
            raise ValueError("artifact schema is invalid")
        try:
            datetime.fromisoformat(value["created_at"])
        except ValueError:
            raise ValueError("artifact schema is invalid") from None
        return
    raise ValueError("artifact schema is invalid")


def _validate_frame_schema(name: str, frame: pd.DataFrame) -> None:
    columns = _PARQUET_COLUMNS[name]
    if tuple(frame.columns) != columns:
        raise ValueError("artifact schema is invalid")
    if tuple(str(frame[column].dtype) for column in columns) != _PARQUET_DTYPES[name]:
        raise ValueError("artifact schema is invalid")
    if len(frame) > _ARTIFACTS[name][2]:
        raise ValueError("artifact size limit exceeded")
    _validate_content(_frame_records(frame))


def _secure_cleanup(root: Path) -> None:
    try:
        metadata = os.lstat(root)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        os.unlink(root)
        return
    with os.scandir(root) as entries:
        children = [Path(entry.path) for entry in entries]
    for child in children:
        child_metadata = os.lstat(child)
        if stat.S_ISDIR(child_metadata.st_mode) and not stat.S_ISLNK(child_metadata.st_mode):
            _secure_cleanup(child)
        else:
            os.unlink(child)
    os.rmdir(root)


class ResearchArtifactStore:
    """Immutable, bounded and durably published factor-evaluation artifacts."""

    def __init__(self, runtime_root: Path) -> None:
        self.runtime_root = _secure_mkdirs(runtime_root)
        self.evaluations_root = _secure_mkdirs(
            self.runtime_root / "research" / "factor-evaluations"
        )

    @contextmanager
    def evaluation_lock(self) -> Iterator[None]:
        _reject_symlink_ancestors(self.evaluations_root)
        _require_directory(self.evaluations_root)
        lock_path = self.evaluations_root / ".publication.lock"
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("artifact publication lock must be a regular single-link file")
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    @staticmethod
    def _identity(evaluation_id: str) -> str:
        if type(evaluation_id) is not str or _SHA256.fullmatch(evaluation_id) is None:
            raise ValueError("evaluation id must be a canonical SHA-256 value")
        return evaluation_id

    @staticmethod
    def _validated_frames(frames: Mapping[str, object], evaluation_id: str) -> dict[str, object]:
        if not isinstance(frames, Mapping) or set(frames) != set(_ARTIFACTS):
            raise ValueError("artifact members must match the exact allowlist")
        result = dict(frames)
        for name, (_filename, kind, _rows, _bytes) in _ARTIFACTS.items():
            value = result[name]
            if kind == "parquet":
                if not isinstance(value, pd.DataFrame):
                    raise ValueError("Parquet artifact must be a DataFrame")
                _validate_frame_schema(name, value)
            else:
                _validate_content(value)
                _validate_json_schema(name, value)
                if len(_canonical_json(value)) > _ARTIFACTS[name][3]:
                    raise ValueError("artifact size limit exceeded")
        metadata = result["evaluation_metadata"]
        assert isinstance(metadata, Mapping)
        if metadata["evaluation_id"] != evaluation_id:
            raise ValueError("artifact metadata identity does not match storage identity")
        return result

    def write_evaluation(
        self,
        evaluation_id: str,
        frames: Mapping[str, object],
    ) -> dict[str, dict[str, object]]:
        identity = self._identity(evaluation_id)
        values = self._validated_frames(frames, identity)
        _reject_symlink_ancestors(self.evaluations_root)
        _require_directory(self.evaluations_root)
        destination = self.evaluations_root / identity
        staging = self.evaluations_root / f".{identity}.staging-{uuid4().hex}"
        os.mkdir(staging, 0o700)
        manifest: dict[str, dict[str, object]] = {}
        total_bytes = 0
        try:
            for name, (filename, kind, _max_rows, max_bytes) in _ARTIFACTS.items():
                path = staging / filename
                value = values[name]
                if kind == "parquet":
                    assert isinstance(value, pd.DataFrame)
                    size = _write_file(
                        path,
                        lambda target, frame=value: frame.to_parquet(target, index=False),
                    )
                    row_count = len(value)
                else:
                    payload = _canonical_json(value)
                    size = _write_file(
                        path,
                        lambda target, content=payload: target.write(content),
                    )
                    row_count = len(value) if isinstance(value, (tuple, list)) else 1
                if size > max_bytes:
                    raise ValueError("artifact size limit exceeded")
                total_bytes += size
                manifest[name] = {
                    "relative_path": (
                        PurePosixPath("research") / "factor-evaluations" / identity / filename
                    ).as_posix(),
                    "row_count": row_count,
                    "checksum": _checksum(path, max_bytes),
                }
            manifest_payload = _canonical_json(manifest)
            total_bytes += _write_file(
                staging / "manifest.json", lambda target: target.write(manifest_payload)
            )
            if total_bytes > _TOTAL_BYTES:
                raise ValueError("artifact size limit exceeded")
            _fsync_directory(staging)
            if destination.exists() or destination.is_symlink():
                stored = self._load_manifest(destination)
                if stored != manifest:
                    raise ValueError("immutable artifact conflict")
                _fsync_directory(self.evaluations_root)
                self.read_evaluation(
                    identity,
                    expected_metadata=values["evaluation_metadata"],  # type: ignore[arg-type]
                )
                return stored
            try:
                os.replace(staging, destination)
            except OSError:
                if not destination.exists() or self._load_manifest(destination) != manifest:
                    raise
            _fsync_directory(self.evaluations_root)
            self.read_evaluation(
                identity,
                expected_manifest=manifest,
                expected_metadata=values["evaluation_metadata"],  # type: ignore[arg-type]
            )
            return manifest
        finally:
            _secure_cleanup(staging)

    @staticmethod
    def _load_manifest(root: Path) -> dict[str, dict[str, object]]:
        _require_directory(root)
        raw = _read_bytes(root / "manifest.json", 256_000)
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("artifact integrity validation failed") from None
        if raw != _canonical_json(value):
            raise ValueError("artifact integrity validation failed")
        if not isinstance(value, dict) or set(value) != set(_ARTIFACTS):
            raise ValueError("artifact members must match the exact allowlist")
        return value

    def read_evaluation(
        self,
        evaluation_id: str,
        *,
        expected_manifest: Mapping[str, Mapping[str, object]] | None = None,
        expected_metadata: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        identity = self._identity(evaluation_id)
        _reject_symlink_ancestors(self.evaluations_root)
        _require_directory(self.evaluations_root)
        root = self.evaluations_root / identity
        _require_directory(root)
        expected_members = {item[0] for item in _ARTIFACTS.values()} | {"manifest.json"}
        try:
            actual_members = {entry.name for entry in os.scandir(root)}
        except OSError:
            raise ValueError("artifact integrity validation failed") from None
        if actual_members != expected_members:
            raise ValueError("artifact members must match the exact allowlist")
        manifest = self._load_manifest(root)
        if expected_manifest is not None and manifest != {
            key: dict(value) for key, value in expected_manifest.items()
        }:
            raise ValueError("artifact integrity validation failed")
        restored: dict[str, object] = {}
        total_bytes = _require_regular_single_link(root / "manifest.json").st_size
        for name, (filename, kind, max_rows, max_bytes) in _ARTIFACTS.items():
            path = root / filename
            metadata = _require_regular_single_link(path)
            if metadata.st_size > max_bytes:
                raise ValueError("artifact size limit exceeded")
            total_bytes += metadata.st_size
            entry = manifest[name]
            if not isinstance(entry, dict) or set(entry) != {
                "relative_path",
                "row_count",
                "checksum",
            }:
                raise ValueError("artifact integrity validation failed")
            expected_relative = (
                PurePosixPath("research") / "factor-evaluations" / identity / filename
            ).as_posix()
            if (
                entry["relative_path"] != expected_relative
                or type(entry["row_count"]) is not int
                or not 0 <= entry["row_count"] <= max_rows
                or _SHA256.fullmatch(str(entry["checksum"])) is None
                or _checksum(path, max_bytes) != entry["checksum"]
            ):
                raise ValueError("artifact integrity validation failed")
            try:
                if kind == "parquet":
                    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                    try:
                        with os.fdopen(descriptor, "rb", closefd=False) as source:
                            value = pd.read_parquet(source)
                    finally:
                        os.close(descriptor)
                    assert isinstance(value, pd.DataFrame)
                    _validate_frame_schema(name, value)
                else:
                    raw = _read_bytes(path, max_bytes)
                    value = json.loads(raw)
                    if raw != _canonical_json(value):
                        raise ValueError
                    _validate_json_schema(name, value)
                    _validate_content(value)
            except Exception:
                raise ValueError("artifact integrity validation failed") from None
            count = len(value) if kind == "parquet" or isinstance(value, list) else 1
            if count != entry["row_count"]:
                raise ValueError("artifact integrity validation failed")
            restored[name] = value
        if total_bytes > _TOTAL_BYTES:
            raise ValueError("artifact size limit exceeded")
        if expected_metadata is not None:
            _validate_content(expected_metadata)
            _validate_json_schema("evaluation_metadata", expected_metadata)
            if restored["evaluation_metadata"] != dict(expected_metadata):
                raise ValueError("artifact metadata authority does not match evaluation")
        return restored

    def read_verified(
        self,
        evaluation_id: str,
        *,
        expected_manifest: Mapping[str, Mapping[str, object]] | None = None,
        expected_metadata: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Return checksum-verified artifacts in a JSON-compatible read model."""
        restored = self.read_evaluation(
            evaluation_id,
            expected_manifest=expected_manifest,
            expected_metadata=expected_metadata,
        )
        result: dict[str, object] = {}
        for name, value in restored.items():
            if isinstance(value, pd.DataFrame):
                result[name] = [
                    {
                        key: (
                            None
                            if item is None
                            or (
                                not isinstance(item, (tuple, list, dict, str, date, datetime))
                                and bool(pd.isna(item))
                            )
                            else item.item()
                            if isinstance(item, np.generic)
                            else item.isoformat()
                            if isinstance(item, (date, datetime, pd.Timestamp))
                            else item
                        )
                        for key, item in row.items()
                    }
                    for row in value.to_dict(orient="records")
                ]
            else:
                result[name] = value
        _validate_content(result)
        return result

    def discard_evaluation(self, evaluation_id: str) -> None:
        """Remove an unreferenced publication abandoned at a cancelled DB boundary."""
        identity = self._identity(evaluation_id)
        _reject_symlink_ancestors(self.evaluations_root)
        _require_directory(self.evaluations_root)
        destination = self.evaluations_root / identity
        if destination.exists() or destination.is_symlink():
            _secure_cleanup(destination)
            _fsync_directory(self.evaluations_root)


__all__ = ["ResearchArtifactStore", "_reject_symlink_ancestors"]
