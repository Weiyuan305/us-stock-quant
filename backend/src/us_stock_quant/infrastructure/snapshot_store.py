from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.signals import canonical_checksum


class SnapshotValidationError(ValueError):
    pass


_LIVE_REFRESH_THREAD_LOCKS: dict[Path, threading.Lock] = {}
_LIVE_REFRESH_THREAD_LOCKS_GUARD = threading.Lock()
_MANIFEST_KEYS = frozenset({"snapshot_id", "mode", "created_at", "metadata", "files", "checksum"})
_FILE_KEYS = frozenset({"path", "rows", "sha256", "schema"})


def _live_refresh_thread_lock(path: Path) -> threading.Lock:
    resolved = path.resolve()
    with _LIVE_REFRESH_THREAD_LOCKS_GUARD:
        return _LIVE_REFRESH_THREAD_LOCKS.setdefault(resolved, threading.Lock())


@dataclass(frozen=True, slots=True)
class StagedSnapshot:
    path: Path
    manifest: dict[str, Any]


def _file_checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _frame_schema(frame: pd.DataFrame) -> dict[str, str]:
    return {str(column): str(dtype) for column, dtype in frame.dtypes.items()}


def _json_with_unique_keys(path: Path) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise SnapshotValidationError("duplicate snapshot manifest keys")
            result[key] = value
        return result

    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, json.JSONDecodeError) as error:
        raise SnapshotValidationError("snapshot manifest is unreadable") from error
    if not isinstance(value, dict):
        raise SnapshotValidationError("snapshot manifest must be an object")
    return value


class SnapshotStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def stage(
        self,
        snapshot_id: str,
        mode: DataMode,
        frames: dict[str, pd.DataFrame],
        metadata: dict[str, Any],
    ) -> StagedSnapshot:
        if not frames or any(frame.empty for frame in frames.values()):
            raise SnapshotValidationError("every snapshot frame must be nonempty")
        mode_root = self.root / mode.value
        mode_root.mkdir(parents=True, exist_ok=True)
        staging = mode_root / f".staging-{snapshot_id}-{uuid.uuid4().hex}"
        staging.mkdir()
        try:
            files: dict[str, dict[str, Any]] = {}
            for name, frame in sorted(frames.items()):
                path = staging / f"{name}.parquet"
                frame.to_parquet(path, index=False)
                files[name] = {
                    "path": f"{name}.parquet",
                    "rows": len(frame),
                    "sha256": _file_checksum(path),
                    "schema": _frame_schema(frame),
                }
            serializable_metadata = json.loads(
                json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str)
            )
            base_manifest = {
                "snapshot_id": snapshot_id,
                "mode": mode.value,
                "created_at": datetime.now(UTC).isoformat(),
                "metadata": serializable_metadata,
                "files": files,
            }
            manifest = {**base_manifest, "checksum": canonical_checksum(base_manifest)}
            (staging / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2, default=str),
                encoding="utf-8",
            )
            return StagedSnapshot(staging, manifest)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def promote(self, staged: StagedSnapshot) -> dict[str, Any]:
        mode = DataMode(staged.manifest["mode"])
        self._validate_manifest_identity(
            staged.manifest,
            expected_mode=mode,
            expected_snapshot_id=str(staged.manifest["snapshot_id"]),
        )
        mode_root = self.root / mode.value
        final = mode_root / str(staged.manifest["snapshot_id"])
        if final.exists():
            existing = self.manifest_for(mode, final.name)
            identity_keys = ("snapshot_id", "mode", "metadata", "files")
            existing_identity = {key: existing[key] for key in identity_keys}
            staged_identity = {key: staged.manifest[key] for key in identity_keys}
            if existing_identity != staged_identity:
                shutil.rmtree(staged.path, ignore_errors=True)
                raise SnapshotValidationError(
                    f"snapshot {final.name} already exists with conflicts"
                )
            shutil.rmtree(staged.path)
            self.activate(existing)
            return existing
        os.replace(staged.path, final)
        self.activate(staged.manifest)
        return staged.manifest

    @contextmanager
    def live_refresh_lock(self):  # type: ignore[no-untyped-def]
        lock_path = self.root / ".live-refresh.lock"
        with _live_refresh_thread_lock(lock_path):
            with lock_path.open("a+b") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def activate(self, manifest: dict[str, Any] | None, *, mode: DataMode | None = None) -> None:
        resolved_mode = DataMode(manifest["mode"]) if manifest is not None else mode
        if resolved_mode is None:
            raise ValueError("mode is required when clearing an active snapshot")
        mode_root = self.root / resolved_mode.value
        mode_root.mkdir(parents=True, exist_ok=True)
        pointer = mode_root / "active.json"
        if manifest is None:
            pointer.unlink(missing_ok=True)
            return
        temporary = mode_root / f".active-{uuid.uuid4().hex}.json"
        temporary.write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2, default=str),
            encoding="utf-8",
        )
        os.replace(temporary, pointer)

    def manifest_for(self, mode: DataMode, snapshot_id: str) -> dict[str, Any]:
        path = self.root / mode.value / snapshot_id / "manifest.json"
        if not path.exists():
            raise SnapshotValidationError(f"snapshot {snapshot_id} is missing its manifest")
        manifest = _json_with_unique_keys(path)
        self._validate_manifest_identity(
            manifest,
            expected_mode=mode,
            expected_snapshot_id=snapshot_id,
        )
        return manifest

    def active_manifest(self, mode: DataMode) -> dict[str, Any] | None:
        pointer = self.root / mode.value / "active.json"
        return json.loads(pointer.read_text(encoding="utf-8")) if pointer.exists() else None

    def read_frame(self, manifest: dict[str, Any], name: str) -> pd.DataFrame:
        try:
            mode = DataMode(manifest["mode"])
            snapshot_id = manifest["snapshot_id"]
        except (KeyError, TypeError, ValueError) as error:
            raise SnapshotValidationError("snapshot manifest identity is invalid") from error
        self._validate_manifest_identity(
            manifest,
            expected_mode=mode,
            expected_snapshot_id=snapshot_id,
        )
        try:
            file_info = manifest["files"][name]
        except KeyError as error:
            raise SnapshotValidationError(f"snapshot frame {name} is missing") from error
        path = self.root / mode.value / snapshot_id / file_info["path"]
        if _file_checksum(path) != file_info["sha256"]:
            raise SnapshotValidationError(f"checksum mismatch for {name}")
        frame = pd.read_parquet(path)
        if len(frame) != file_info["rows"]:
            raise SnapshotValidationError(f"row count mismatch for {name}")
        if _frame_schema(frame) != file_info["schema"]:
            raise SnapshotValidationError(f"schema mismatch for {name}")
        return frame

    def validate_manifest(
        self,
        manifest: dict[str, Any],
        *,
        expected_mode: DataMode,
        expected_snapshot_id: str,
    ) -> dict[str, pd.DataFrame]:
        self._validate_manifest_identity(
            manifest,
            expected_mode=expected_mode,
            expected_snapshot_id=expected_snapshot_id,
        )
        return {name: self.read_frame(manifest, name) for name in sorted(manifest["files"])}

    def validate_manifest_structure(
        self,
        manifest: dict[str, Any],
        *,
        expected_mode: DataMode,
        expected_snapshot_id: str,
    ) -> None:
        """Validate the signed manifest without deserializing any parquet frame."""
        self._validate_manifest_identity(
            manifest,
            expected_mode=expected_mode,
            expected_snapshot_id=expected_snapshot_id,
        )

    def read_frames(self, manifest: dict[str, Any], names: set[str]) -> dict[str, pd.DataFrame]:
        self._validate_manifest_identity(
            manifest,
            expected_mode=DataMode(manifest["mode"]),
            expected_snapshot_id=str(manifest["snapshot_id"]),
        )
        return {name: self.read_frame(manifest, name) for name in sorted(names)}

    def _validate_manifest_identity(
        self,
        manifest: object,
        *,
        expected_mode: DataMode,
        expected_snapshot_id: str,
    ) -> None:
        if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
            raise SnapshotValidationError("snapshot manifest does not match its exact schema")
        snapshot_id = manifest["snapshot_id"]
        if (
            type(snapshot_id) is not str
            or not snapshot_id
            or len(snapshot_id) > 64
            or "/" in snapshot_id
            or "\\" in snapshot_id
            or snapshot_id != expected_snapshot_id
        ):
            raise SnapshotValidationError("snapshot manifest identity is invalid")
        if manifest["mode"] != expected_mode.value:
            raise SnapshotValidationError("snapshot manifest mode is invalid")
        try:
            created_at = datetime.fromisoformat(str(manifest["created_at"]))
        except ValueError as error:
            raise SnapshotValidationError("snapshot manifest timestamp is invalid") from error
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise SnapshotValidationError("snapshot manifest timestamp is invalid")
        if not isinstance(manifest["metadata"], dict):
            raise SnapshotValidationError("snapshot manifest metadata is invalid")
        files = manifest["files"]
        if not isinstance(files, dict) or not files:
            raise SnapshotValidationError("snapshot manifest files are invalid")
        for name, record in files.items():
            if (
                type(name) is not str
                or not name
                or len(name) > 80
                or not name.replace("_", "").replace("-", "").isalnum()
                or not isinstance(record, dict)
                or set(record) != _FILE_KEYS
            ):
                raise SnapshotValidationError("snapshot file identity is invalid")
            rows = record["rows"]
            schema = record["schema"]
            checksum = record["sha256"]
            if (
                record["path"] != f"{name}.parquet"
                or isinstance(rows, bool)
                or not isinstance(rows, int)
                or rows <= 0
                or not isinstance(schema, dict)
                or not schema
                or any(
                    type(key) is not str or type(value) is not str for key, value in schema.items()
                )
                or type(checksum) is not str
                or len(checksum) != 64
                or any(character not in "0123456789abcdef" for character in checksum)
            ):
                raise SnapshotValidationError("snapshot file identity is invalid")
        checksum = manifest["checksum"]
        if (
            type(checksum) is not str
            or len(checksum) != 64
            or any(character not in "0123456789abcdef" for character in checksum)
            or canonical_checksum({key: manifest[key] for key in manifest if key != "checksum"})
            != checksum
        ):
            raise SnapshotValidationError("snapshot manifest checksum mismatch")
