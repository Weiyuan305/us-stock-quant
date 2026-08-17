from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

import numpy as np
import pandas as pd

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ARTIFACTS = {
    "rolling_metrics": ("rolling-metrics.parquet", "parquet"),
    "quintile_returns": ("quintile-returns.parquet", "parquet"),
    "neutralization_residuals": ("neutralization-residuals.parquet", "parquet"),
    "gate_evidence": ("gate-evidence.json", "json"),
    "evaluation_metadata": ("evaluation-metadata.json", "json"),
}
_FORBIDDEN_CONTENT_KEYS = ("raw", "provider", "model", "secret", "token", "api_key")


def _checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def _validate_content(value: object) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if type(key) is not str or not key:
                raise ValueError("forbidden artifact content")
            normalized = key.casefold()
            if any(part in normalized for part in _FORBIDDEN_CONTENT_KEYS):
                raise ValueError("forbidden artifact content")
            _validate_content(item)
        return
    if isinstance(value, (tuple, list)):
        for item in value:
            _validate_content(item)
        return
    if value is None or type(value) in {str, bool, int}:
        return
    if isinstance(value, (float, np.floating, np.integer)):
        if not math.isfinite(float(value)):
            raise ValueError("forbidden artifact content")
        return
    if isinstance(value, (date, datetime)):
        return
    raise ValueError("forbidden artifact content")


class ResearchArtifactStore:
    """Immutable, atomic, content-verified factor evaluation artifacts."""

    def __init__(self, runtime_root: Path) -> None:
        root = runtime_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        if root.is_symlink():
            raise ValueError("artifact root must not be a symlink")
        self.runtime_root = root
        self.evaluations_root = root / "research" / "factor-evaluations"
        self.evaluations_root.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def evaluation_lock(self) -> Iterator[None]:
        """Serialize holdout publication across local worker processes."""

        lock_path = self.evaluations_root / ".publication.lock"
        if lock_path.is_symlink():
            raise ValueError("artifact publication lock must not be a symlink")
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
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
    def _validated_frames(frames: Mapping[str, object]) -> dict[str, object]:
        if not isinstance(frames, Mapping) or set(frames) != set(_ARTIFACTS):
            raise ValueError("artifact members must match the exact allowlist")
        result = dict(frames)
        for name, (_filename, kind) in _ARTIFACTS.items():
            value = result[name]
            if kind == "parquet":
                if not isinstance(value, pd.DataFrame):
                    raise ValueError("Parquet artifact must be a DataFrame")
                for column in value.columns:
                    if type(column) is not str or any(
                        part in column.casefold() for part in _FORBIDDEN_CONTENT_KEYS
                    ):
                        raise ValueError("forbidden artifact content")
                _validate_content(_frame_records(value))
            else:
                _validate_content(value)
        return result

    def write_evaluation(
        self,
        evaluation_id: str,
        frames: Mapping[str, object],
    ) -> dict[str, dict[str, object]]:
        identity = self._identity(evaluation_id)
        values = self._validated_frames(frames)
        destination = self.evaluations_root / identity
        staging = self.evaluations_root / f".{identity}.staging-{uuid4().hex}"
        staging.mkdir(mode=0o700)
        manifest: dict[str, dict[str, object]] = {}
        try:
            for name, (filename, kind) in _ARTIFACTS.items():
                path = staging / filename
                value = values[name]
                if kind == "parquet":
                    assert isinstance(value, pd.DataFrame)
                    value.to_parquet(path, index=False)
                    row_count = len(value)
                else:
                    path.write_bytes(_canonical_json(value))
                    row_count = len(value) if isinstance(value, (tuple, list)) else 1
                manifest[name] = {
                    "relative_path": (
                        PurePosixPath("research") / "factor-evaluations" / identity / filename
                    ).as_posix(),
                    "row_count": row_count,
                    "checksum": _checksum(path),
                }
            (staging / "manifest.json").write_bytes(_canonical_json(manifest))
            if destination.exists():
                stored = self._load_manifest(destination)
                if stored != manifest:
                    raise ValueError("immutable artifact conflict")
                self.read_evaluation(identity)
                return stored
            try:
                os.replace(staging, destination)
            except OSError:
                if not destination.exists() or self._load_manifest(destination) != manifest:
                    raise
            return manifest
        finally:
            if staging.exists():
                shutil.rmtree(staging)

    @staticmethod
    def _load_manifest(root: Path) -> dict[str, dict[str, object]]:
        manifest_path = root / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("artifact integrity validation failed")
        try:
            value = json.loads(manifest_path.read_bytes())
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError("artifact integrity validation failed") from None
        if not isinstance(value, dict) or set(value) != set(_ARTIFACTS):
            raise ValueError("artifact members must match the exact allowlist")
        return value

    def read_evaluation(
        self,
        evaluation_id: str,
        *,
        expected_manifest: Mapping[str, Mapping[str, object]] | None = None,
    ) -> dict[str, object]:
        identity = self._identity(evaluation_id)
        root = self.evaluations_root / identity
        if root.is_symlink() or not root.is_dir():
            raise ValueError("artifact integrity validation failed")
        expected_members = {item[0] for item in _ARTIFACTS.values()} | {"manifest.json"}
        actual_members = {path.name for path in root.iterdir()}
        if actual_members != expected_members:
            raise ValueError("artifact members must match the exact allowlist")
        manifest = self._load_manifest(root)
        if expected_manifest is not None and manifest != {
            key: dict(value) for key, value in expected_manifest.items()
        }:
            raise ValueError("artifact integrity validation failed")
        restored: dict[str, object] = {}
        for name, (filename, kind) in _ARTIFACTS.items():
            path = root / filename
            if path.is_symlink():
                raise ValueError("artifact member must not be a symlink")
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
                or entry["row_count"] < 0
                or _SHA256.fullmatch(str(entry["checksum"])) is None
                or not path.is_file()
                or _checksum(path) != entry["checksum"]
            ):
                raise ValueError("artifact integrity validation failed")
            try:
                value = (
                    pd.read_parquet(path) if kind == "parquet" else json.loads(path.read_bytes())
                )
            except Exception:
                raise ValueError("artifact integrity validation failed") from None
            count = len(value) if kind == "parquet" or isinstance(value, list) else 1
            if count != entry["row_count"]:
                raise ValueError("artifact integrity validation failed")
            _validate_content(_frame_records(value) if isinstance(value, pd.DataFrame) else value)
            restored[name] = value
        return restored


__all__ = ["ResearchArtifactStore"]
