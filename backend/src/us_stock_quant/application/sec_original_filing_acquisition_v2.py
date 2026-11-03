"""Explicitly authorized acquisition of SEC original-filing share evidence.

This service is intentionally separate from Companyfacts collection.  A
Companyfacts grant never permits the network request or archive publication
for an original filing, and authorization is checked again before raw write.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol

from us_stock_quant.infrastructure.sec_filing_shares_v2 import CollectedFilingShares

_REQUIREMENT_ID = "sec_edgar/original_filing"
_PERMISSIONS = frozenset({"historical_backtest", "raw_storage"})


class OriginalFilingProvider(Protocol):
    def collect(
        self, *, cik: int, accession: str, filing_date: date | None = None
    ) -> CollectedFilingShares: ...


class OriginalFilingArchive(Protocol):
    def publish(self, collected: CollectedFilingShares, *, allow_raw_storage: bool) -> Path: ...

    def find(self, *, cik: int, accession: str) -> Path | None: ...

    def verify(self, relative: Path) -> CollectedFilingShares: ...


class OriginalFilingAuthority(Protocol):
    def status(self) -> Sequence[Mapping[str, object]]: ...


@dataclass(frozen=True, slots=True)
class ArchivedOriginalFilingV2:
    collected: CollectedFilingShares
    archive_relative: Path
    authority_document_checksum: str


class SecOriginalFilingAcquisitionV2:
    def __init__(
        self,
        provider: OriginalFilingProvider,
        archive: OriginalFilingArchive,
        authority: OriginalFilingAuthority,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.provider = provider
        self.archive = archive
        self.authority = authority
        self.clock = clock

    def _authorized_checksum(self) -> str:
        now = self.clock()
        if type(now) is not datetime or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("original-filing authority clock must be timezone-aware")
        selected = [
            item
            for item in self.authority.status()
            if item.get("requirement_id") == _REQUIREMENT_ID
        ]
        if len(selected) != 1:
            raise PermissionError("separate SEC original-filing authority is required")
        item = selected[0]
        expiry = item.get("confirmed_until")
        checksum = item.get("document_checksum")
        permissions = item.get("permissions")
        if (
            item.get("provider") != "sec_edgar"
            or item.get("dataset") != "original_filing"
            or item.get("required") is not False
            or type(expiry) is not datetime
            or expiry.tzinfo is None
            or expiry.utcoffset() is None
            or expiry.astimezone(UTC) <= now.astimezone(UTC)
            or type(checksum) is not str
            or re.fullmatch(r"[0-9a-f]{64}", checksum) is None
            or not isinstance(permissions, list)
            or any(type(permission) is not str for permission in permissions)
            or not _PERMISSIONS <= set(permissions)
        ):
            raise PermissionError("separate SEC original-filing authority is required")
        return checksum

    def current_authority_checksum(self) -> str:
        """Recheck the independent grant before publishing a derived batch."""

        return self._authorized_checksum()

    def collect_and_archive(
        self, *, cik: int, accession: str, filing_date: date | None = None
    ) -> ArchivedOriginalFilingV2:
        before = self._authorized_checksum()
        collected = self.provider.collect(cik=cik, accession=accession, filing_date=filing_date)
        if self._authorized_checksum() != before:
            raise PermissionError("SEC original-filing authority changed before archival")
        relative = self.archive.publish(collected, allow_raw_storage=True)
        return ArchivedOriginalFilingV2(collected, relative, before)

    def reuse_or_collect(
        self, *, cik: int, accession: str, filing_date: date | None = None
    ) -> ArchivedOriginalFilingV2:
        """Resume a backfill without trusting unverified cached bytes.

        Current independent permission is mandatory even when the original
        filing was archived by a previous authorized run.
        """

        before = self._authorized_checksum()
        relative = self.archive.find(cik=cik, accession=accession)
        if relative is None:
            return self.collect_and_archive(cik=cik, accession=accession, filing_date=filing_date)
        collected = self.archive.verify(relative)
        if (
            collected.evidence.cik != cik
            or collected.evidence.accession != accession
            or self._authorized_checksum() != before
        ):
            raise PermissionError("SEC original-filing authority changed before reuse")
        return ArchivedOriginalFilingV2(collected, relative, before)


__all__ = ["ArchivedOriginalFilingV2", "SecOriginalFilingAcquisitionV2"]
