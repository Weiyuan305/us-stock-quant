from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from uuid import uuid4

from us_stock_quant.infrastructure.sec_provider import SecEvidenceBundle

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_PAGE_BYTES = 16 * 1024 * 1024
_MAX_PAGES = 100
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _secure_directory(path: Path) -> Path:
    absolute = path.absolute()
    absolute.mkdir(parents=True, exist_ok=True, mode=0o700)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        metadata = os.lstat(current)
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise ValueError("SEC evidence storage path is unsafe")
    return absolute


def _require_directory(path: Path) -> None:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError("SEC evidence integrity validation failed") from None
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise ValueError("SEC evidence integrity validation failed")


def _read(path: Path, maximum: int) -> bytes:
    try:
        expected = os.lstat(path)
    except OSError:
        raise ValueError("SEC evidence integrity validation failed") from None
    if not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1 or expected.st_size > maximum:
        raise ValueError("SEC evidence integrity validation failed")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        observed = os.fstat(descriptor)
        if (
            observed.st_dev != expected.st_dev
            or observed.st_ino != expected.st_ino
            or observed.st_nlink != 1
        ):
            raise ValueError("SEC evidence integrity validation failed")
        payload = os.read(descriptor, maximum + 1)
    finally:
        os.close(descriptor)
    if len(payload) != expected.st_size or len(payload) > maximum:
        raise ValueError("SEC evidence integrity validation failed")
    return payload


def _write(path: Path, payload: bytes) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        written = 0
        while written < len(payload):
            written += os.write(descriptor, payload[written:])
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    _require_directory(path)
    descriptor = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _cleanup(path: Path) -> None:
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode):
        for child in os.scandir(path):
            child_path = Path(child.path)
            child_metadata = os.lstat(child_path)
            if stat.S_ISDIR(child_metadata.st_mode) and not stat.S_ISLNK(child_metadata.st_mode):
                _cleanup(child_path)
            else:
                os.unlink(child_path)
        os.rmdir(path)
    else:
        os.unlink(path)


def _manifest(bundle: SecEvidenceBundle, raw_stored: bool) -> dict[str, object]:
    return {
        "schema_version": 1,
        "content_checksum": bundle.content_checksum,
        "received_at": bundle.received_at.isoformat(),
        "fundamentals_checksum": bundle.fundamentals_checksum,
        "facts_checksum": bundle.facts_checksum,
        "raw_stored": raw_stored,
        "pages": [
            {
                "sequence": sequence,
                "endpoint": {"kind": page.kind, "cik": page.cik},
                "sha256": page.sha256,
                "size": len(page.content),
                "received_at": page.received_at.isoformat(),
            }
            for sequence, page in enumerate(bundle.pages, start=1)
        ],
    }


class SecEvidenceStore:
    """Crash-safe SEC evidence store that obeys raw-storage authority."""

    def __init__(self, runtime_root: Path) -> None:
        if not isinstance(runtime_root, Path):
            raise ValueError("SEC evidence storage path is invalid")
        self.runtime_root = _secure_directory(runtime_root)
        self.root = _secure_directory(self.runtime_root / "sec-evidence")

    @staticmethod
    def _identity(value: str) -> str:
        if type(value) is not str or _SHA256.fullmatch(value) is None:
            raise ValueError("SEC evidence identity is invalid")
        return value

    def path_for(self, content_checksum: str) -> Path:
        return Path("sec-evidence") / self._identity(content_checksum)

    @staticmethod
    def _validate_bundle(bundle: SecEvidenceBundle) -> None:
        if not isinstance(bundle, SecEvidenceBundle):
            raise ValueError("SEC evidence publication is invalid")
        expected = SecEvidenceBundle.create(
            bundle.fundamentals,
            bundle.facts,
            bundle.pages,
            bundle.received_at,
        )
        if (
            len(bundle.pages) > _MAX_PAGES
            or bundle.fundamentals_checksum != expected.fundamentals_checksum
            or bundle.facts_checksum != expected.facts_checksum
            or bundle.content_checksum != expected.content_checksum
        ):
            raise ValueError("SEC evidence publication is invalid")
        for page in bundle.pages:
            if (
                len(page.content) > _MAX_PAGE_BYTES
                or _SHA256.fullmatch(page.sha256) is None
                or hashlib.sha256(page.content).hexdigest() != page.sha256
            ):
                raise ValueError("SEC evidence page is invalid")

    def publish(self, bundle: SecEvidenceBundle, allow_raw_storage: bool) -> Path:
        if type(allow_raw_storage) is not bool:
            raise ValueError("SEC raw-storage authority must be explicit")
        self._validate_bundle(bundle)
        manifest = _manifest(bundle, allow_raw_storage)
        relative = self.path_for(bundle.content_checksum)
        destination = self.runtime_root / relative
        staging = self.root / f".{bundle.content_checksum}.staging-{uuid4().hex}"
        _require_directory(self.root)
        os.mkdir(staging, 0o700)
        try:
            if allow_raw_storage:
                for sequence, page in enumerate(bundle.pages, start=1):
                    _write(staging / f"page-{sequence:04d}.json", page.content)
            _write(staging / "manifest.json", _canonical(manifest))
            _fsync_directory(staging)
            if destination.exists() or destination.is_symlink():
                self.verify(bundle)
                return relative
            try:
                os.replace(staging, destination)
            except OSError:
                if not destination.exists():
                    raise
                self.verify(bundle)
            _fsync_directory(self.root)
            self.verify(bundle)
            return relative
        finally:
            _cleanup(staging)

    def verify(self, bundle: SecEvidenceBundle) -> Path:
        self._validate_bundle(bundle)
        relative = self.path_for(bundle.content_checksum)
        root = self.runtime_root / relative
        _require_directory(root)
        raw = _read(root / "manifest.json", _MAX_MANIFEST_BYTES)
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("SEC evidence integrity validation failed") from None
        if raw != _canonical(value) or not isinstance(value, dict):
            raise ValueError("SEC evidence integrity validation failed")
        raw_stored = value.get("raw_stored")
        if type(raw_stored) is not bool or value != _manifest(bundle, raw_stored):
            raise ValueError("SEC evidence integrity validation failed")
        expected_members = {"manifest.json"}
        if raw_stored:
            for sequence, page in enumerate(bundle.pages, start=1):
                name = f"page-{sequence:04d}.json"
                expected_members.add(name)
                payload = _read(root / name, _MAX_PAGE_BYTES)
                if hashlib.sha256(payload).hexdigest() != page.sha256:
                    raise ValueError("SEC evidence integrity validation failed")
        try:
            members = {entry.name for entry in os.scandir(root)}
        except OSError:
            raise ValueError("SEC evidence integrity validation failed") from None
        if members != expected_members:
            raise ValueError("SEC evidence artifact members are invalid")
        return relative


__all__ = ["SecEvidenceStore"]
