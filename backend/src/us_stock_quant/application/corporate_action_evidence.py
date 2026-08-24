from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

from us_stock_quant.domain.market_evidence import (
    CorporateActionCandidate,
    CorporateActionMatch,
    CorporateActionRecord,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.orm import (
    CorporateActionEventORM,
    CorporateActionMatchORM,
    MarketEvidenceReceiptORM,
)


@dataclass(frozen=True, slots=True)
class CorporateActionCoverage:
    matches: tuple[CorporateActionMatch, ...]
    formal_available: bool


def _aware(value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("corporate action as-of timestamp is invalid")
    return value.astimezone(UTC)


class CorporateActionEvidenceService:
    def __init__(
        self,
        database: Database,
        *,
        receipt_repository: MarketEvidenceRepository | None = None,
        alpaca_provider: object | None = None,
        massive_provider: object | None = None,
        fail_before_commit: Callable[[], None] | None = None,
    ) -> None:
        self.database = database
        self.receipt_repository = receipt_repository
        self.alpaca_provider = alpaca_provider
        self.massive_provider = massive_provider
        self._fail_before_commit = fail_before_commit

    def refresh(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        alpaca: object | None = None,
        massive: object | None = None,
    ) -> CorporateActionCoverage:
        normalized = tuple(sorted({symbol.strip().upper().replace(".", "-") for symbol in symbols}))
        if not normalized or type(start) is not date or type(end) is not date or start > end:
            raise ValueError("corporate action refresh scope is invalid")
        captures = []
        for provider in (alpaca or self.alpaca_provider, massive or self.massive_provider):
            fetch = getattr(provider, "fetch", None)
            if not callable(fetch):
                raise ValueError("corporate action provider is invalid")
            captures.append(fetch(symbols=normalized, start=start, end=end))
        items = tuple(
            item
            for captured in captures
            for item in (captured.items if hasattr(captured, "items") else captured)
        )
        if self.receipt_repository is None or any(
            not hasattr(item, "request") for item in captures
        ):
            if not items:
                return CorporateActionCoverage((), False)
            raise ValueError(
                "captured corporate actions must be persisted with raw receipt identities"
            )
        receipts = tuple(self.receipt_repository.capture_raw(captured) for captured in captures)
        by_provider = {
            captured.request.provider: receipt.id
            for captured, receipt in zip(captures, receipts, strict=True)
        }
        candidates = {captured.request.provider: tuple(captured.items) for captured in captures}
        return self.persist(
            alpaca=candidates.get("alpaca_corporate_actions", ()),
            massive=candidates.get("massive_corporate_actions", ()),
            receipt_ids=by_provider,
            as_of=max(captured.received_at for captured in captures),
        )

    def persist(
        self,
        *,
        alpaca: tuple[CorporateActionCandidate, ...],
        massive: tuple[CorporateActionCandidate, ...],
        receipt_ids: dict[str, str],
        as_of: datetime,
    ) -> CorporateActionCoverage:
        cutoff = _aware(as_of)
        if not isinstance(alpaca, tuple) or not isinstance(massive, tuple):
            raise ValueError("corporate action candidates are invalid")
        candidates = tuple((*alpaca, *massive))
        if any(not isinstance(item, CorporateActionCandidate) for item in candidates):
            raise ValueError("corporate action candidates are invalid")
        expected_receipts = {"alpaca_corporate_actions", "massive_corporate_actions"}
        if set(receipt_ids) != expected_receipts:
            raise ValueError("corporate action receipt identities are invalid")

        records = tuple(
            CorporateActionRecord.from_candidate(item, receipt_id=receipt_ids[item.provider])
            for item in candidates
        )
        grouped: dict[tuple[str, str, date], list[CorporateActionRecord]] = defaultdict(list)
        for record in records:
            grouped[(record.ticker, record.action_type, record.effective_date)].append(record)
        matches: list[CorporateActionMatch] = []
        for key in sorted(grouped):
            group = tuple(sorted(grouped[key], key=lambda item: (item.provider, item.checksum)))
            providers = [item.provider for item in group]
            economics = {(item.ratio, item.cash, item.currency) for item in group}
            if len(providers) != len(set(providers)) or len(group) > 2:
                status = "ambiguous"
            elif any(item.received_at > cutoff for item in group):
                status = "late"
            elif len(group) == 1:
                status = "single_source"
            elif len(economics) != 1:
                status = "conflict"
            else:
                status = "confirmed"
            matches.append(CorporateActionMatch.create(status, group))
        ordered_matches = tuple(
            sorted(matches, key=lambda item: (item.ticker, item.effective_date, item.action_type))
        )

        with self.database.session_factory.begin() as session:
            for provider, receipt_id in receipt_ids.items():
                receipt = session.get(MarketEvidenceReceiptORM, receipt_id)
                if receipt is None or receipt.provider != provider:
                    raise ValueError("corporate action receipt authority is invalid")
            for record in records:
                existing = session.get(CorporateActionEventORM, record.checksum)
                values = self._event_values(record)
                if existing is None:
                    session.add(CorporateActionEventORM(**values))
                elif not self._stored_values_match(existing, values):
                    raise ValueError("immutable corporate action event conflict")
            for match in ordered_matches:
                existing = session.get(CorporateActionMatchORM, match.checksum)
                values = self._match_values(match, cutoff)
                if existing is None:
                    session.add(CorporateActionMatchORM(**values))
                elif not self._stored_values_match(existing, values):
                    raise ValueError("immutable corporate action match conflict")
            session.flush()
            if self._fail_before_commit is not None:
                self._fail_before_commit()
        return CorporateActionCoverage(
            ordered_matches,
            all(item.status == "confirmed" for item in ordered_matches),
        )

    @staticmethod
    def _stored_values_match(row: object, values: dict[str, object]) -> bool:
        for key, expected in values.items():
            actual = getattr(row, key)
            if isinstance(expected, datetime):
                if not isinstance(actual, datetime):
                    return False
                observed = (
                    actual.replace(tzinfo=UTC)
                    if actual.tzinfo is None or actual.utcoffset() is None
                    else actual.astimezone(UTC)
                )
                if observed != _aware(expected):
                    return False
            elif actual != expected:
                return False
        return True

    @staticmethod
    def _event_values(record: CorporateActionRecord) -> dict[str, object]:
        return {
            "checksum": record.checksum,
            "receipt_id": record.receipt_id,
            "provider": record.provider,
            "provider_event_id": record.provider_event_id,
            "ticker": record.ticker,
            "action_type": record.action_type,
            "declaration_date": record.declaration_date,
            "effective_date": record.effective_date,
            "ratio": None if record.ratio is None else str(record.ratio),
            "cash": None if record.cash is None else str(record.cash),
            "currency": record.currency,
            "received_at": record.received_at,
        }

    @staticmethod
    def _match_values(match: CorporateActionMatch, created_at: datetime) -> dict[str, object]:
        return {
            "checksum": match.checksum,
            "ticker": match.ticker,
            "action_type": match.action_type,
            "effective_date": match.effective_date,
            "status": match.status,
            "ratio": None if match.ratio is None else str(match.ratio),
            "cash": None if match.cash is None else str(match.cash),
            "currency": match.currency,
            "source_event_checksums_json": list(match.source_event_checksums),
            "created_at": created_at,
        }


__all__ = ["CorporateActionCoverage", "CorporateActionEvidenceService"]
