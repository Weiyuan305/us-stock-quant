"""Reconcile a rolling vendor window with immutable, previously acquired evidence.

Fresh response rows always win. Archives can only fill absent keys; every input
is re-derived from its unchanged vendor pages and retains its receipt identity.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from us_stock_quant.domain.market_evidence import (
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.massive_evidence_provider import MassiveBarsEvidenceProvider


@dataclass(frozen=True, slots=True)
class MassiveEvidencePart:
    receipt: EvidenceReceipt
    request: EvidenceRequest
    rows: tuple[MarketEvidenceRow, ...]
    pages: tuple[bytes, ...]


@dataclass(frozen=True, slots=True)
class MassiveEvidenceWindow:
    request: EvidenceRequest
    parts: tuple[MassiveEvidencePart, ...]
    rows: tuple[MarketEvidenceRow, ...]

    @property
    def receipt_ids(self) -> tuple[str, ...]:
        return tuple(part.receipt.id for part in self.parts)

    @property
    def reconciliation_receipt_id(self) -> str:
        if len(self.parts) == 1:
            return self.parts[0].receipt.id
        return canonical_checksum(
            {
                "authority": "massive-archive-window-v1",
                "request_checksum": self.request.checksum,
                "receipt_ids": list(self.receipt_ids),
                "row_checksums": [row.checksum for row in self.rows],
            }
        )

    @property
    def content_checksum(self) -> str:
        if len(self.parts) == 1:
            return self.parts[0].receipt.content_checksum
        return canonical_checksum(
            {
                "authority": "massive-archive-window-v1",
                "receipts": [
                    [part.receipt.id, part.receipt.content_checksum] for part in self.parts
                ],
            }
        )

    @property
    def raw_checksum(self) -> str:
        if len(self.parts) == 1:
            return canonical_checksum(list(self.parts[0].receipt.page_checksums))
        return canonical_checksum(
            {
                "authority": "massive-archive-window-v1",
                "receipts": [
                    [part.receipt.id, list(part.receipt.page_checksums)] for part in self.parts
                ],
            }
        )

    @property
    def parser_version(self) -> str:
        return (
            self.parts[0].receipt.parser_version
            if len(self.parts) == 1
            else "massive-archive-window-v1"
        )

    @property
    def received_at(self) -> datetime:
        return max(part.receipt.received_at for part in self.parts)

    @property
    def source_row_count(self) -> int:
        # This is the number of raw source rows, including overlapping inputs.
        # Reconciliation itself uses the unique, window-bounded rows above.
        return sum(len(part.rows) for part in self.parts)


def _verify_part(part: MassiveEvidencePart, as_of: datetime) -> None:
    request, receipt = part.request, part.receipt
    if (
        request.provider != "massive_bars"
        or request.kind != "daily_bars"
        or request.adjustment != "raw"
    ):
        raise ValueError("Massive archive source is invalid")
    if receipt.received_at > as_of:
        raise ValueError("Massive archive receipt is in the future")
    if receipt.parser_version != "massive-raw-bars-v1":
        raise ValueError("Massive archive parser is unsupported")
    hashes = tuple(hashlib.sha256(page).hexdigest() for page in part.pages)
    if not hashes or hashes != receipt.page_checksums:
        raise ValueError("Massive archive raw pages are invalid")
    parsed: list[MarketEvidenceRow] = []
    for page in part.pages:
        payload = json.loads(page)
        ticker = payload.get("ticker") if isinstance(payload, dict) else None
        if ticker not in request.symbols:
            raise ValueError("Massive archive raw ticker is invalid")
        checked = MassiveBarsEvidenceProvider._payload(page, ticker)
        parsed.extend(
            MassiveBarsEvidenceProvider._rows(request, ticker, checked.get("results", []))
        )
    ordered = tuple(sorted(parsed, key=lambda row: (row.ticker, row.session)))
    if len({(row.ticker, row.session) for row in ordered}) != len(ordered) or tuple(
        row.checksum for row in ordered
    ) != tuple(row.checksum for row in part.rows):
        raise ValueError("Massive archive rows disagree with raw evidence")
    expected = EvidenceReceipt.create(
        request=request,
        page_checksums=hashes,
        rows=ordered,
        received_at=receipt.received_at,
        parser_version=receipt.parser_version,
    )
    if expected != receipt:
        raise ValueError("Massive archive receipt identity is invalid")


def combine_massive_evidence(
    parts: tuple[MassiveEvidencePart, ...],
    *,
    as_of: datetime,
) -> MassiveEvidenceWindow:
    if not parts or as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Massive archive window authority is invalid")
    observed = as_of.astimezone(UTC)
    request = parts[0].request
    if len({part.receipt.id for part in parts}) != len(parts):
        raise ValueError("Massive archive receipt is duplicated")
    ordered_parts = (
        parts[0],
        *sorted(
            parts[1:], key=lambda part: (part.receipt.received_at, part.receipt.id), reverse=True
        ),
    )
    selected: list[MassiveEvidencePart] = []
    rows: dict[tuple[str, object], MarketEvidenceRow] = {}
    for index, part in enumerate(ordered_parts):
        _verify_part(part, observed)
        additions = {
            (row.ticker, row.session): row
            for row in part.rows
            if row.ticker in request.symbols
            and request.start <= row.session <= request.end
            and (row.ticker, row.session) not in rows
        }
        if index == 0 or additions:
            selected.append(part)
            rows.update(additions)
    return MassiveEvidenceWindow(request, tuple(selected), tuple(rows[key] for key in sorted(rows)))


def restore_massive_evidence(
    parts: tuple[MassiveEvidencePart, ...],
    *,
    content_checksum: str,
    as_of: datetime,
) -> MassiveEvidenceWindow:
    """Recover the committed priority from an unordered frozen evidence set.

    SourceEvidence sorts its IDs. The aggregate content checksum, not that
    incidental order (or a newly queried cache), identifies the original base.
    """
    matching = []
    for base in parts:
        ordered = (
            base,
            *sorted(
                (part for part in parts if part.receipt.id != base.receipt.id),
                key=lambda part: (part.receipt.received_at, part.receipt.id),
                reverse=True,
            ),
        )
        if MassiveEvidenceWindow(base.request, ordered, ()).content_checksum == content_checksum:
            matching.append(ordered)
    if len(matching) != 1:
        raise ValueError("Massive archive priority is not bound by its content checksum")
    window = combine_massive_evidence(matching[0], as_of=as_of)
    if (
        len(window.parts) != len(parts)
        or window.content_checksum != content_checksum
        or set(window.receipt_ids) != {part.receipt.id for part in parts}
    ):
        raise ValueError("Massive archive selection differs from frozen lineage")
    return window
