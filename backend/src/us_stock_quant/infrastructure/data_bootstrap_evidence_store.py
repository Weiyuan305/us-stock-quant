from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pandas as pd

from us_stock_quant.domain.data_bootstrap import SourceReceipt
from us_stock_quant.domain.signals import canonical_checksum, canonical_json
from us_stock_quant.infrastructure.twelve_data_history_provider import (
    TwelveDataDailyCapture,
    normalized_frame_records,
)

_MAX_RAW_BYTES = 16 * 1024 * 1024
_MAX_DERIVED_BYTES = 32 * 1024 * 1024


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


class DataBootstrapEvidenceStore:
    def __init__(self, runtime_path: Path) -> None:
        if not isinstance(runtime_path, Path):
            raise ValueError("bootstrap evidence path is invalid")
        self.runtime_path = runtime_path.absolute()
        self.root = self.runtime_path / "data-bootstrap-evidence"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("bootstrap evidence path is unsafe")

    def publish(
        self,
        receipt: SourceReceipt,
        capture: TwelveDataDailyCapture,
        *,
        allow_raw_storage: bool,
        allow_derived_storage: bool,
    ) -> Path:
        if (
            not isinstance(receipt, SourceReceipt)
            or not isinstance(capture, TwelveDataDailyCapture)
            or type(allow_raw_storage) is not bool
            or type(allow_derived_storage) is not bool
            or not (allow_raw_storage or allow_derived_storage)
        ):
            raise ValueError("bootstrap evidence publication is invalid")
        records = normalized_frame_records(capture.frame)
        derived = canonical_json(records).encode("utf-8")
        if (
            receipt.provider != "twelve_data_bars"
            or receipt.dataset != "us_equity_daily_bars"
            or receipt.symbol != capture.symbol
            or receipt.coverage_start != capture.start
            or receipt.coverage_end != capture.end
            or receipt.received_at != capture.received_at
            or receipt.available_at != capture.available_at
            or receipt.row_count != len(records)
            or receipt.raw_sha256 != sha256(capture.raw_content).hexdigest()
            or receipt.raw_sha256 != capture.raw_sha256
            or receipt.normalized_sha256 != canonical_checksum(records)
            or receipt.normalized_sha256 != capture.normalized_sha256
            or len(capture.raw_content) > _MAX_RAW_BYTES
            or len(derived) > _MAX_DERIVED_BYTES
        ):
            raise ValueError("bootstrap evidence publication is invalid")
        files: dict[str, bytes] = {}
        if allow_raw_storage:
            files["raw.json"] = capture.raw_content
        if allow_derived_storage:
            files["normalized.json"] = derived
        manifest = {
            "schema_version": 1,
            "receipt_id": receipt.id,
            "provider": receipt.provider,
            "dataset": receipt.dataset,
            "symbol": receipt.symbol,
            "request_checksum": receipt.request_checksum,
            "raw_stored": allow_raw_storage,
            "derived_stored": allow_derived_storage,
            "files": {
                name: {"sha256": sha256(content).hexdigest(), "size": len(content)}
                for name, content in sorted(files.items())
            },
        }
        files["manifest.json"] = _canonical(manifest)
        destination = self.root / receipt.id
        if destination.exists():
            self.verify(receipt)
            return destination.relative_to(self.runtime_path)
        staging = self.root / f".{receipt.id}.staging-{uuid4().hex}"
        os.mkdir(staging, 0o700)
        try:
            for name, content in files.items():
                path = staging / name
                with path.open("xb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
            os.replace(staging, destination)
        finally:
            if staging.exists():
                for item in staging.iterdir():
                    item.unlink()
                staging.rmdir()
        self.verify(receipt)
        return destination.relative_to(self.runtime_path)

    def verify(self, receipt: SourceReceipt | str) -> Path:
        receipt_id = receipt.id if isinstance(receipt, SourceReceipt) else receipt
        if (
            type(receipt_id) is not str
            or len(receipt_id) != 64
            or any(character not in "0123456789abcdef" for character in receipt_id)
        ):
            raise ValueError("bootstrap evidence identity is invalid")
        destination = self.root / receipt_id
        if destination.is_symlink() or not destination.is_dir():
            raise ValueError("bootstrap evidence integrity validation failed")
        try:
            raw_manifest = (destination / "manifest.json").read_bytes()
            value = json.loads(raw_manifest)
            if (
                raw_manifest != _canonical(value)
                or not isinstance(value, dict)
                or set(value)
                != {
                    "schema_version",
                    "receipt_id",
                    "provider",
                    "dataset",
                    "symbol",
                    "request_checksum",
                    "raw_stored",
                    "derived_stored",
                    "files",
                }
                or value["schema_version"] != 1
                or value["receipt_id"] != receipt_id
                or not isinstance(value["files"], dict)
                or type(value["raw_stored"]) is not bool
                or type(value["derived_stored"]) is not bool
            ):
                raise ValueError("manifest")
            if isinstance(receipt, SourceReceipt) and (
                value["provider"] != receipt.provider
                or value["dataset"] != receipt.dataset
                or value["symbol"] != receipt.symbol
                or value["request_checksum"] != receipt.request_checksum
            ):
                raise ValueError("receipt binding")
            expected_data_files = {
                *({"raw.json"} if value["raw_stored"] else set()),
                *({"normalized.json"} if value["derived_stored"] else set()),
            }
            if set(value["files"]) != expected_data_files:
                raise ValueError("storage permissions")
            expected = {"manifest.json", *value["files"]}
            if {item.name for item in destination.iterdir()} != expected:
                raise ValueError("members")
            for name, metadata in value["files"].items():
                if (
                    not isinstance(metadata, dict)
                    or set(metadata) != {"sha256", "size"}
                    or name not in {"raw.json", "normalized.json"}
                ):
                    raise ValueError("file metadata")
                content = (destination / name).read_bytes()
                if (
                    len(content) != metadata["size"]
                    or sha256(content).hexdigest() != metadata["sha256"]
                ):
                    raise ValueError("file checksum")
                if isinstance(receipt, SourceReceipt) and (
                    (name == "raw.json" and metadata["sha256"] != receipt.raw_sha256)
                    or (
                        name == "normalized.json"
                        and metadata["sha256"] != receipt.normalized_sha256
                    )
                ):
                    raise ValueError("receipt file checksum")
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("bootstrap evidence integrity validation failed") from error
        return destination.relative_to(self.runtime_path)

    def load_normalized(self, receipt: SourceReceipt) -> pd.DataFrame:
        if not isinstance(receipt, SourceReceipt):
            raise ValueError("bootstrap evidence receipt is invalid")
        relative = self.verify(receipt)
        destination = self.runtime_path / relative
        try:
            manifest = json.loads((destination / "manifest.json").read_bytes())
            if manifest.get("derived_stored") is not True:
                raise ValueError("derived evidence was not stored")
            records = json.loads((destination / "normalized.json").read_bytes())
            if not isinstance(records, list) or len(records) != receipt.row_count:
                raise ValueError("normalized evidence schema")
            normalized: list[dict[str, object]] = []
            for record in records:
                if not isinstance(record, dict) or set(record) != {
                    "session",
                    "ticker",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "available_at",
                }:
                    raise ValueError("normalized evidence schema")
                available_at = datetime.fromisoformat(str(record["available_at"]))
                if available_at.tzinfo is None or available_at.utcoffset() is None:
                    raise ValueError("normalized evidence timestamp")
                normalized.append(
                    {
                        **record,
                        "session": date.fromisoformat(str(record["session"])),
                        "available_at": available_at.astimezone(UTC),
                    }
                )
            frame = pd.DataFrame(
                normalized,
                columns=[
                    "session",
                    "ticker",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "available_at",
                ],
            )
            canonical_records = normalized_frame_records(frame)
            if canonical_checksum(canonical_records) != receipt.normalized_sha256:
                raise ValueError("normalized evidence checksum")
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("bootstrap normalized evidence is invalid") from error
        return frame


__all__ = ["DataBootstrapEvidenceStore"]
