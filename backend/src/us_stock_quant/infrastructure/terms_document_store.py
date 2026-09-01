from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx


class TermsRequirement(Protocol):
    id: str
    terms_url: str


@dataclass(frozen=True, slots=True)
class TermsDocumentCapture:
    requirement_id: str
    document_checksum: str
    terms_url: str
    captured_at: datetime


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _safe_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError("terms document URL is invalid")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


class TermsDocumentStore:
    def __init__(
        self,
        runtime_path: Path,
        *,
        clock: Callable[[], datetime],
        max_bytes: int = 20 * 1024 * 1024,
        user_agent: str = "us-stock-quant/1.0 private-research",
    ) -> None:
        if isinstance(max_bytes, bool) or type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("terms document size limit is invalid")
        if (
            type(user_agent) is not str
            or not user_agent
            or user_agent.strip() != user_agent
            or len(user_agent) > 512
            or any(ord(character) < 32 or ord(character) == 127 for character in user_agent)
        ):
            raise ValueError("terms document user agent is invalid")
        self.directory = runtime_path / "terms"
        self.clock = clock
        self.max_bytes = max_bytes
        self._user_agent = user_agent

    def capture(
        self,
        requirement: TermsRequirement,
        *,
        transport: Callable[[str], object] | None = None,
    ) -> TermsDocumentCapture:
        requirement_id = self._requirement_id(requirement.id)
        safe_url = _safe_url(requirement.terms_url)
        try:
            result = (
                transport(requirement.terms_url)
                if transport is not None
                else httpx.get(
                    requirement.terms_url,
                    follow_redirects=True,
                    timeout=30,
                    headers={"User-Agent": self._user_agent},
                )
            )
            if isinstance(result, bytes):
                body = result
            elif isinstance(result, bytearray):
                body = bytes(result)
            elif isinstance(result, httpx.Response):
                result.raise_for_status()
                body = result.content
            else:
                raise TypeError("unsupported terms response")
        except (httpx.HTTPError, TypeError) as error:
            raise ValueError("terms document could not be captured") from error
        if not body or len(body) > self.max_bytes:
            raise ValueError("terms document is invalid")

        checksum = sha256(body).hexdigest()
        captured_at = _aware(self.clock(), "terms capture clock")
        capture = TermsDocumentCapture(
            requirement_id=requirement_id,
            document_checksum=checksum,
            terms_url=safe_url,
            captured_at=captured_at,
        )
        self.directory.mkdir(parents=True, exist_ok=True)
        document_path = self.directory / f"{checksum}.bin"
        if document_path.exists():
            if document_path.read_bytes() != body:
                raise ValueError("immutable terms document conflict")
        else:
            self._atomic_write(document_path, body)
        metadata = json.dumps(
            {
                "requirement_id": capture.requirement_id,
                "document_checksum": capture.document_checksum,
                "terms_url": capture.terms_url,
                "captured_at": capture.captured_at.isoformat(),
            },
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self._atomic_write(self._metadata_path(requirement_id), metadata, replace=True)
        return capture

    def latest(self, requirement_id: str) -> TermsDocumentCapture | None:
        normalized_id = self._requirement_id(requirement_id)
        path = self._metadata_path(normalized_id)
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if set(value) != {
                "requirement_id",
                "document_checksum",
                "terms_url",
                "captured_at",
            }:
                raise ValueError("metadata keys")
            checksum = str(value["document_checksum"])
            if (
                value["requirement_id"] != normalized_id
                or len(checksum) != 64
                or any(character not in "0123456789abcdef" for character in checksum)
            ):
                raise ValueError("metadata identity")
            safe_url = _safe_url(str(value["terms_url"]))
            captured_at = _aware(
                datetime.fromisoformat(str(value["captured_at"])),
                "terms capture time",
            )
            body = (self.directory / f"{checksum}.bin").read_bytes()
            if not body or sha256(body).hexdigest() != checksum:
                raise ValueError("document checksum")
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("terms capture metadata is invalid") from error
        return TermsDocumentCapture(normalized_id, checksum, safe_url, captured_at)

    def _metadata_path(self, requirement_id: str) -> Path:
        identity = sha256(requirement_id.encode("utf-8")).hexdigest()
        return self.directory / f"requirement-{identity}.json"

    @staticmethod
    def _requirement_id(value: str) -> str:
        if (
            type(value) is not str
            or not value
            or value.strip() != value
            or "/" not in value
            or any(character.isspace() or ord(character) < 32 for character in value)
        ):
            raise ValueError("terms requirement is invalid")
        return value

    @staticmethod
    def _atomic_write(path: Path, body: bytes, *, replace: bool = False) -> None:
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            if path.exists() and not replace:
                raise ValueError("immutable terms document conflict")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


__all__ = ["TermsDocumentCapture", "TermsDocumentStore"]
