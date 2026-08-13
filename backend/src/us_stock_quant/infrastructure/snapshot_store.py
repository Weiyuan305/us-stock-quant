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
        mode_root = self.root / mode.value
        final = mode_root / str(staged.manifest["snapshot_id"])
        if final.exists():
            existing = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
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
        return json.loads(path.read_text(encoding="utf-8"))

    def active_manifest(self, mode: DataMode) -> dict[str, Any] | None:
        pointer = self.root / mode.value / "active.json"
        return json.loads(pointer.read_text(encoding="utf-8")) if pointer.exists() else None

    def read_frame(self, manifest: dict[str, Any], name: str) -> pd.DataFrame:
        file_info = manifest["files"][name]
        path = self.root / manifest["mode"] / manifest["snapshot_id"] / file_info["path"]
        if _file_checksum(path) != file_info["sha256"]:
            raise SnapshotValidationError(f"checksum mismatch for {name}")
        return pd.read_parquet(path)
