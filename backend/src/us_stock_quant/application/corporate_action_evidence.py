from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select

from us_stock_quant.domain.market_evidence import (
    CorporateActionCandidate,
    CorporateActionMatch,
    CorporateActionRecord,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.orm import (
    CorporateActionEventORM,
    CorporateActionMatchORM,
    MarketEvidenceReceiptORM,
)


@dataclass(frozen=True, slots=True)
class CorporateActionProviderFailure:
    provider: str
    code: str
    retryable: bool


@dataclass(frozen=True, slots=True)
class CorporateActionCoverage:
    matches: tuple[CorporateActionMatch, ...]
    formal_available: bool
    records: tuple[CorporateActionRecord, ...] = ()
    receipt_ids: tuple[str, ...] = ()
    provider_failures: tuple[CorporateActionProviderFailure, ...] = ()
    receipt_by_provider: tuple[tuple[str, str], ...] = ()
    received_at: datetime | None = None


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
        failures: list[CorporateActionProviderFailure] = []
        providers = (
            ("alpaca_corporate_actions", alpaca or self.alpaca_provider),
            ("massive_corporate_actions", massive or self.massive_provider),
        )
        for provider_name, provider in providers:
            fetch = getattr(provider, "fetch", None)
            if not callable(fetch):
                raise ValueError("corporate action provider is invalid")
            try:
                captured = fetch(symbols=normalized, start=start, end=end)
            except EvidenceProviderError as error:
                failures.append(
                    CorporateActionProviderFailure(provider_name, error.code, error.retryable)
                )
                continue
            request = getattr(captured, "request", None)
            if request is not None and getattr(request, "provider", None) != provider_name:
                raise ValueError("corporate action provider identity is invalid")
            captures.append(captured)
        items = tuple(
            item
            for captured in captures
            for item in (captured.items if hasattr(captured, "items") else captured)
        )
        if self.receipt_repository is None or any(
            not hasattr(item, "request") for item in captures
        ):
            if not items:
                return CorporateActionCoverage((), False, provider_failures=tuple(failures))
            raise ValueError(
                "captured corporate actions must be persisted with raw receipt identities"
            )
        if not captures:
            return CorporateActionCoverage((), False, provider_failures=tuple(failures))
        receipts = tuple(self.receipt_repository.capture_raw(captured) for captured in captures)
        by_provider = {
            captured.request.provider: receipt.id
            for captured, receipt in zip(captures, receipts, strict=True)
        }
        candidates = {captured.request.provider: tuple(captured.items) for captured in captures}
        coverage = self.persist(
            alpaca=candidates.get("alpaca_corporate_actions", ()),
            massive=candidates.get("massive_corporate_actions", ()),
            receipt_ids=by_provider,
            as_of=max(captured.received_at for captured in captures),
        )
        return CorporateActionCoverage(
            coverage.matches,
            coverage.formal_available,
            coverage.records,
            coverage.receipt_ids,
            tuple(failures),
            tuple(sorted(by_provider.items())),
            max(captured.received_at for captured in captures),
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
        candidate_providers = {item.provider for item in candidates}
        if (
            not receipt_ids
            or not set(receipt_ids).issubset(expected_receipts)
            or not candidate_providers.issubset(receipt_ids)
        ):
            raise ValueError("corporate action receipt identities are invalid")

        proposed_records = tuple(
            sorted(
                (
                    CorporateActionRecord.from_candidate(
                        item, receipt_id=receipt_ids[item.provider]
                    )
                    for item in candidates
                ),
                key=lambda item: (
                    item.ticker,
                    item.effective_date,
                    item.action_type,
                    item.provider,
                    item.checksum,
                ),
            )
        )
        existing_by_identity: dict[tuple[str, str], CorporateActionRecord] = {}
        if proposed_records:
            with self.database.session_factory() as session:
                rows = session.scalars(
                    select(CorporateActionEventORM).where(
                        CorporateActionEventORM.provider.in_(
                            {item.provider for item in proposed_records}
                        ),
                        CorporateActionEventORM.provider_event_id.in_(
                            {item.provider_event_id for item in proposed_records}
                        ),
                    )
                ).all()
            existing_by_identity = {
                (row.provider, row.provider_event_id): self._domain_record(row) for row in rows
            }
        resolved_records: list[CorporateActionRecord] = []
        for proposed in proposed_records:
            existing = existing_by_identity.get((proposed.provider, proposed.provider_event_id))
            if existing is None:
                resolved_records.append(proposed)
                continue
            if self._event_economics(existing) != self._event_economics(proposed):
                raise ValueError("immutable corporate action event conflict")
            resolved_records.append(existing)
        records = tuple(resolved_records)
        grouped: dict[tuple[str, str, date], list[CorporateActionRecord]] = defaultdict(list)
        for record in records:
            grouped[(record.ticker, record.action_type, record.effective_date)].append(record)
        matches: list[CorporateActionMatch] = []
        for key in sorted(grouped):
            group = tuple(sorted(grouped[key], key=lambda item: (item.provider, item.checksum)))
            providers = [item.provider for item in group]
            economics = {
                (
                    item.declaration_date,
                    item.record_date,
                    item.payable_date,
                    item.ratio,
                    item.cash,
                    item.currency,
                )
                for item in group
            }
            if len(providers) != len(set(providers)) or len(group) > 2:
                status = "ambiguous"
            elif any(
                item.received_at > cutoff or item.declaration_date >= item.effective_date
                for item in group
            ):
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
            set(receipt_ids) == expected_receipts
            and all(item.status == "confirmed" for item in ordered_matches),
            records,
            tuple(sorted(receipt_ids.values())),
            receipt_by_provider=tuple(sorted(receipt_ids.items())),
            received_at=cutoff,
        )

    def confirmed_coverage(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        as_of: datetime,
    ) -> CorporateActionCoverage:
        normalized = tuple(sorted({symbol.strip().upper().replace(".", "-") for symbol in symbols}))
        cutoff = _aware(as_of)
        if not normalized or type(start) is not date or type(end) is not date or start > end:
            raise ValueError("corporate action coverage scope is invalid")
        with self.database.session_factory() as session:
            match_rows = session.scalars(
                select(CorporateActionMatchORM)
                .where(
                    CorporateActionMatchORM.ticker.in_(normalized),
                    CorporateActionMatchORM.effective_date >= start,
                    CorporateActionMatchORM.effective_date <= end,
                    CorporateActionMatchORM.created_at <= cutoff,
                )
                .order_by(
                    CorporateActionMatchORM.ticker,
                    CorporateActionMatchORM.effective_date,
                    CorporateActionMatchORM.action_type,
                )
            ).all()
            latest_rows: dict[tuple[str, str, date], CorporateActionMatchORM] = {}
            for row in match_rows:
                key = (row.ticker, row.action_type, row.effective_date)
                current = latest_rows.get(key)
                if current is None or (row.created_at, row.checksum) > (
                    current.created_at,
                    current.checksum,
                ):
                    latest_rows[key] = row
            match_rows = list(latest_rows.values())
            event_checksums = tuple(
                sorted(
                    {checksum for row in match_rows for checksum in row.source_event_checksums_json}
                )
            )
            event_rows = (
                []
                if not event_checksums
                else session.scalars(
                    select(CorporateActionEventORM).where(
                        CorporateActionEventORM.checksum.in_(event_checksums)
                    )
                ).all()
            )
        records = tuple(
            sorted(
                (self._domain_record(row) for row in event_rows),
                key=lambda item: (
                    item.ticker,
                    item.effective_date,
                    item.action_type,
                    item.provider,
                    item.checksum,
                ),
            )
        )
        record_by_checksum = {record.checksum: record for record in records}
        if set(record_by_checksum) != set(event_checksums):
            raise ValueError("corporate action match authority is invalid")
        matches: list[CorporateActionMatch] = []
        for row in match_rows:
            sources = tuple(record_by_checksum[item] for item in row.source_event_checksums_json)
            restored = CorporateActionMatch.create(row.status, sources)
            if restored.checksum != row.checksum:
                raise ValueError("corporate action match authority is invalid")
            matches.append(restored)
        receipt_ids = tuple(sorted({record.receipt_id for record in records}))
        receipt_by_provider = tuple(
            sorted({(record.provider, record.receipt_id) for record in records})
        )
        return CorporateActionCoverage(
            tuple(matches),
            bool(matches) and all(item.status == "confirmed" for item in matches),
            records,
            receipt_ids,
            receipt_by_provider=receipt_by_provider,
            received_at=cutoff,
        )

    @staticmethod
    def _event_economics(record: CorporateActionRecord) -> tuple[object, ...]:
        return (
            record.provider,
            record.provider_event_id,
            record.ticker,
            record.action_type,
            record.declaration_date,
            record.effective_date,
            record.record_date,
            record.payable_date,
            record.ratio,
            record.cash,
            record.currency,
        )

    @staticmethod
    def _domain_record(row: CorporateActionEventORM) -> CorporateActionRecord:
        common = {
            "provider": row.provider,
            "provider_event_id": row.provider_event_id,
            "ticker": row.ticker,
            "declaration_date": row.declaration_date,
            "effective_date": row.effective_date,
            "record_date": row.record_date,
            "payable_date": row.payable_date,
            "received_at": (
                row.received_at.replace(tzinfo=UTC)
                if row.received_at.tzinfo is None or row.received_at.utcoffset() is None
                else row.received_at.astimezone(UTC)
            ),
            "receipt_id": row.receipt_id,
        }
        if row.action_type == "split" and row.ratio is not None:
            restored = CorporateActionRecord.split(ratio=Decimal(row.ratio), **common)
        elif row.action_type == "dividend" and row.cash is not None and row.currency is not None:
            restored = CorporateActionRecord.dividend(
                cash=Decimal(row.cash), currency=row.currency, **common
            )
        else:
            raise ValueError("corporate action event authority is invalid")
        if restored.checksum != row.checksum:
            raise ValueError("corporate action event authority is invalid")
        return restored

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
            "record_date": record.record_date,
            "payable_date": record.payable_date,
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


__all__ = [
    "CorporateActionCoverage",
    "CorporateActionEvidenceService",
    "CorporateActionProviderFailure",
]
