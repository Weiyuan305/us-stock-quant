from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from uuid import uuid4

from us_stock_quant.domain.market_evidence import EvidenceReceipt, EvidenceRequest
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_PAGE_BYTES = 16 * 1024 * 1024
_MAX_PAGES = 2_000
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _secure_directory(path: Path) -> Path:
    absolute = path.absolute()
    absolute.mkdir(parents=True, exist_ok=True, mode=0o700)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        metadata = os.lstat(current)
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise ValueError("market evidence storage path is unsafe")
    return absolute


def _require_directory(path: Path) -> os.stat_result:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError("market evidence integrity validation failed") from None
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise ValueError("market evidence integrity validation failed")
    return metadata


def _require_regular(path: Path, maximum: int) -> os.stat_result:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError("market evidence integrity validation failed") from None
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or metadata.st_size > maximum:
        raise ValueError("market evidence integrity validation failed")
    return metadata


def _read(path: Path, maximum: int) -> bytes:
    expected = _require_regular(path, maximum)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        observed = os.fstat(descriptor)
        if (
            observed.st_dev != expected.st_dev
            or observed.st_ino != expected.st_ino
            or observed.st_nlink != 1
        ):
            raise ValueError("market evidence integrity validation failed")
        payload = os.read(descriptor, maximum + 1)
    finally:
        os.close(descriptor)
    if len(payload) != expected.st_size or len(payload) > maximum:
        raise ValueError("market evidence integrity validation failed")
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


def _request_value(request: EvidenceRequest) -> dict[str, object]:
    return {
        "provider": request.provider,
        "kind": request.kind,
        "symbols": list(request.symbols),
        "start": request.start.isoformat(),
        "end": request.end.isoformat(),
        "feed": request.feed,
        "timeframe": request.timeframe,
        "adjustment": request.adjustment,
        "checksum": request.checksum,
    }


def _row_checksums_sha256(checksums: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    digest.update(b"northstar-market-evidence-row-checksums-v2\0")
    for checksum in checksums:
        if _SHA256.fullmatch(checksum) is None:
            raise ValueError("market evidence row checksum is invalid")
        digest.update(checksum.encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _manifest(receipt: EvidenceReceipt, captured: CapturedEvidence) -> dict[str, object]:
    return {
        "schema_version": 2,
        "receipt_id": receipt.id,
        "request": _request_value(captured.request),
        "content_checksum": receipt.content_checksum,
        "received_at": receipt.received_at.isoformat(),
        "parser_version": receipt.parser_version,
        "row_count": len(receipt.row_checksums),
        "row_checksums_sha256": _row_checksums_sha256(receipt.row_checksums),
        "pages": [
            {
                "name": f"page-{page.sequence:04d}.json",
                "sha256": page.sha256,
                "size": len(page.content),
            }
            for page in captured.pages
        ],
    }


class MarketEvidenceStore:
    """Crash-safe immutable store for raw provider evidence pages."""

    def __init__(self, runtime_root: Path) -> None:
        if not isinstance(runtime_root, Path):
            raise ValueError("market evidence storage path is invalid")
        self.runtime_root = _secure_directory(runtime_root)
        self.root = _secure_directory(self.runtime_root / "market-evidence")

    @staticmethod
    def _identity(value: str) -> str:
        if type(value) is not str or _SHA256.fullmatch(value) is None:
            raise ValueError("market evidence identity is invalid")
        return value

    def path_for(self, receipt_id: str) -> Path:
        return Path("market-evidence") / self._identity(receipt_id)

    def _validate_capture(
        self, receipt: EvidenceReceipt, captured: CapturedEvidence
    ) -> dict[str, object]:
        if not isinstance(receipt, EvidenceReceipt) or not isinstance(captured, CapturedEvidence):
            raise ValueError("market evidence publication is invalid")
        if (
            not captured.pages
            or len(captured.pages) > _MAX_PAGES
            or tuple(page.sequence for page in captured.pages)
            != tuple(range(1, len(captured.pages) + 1))
            or receipt.request_checksum != captured.request.checksum
            or receipt.page_checksums != tuple(page.sha256 for page in captured.pages)
            or receipt.row_checksums != tuple(row.checksum for row in captured.rows)
            or receipt.received_at != captured.received_at
            or receipt.parser_version != captured.parser_version
        ):
            raise ValueError("market evidence publication is invalid")
        for page in captured.pages:
            if (
                len(page.content) > _MAX_PAGE_BYTES
                or _SHA256.fullmatch(page.sha256) is None
                or hashlib.sha256(page.content).hexdigest() != page.sha256
            ):
                raise ValueError("market evidence page is invalid")
        if captured.rows:
            expected = EvidenceReceipt.create(
                request=captured.request,
                page_checksums=tuple(page.sha256 for page in captured.pages),
                rows=captured.rows,
                received_at=captured.received_at,
                parser_version=captured.parser_version,
            )
        else:
            expected = EvidenceReceipt.create_pages(
                request=captured.request,
                page_checksums=tuple(page.sha256 for page in captured.pages),
                received_at=captured.received_at,
                parser_version=captured.parser_version,
            )
        if receipt != expected:
            raise ValueError("market evidence receipt is invalid")
        return _manifest(receipt, captured)

    def publish(self, receipt: EvidenceReceipt, captured: CapturedEvidence) -> Path:
        manifest = self._validate_capture(receipt, captured)
        relative = self.path_for(receipt.id)
        destination = self.runtime_root / relative
        staging = self.root / f".{receipt.id}.staging-{uuid4().hex}"
        _require_directory(self.root)
        os.mkdir(staging, 0o700)
        try:
            for page in captured.pages:
                _write(staging / f"page-{page.sequence:04d}.json", page.content)
            _write(staging / "manifest.json", _canonical(manifest))
            _fsync_directory(staging)
            if destination.exists() or destination.is_symlink():
                self.verify(receipt, captured.request)
                _fsync_directory(self.root)
                return relative
            try:
                os.replace(staging, destination)
            except OSError:
                if not destination.exists():
                    raise
                self.verify(receipt, captured.request)
            _fsync_directory(self.root)
            self.verify(receipt, captured.request)
            return relative
        finally:
            _cleanup(staging)

    def verify(self, receipt: EvidenceReceipt, request: EvidenceRequest) -> Path:
        if not isinstance(receipt, EvidenceReceipt) or not isinstance(request, EvidenceRequest):
            raise ValueError("market evidence integrity validation failed")
        relative = self.path_for(receipt.id)
        root = self.runtime_root / relative
        _require_directory(root)
        manifest_raw = _read(root / "manifest.json", _MAX_MANIFEST_BYTES)
        try:
            value = json.loads(manifest_raw)
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("market evidence integrity validation failed") from None
        if manifest_raw != _canonical(value) or not isinstance(value, dict):
            raise ValueError("market evidence integrity validation failed")
        common_keys = {
            "schema_version",
            "receipt_id",
            "request",
            "content_checksum",
            "received_at",
            "parser_version",
            "pages",
        }
        version = value.get("schema_version")
        expected_keys = common_keys | (
            {"row_checksums"} if version == 1 else {"row_count", "row_checksums_sha256"}
        )
        if version not in {1, 2} or set(value) != expected_keys:
            raise ValueError("market evidence integrity validation failed")
        valid_rows = (
            value["row_checksums"] == list(receipt.row_checksums)
            if version == 1
            else value["row_count"] == len(receipt.row_checksums)
            and value["row_checksums_sha256"] == _row_checksums_sha256(receipt.row_checksums)
        )
        if (
            value["receipt_id"] != receipt.id
            or value["request"] != _request_value(request)
            or value["content_checksum"] != receipt.content_checksum
            or value["received_at"] != receipt.received_at.isoformat()
            or value["parser_version"] != receipt.parser_version
            or not valid_rows
            or not isinstance(value["pages"], list)
            or len(value["pages"]) != len(receipt.page_checksums)
        ):
            raise ValueError("market evidence integrity validation failed")
        expected_members = {"manifest.json"}
        for sequence, (page, checksum) in enumerate(
            zip(value["pages"], receipt.page_checksums, strict=True), start=1
        ):
            name = f"page-{sequence:04d}.json"
            expected_members.add(name)
            if (
                not isinstance(page, dict)
                or set(page) != {"name", "sha256", "size"}
                or page["name"] != name
                or page["sha256"] != checksum
                or type(page["size"]) is not int
                or not 0 <= page["size"] <= _MAX_PAGE_BYTES
            ):
                raise ValueError("market evidence integrity validation failed")
            payload = _read(root / name, _MAX_PAGE_BYTES)
            if len(payload) != page["size"] or hashlib.sha256(payload).hexdigest() != checksum:
                raise ValueError("market evidence integrity validation failed")
        try:
            members = {entry.name for entry in os.scandir(root)}
        except OSError:
            raise ValueError("market evidence integrity validation failed") from None
        if members != expected_members:
            raise ValueError("market evidence artifact members are invalid")
        return relative

    def read_pages(self, receipt: EvidenceReceipt, request: EvidenceRequest) -> tuple[bytes, ...]:
        relative = self.verify(receipt, request)
        root = self.runtime_root / relative
        return tuple(
            _read(root / f"page-{sequence:04d}.json", _MAX_PAGE_BYTES)
            for sequence in range(1, len(receipt.page_checksums) + 1)
        )

    def discard(self, receipt: EvidenceReceipt) -> None:
        if not isinstance(receipt, EvidenceReceipt):
            raise ValueError("market evidence receipt is invalid")
        destination = self.runtime_root / self.path_for(receipt.id)
        if destination.exists() or destination.is_symlink():
            _cleanup(destination)
            _fsync_directory(self.root)


__all__ = ["MarketEvidenceStore"]
